"""Agente que interpreta o pedido do RH escrito em português.

Usa o Google ADK (série 2) com um modelo Gemini para extrair o pedido
estruturado (tipo, pessoa, time, cargo, nível). A validação dos dados
contra o diretório é feita pelo código, consultando o servidor MCP.
"""

import json
import re
from typing import Any

from google.adk.agents import Agent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.cliente_mcp import ClienteMCP
from app.email_utils import gerar_email, normalizar_texto
from app.modelos import PedidoEstruturado, TipoPedido

# Modelo do Gemini. Ajuste conforme a cota disponível no Google AI Studio.
MODELO_AGENTE = "gemini-2.0-flash"

INSTRUCOES_AGENTE = """
Você é um agente que interpreta pedidos de RH da empresa Nimbus, escritos em português.

Seu trabalho é extrair do texto do RH um pedido estruturado com os seguintes campos:
- tipo: "admissao" ou "desligamento"
- pessoa: nome completo da pessoa
- time: id do time (apenas para admissão)
- cargo: id do cargo (apenas para admissão)
- nivel: "junior", "pleno" ou "senior" (apenas para admissão)

Regras:
1. Se o texto for uma admissão, extraia pessoa, time, cargo e nível.
2. Se o texto for um desligamento, extraia apenas a pessoa.
3. Se algum dado estiver faltando, não invente: deixe o campo como null e o fluxo perguntará ao RH.
4. Os ids de time válidos são: pagamentos, risco, plataforma, dados.
5. Os ids de cargo válidos são: engenheiro-de-software, engenheiro-de-dados, analista-de-produto.
6. Os níveis válidos são: junior, pleno, senior.
7. O nome da pessoa deve ser o nome completo (ex: "Carla Mendes").
8. Responda SOMENTE com um objeto JSON válido, sem texto adicional.

Exemplo de admissão:
{"tipo": "admissao", "pessoa": "Carla Mendes", "time": "risco", "cargo": "engenheiro-de-software", "nivel": "pleno"}

Exemplo de desligamento:
{"tipo": "desligamento", "pessoa": "Marcos Vieira"}
"""


class AgenteInterpretador:
    def __init__(self, cliente_mcp: ClienteMCP) -> None:
        self.cliente_mcp = cliente_mcp
        self._agente = Agent(
            name="interpretador_pedidos_rh",
            description="Interpreta pedidos de admissão e desligamento do RH.",
            model=MODELO_AGENTE,
            instruction=INSTRUCOES_AGENTE,
        )
        self._session_service = InMemorySessionService()
        self._runner = Runner(
            app_name="nimbus-esteira",
            agent=self._agente,
            session_service=self._session_service,
        )

    async def interpretar(self, texto: str) -> PedidoEstruturado:
        """Interpreta o texto do RH e devolve um PedidoEstruturado.

        Se o modelo não retornar um JSON válido, tenta extração por regras
        como fallback para não travar o fluxo.
        """
        sessao_id = f"sessao_{texto[:40].replace(' ', '_')}"
        try:
            await self._session_service.create_session(
                app_name="nimbus-esteira", user_id="rh", session_id=sessao_id
            )
        except Exception:
            pass

        conteudo_usuario = types.Content(role="user", parts=[types.Part(text=texto)])
        texto_resposta = ""
        try:
            async for evento in self._runner.run_async(
                user_id="rh",
                session_id=sessao_id,
                new_message=conteudo_usuario,
            ):
                texto_resposta += self._extrair_texto_evento(evento)
        except Exception:
            texto_resposta = ""

        pedido = self._extrair_json(texto_resposta)
        if pedido is None:
            pedido = self._extrair_por_regras(texto)

        return pedido

    @staticmethod
    def _extrair_texto_evento(evento: Any) -> str:
        """Extrai o texto de um evento do ADK."""
        try:
            partes = getattr(evento, "partes", None) or getattr(evento, "parts", None)
            if partes:
                texto = ""
                for parte in partes:
                    t = getattr(parte, "texto", None) or getattr(parte, "text", None)
                    if t:
                        texto += t
                return texto
        except Exception:
            pass
        return ""

    def _extrair_json(self, texto: str) -> PedidoEstruturado | None:
        """Tenta extrair um JSON válido da resposta do modelo."""
        if not texto:
            return None
        # Remove possíveis blocos de markdown
        texto_limpo = texto.strip()
        texto_limpo = re.sub(r"^```json\s*", "", texto_limpo)
        texto_limpo = re.sub(r"```$", "", texto_limpo)
        try:
            dados = json.loads(texto_limpo)
            return PedidoEstruturado(**dados)
        except (json.JSONDecodeError, ValueError):
            # Tenta encontrar um objeto JSON dentro do texto
            inicio = texto_limpo.find("{")
            fim = texto_limpo.rfind("}")
            if inicio != -1 and fim != -1 and fim > inicio:
                try:
                    dados = json.loads(texto_limpo[inicio : fim + 1])
                    return PedidoEstruturado(**dados)
                except (json.JSONDecodeError, ValueError):
                    return None
        return None

    def _extrair_por_regras(self, texto: str) -> PedidoEstruturado:
        """Fallback: extração simples por regras quando o modelo falha."""
        texto_normalizado = normalizar_texto(texto)
        # Normaliza gênero para facilitar detecção (engenheira -> engenheiro, plena -> pleno, etc.)
        texto_normalizado = (
            texto_normalizado
            .replace("engenheira", "engenheiro")
            .replace("plena", "pleno")
            .replace("júnior", "junior")
            .replace("juníor", "junior")
            .replace("sênior", "senior")
        )

        tipo = TipoPedido.ADMISSAO
        if any(
            p in texto_normalizado
            for p in ["desligamento", "desligar", "ultimo dia", "saída", "saida"]
        ):
            tipo = TipoPedido.DESLIGAMENTO

        # Extrair nome da pessoa (padrão: "Nome Sobrenome")
        pessoa = None
        match_pessoa = re.search(
            r"(?:da|do|de)\s+([A-ZÁÀÂÃÉÊÍÓÔÕÚÇ][a-záàâãéêíóôõúç]+\s+[A-ZÁÀÂÃÉÊÍÓÔÕÚÇ][a-záàâãéêíóôõúç]+)",
            texto,
        )
        if match_pessoa:
            pessoa = match_pessoa.group(1)
        else:
            match_nome = re.match(
                r"\w+\s+([A-ZÁÀÂÃÉÊÍÓÔÕÚÇ][a-záàâãéêíóôõúç]+\s+[A-ZÁÀÂÃÉÊÍÓÔÕÚÇ][a-záàâãéêíóôõúç]+)",
                texto,
            )
            if match_nome:
                pessoa = match_nome.group(1)

        time = None
        cargo = None
        nivel = None

        times_map = {
            "pagamentos": "pagamentos",
            "risco": "risco",
            "plataforma": "plataforma",
            "dados": "dados",
        }
        cargos_map = {
            "engenheiro de software": "engenheiro-de-software",
            "engenheiro de dados": "engenheiro-de-dados",
            "analista de produto": "analista-de-produto",
        }
        niveis_map = {
            "junior": "junior",
            "pleno": "pleno",
            "senior": "senior",
        }

        if tipo == TipoPedido.ADMISSAO:
            for nome, id_time in times_map.items():
                if normalizar_texto(nome) in texto_normalizado:
                    time = id_time
                    break
            for nome, id_cargo in cargos_map.items():
                if normalizar_texto(nome) in texto_normalizado:
                    cargo = id_cargo
                    break
            # Também tenta Detectar cargo com sufixos de gênero (engenheiro/engenheira)
            if cargo is None:
                for nome_base in ["engenheiro de software", "engenheiro de dados", "analista de produto"]:
                    for sufixo in ["", "a"]:
                        if normalizar_texto(nome_base + sufixo) in texto_normalizado:
                            cargo = cargos_map[nome_base]
                            break
                    if cargo:
                        break
            for nome, id_nivel in niveis_map.items():
                if normalizar_texto(nome) in texto_normalizado:
                    nivel = id_nivel
                    break

        if pessoa:
            email = gerar_email(pessoa)
        else:
            email = None

        return PedidoEstruturado(
            tipo=tipo, pessoa=pessoa or "", email=email, time=time, cargo=cargo, nivel=nivel
        )

    async def validar_no_diretorio(self, pedido: PedidoEstruturado) -> list[str]:
        """Valida os dados do pedido contra o diretório via MCP.

        Devolve uma lista de mensagens de dados faltantes ou inválidos.
        Se a lista estiver vazia, o pedido está válido.
        """
        faltantes: list[str] = []

        # Validar pessoa existe no diretório
        if pedido.pessoa:
            resultado = await self.cliente_mcp.consultar_colaborador(pedido.pessoa)
            if not resultado.get("encontrado"):
                # Para desligamento, a pessoa deve existir
                if pedido.tipo == TipoPedido.DESLIGAMENTO:
                    faltantes.append(f"Pessoa '{pedido.pessoa}' não encontrada no diretório.")
                # Para admissão, a pessoa não precisa estar no diretório (é nova)
        else:
            if pedido.tipo == TipoPedido.DESLIGAMENTO:
                faltantes.append("Qual é o nome completo da pessoa a ser desligada?")

        if pedido.tipo == TipoPedido.ADMISSAO:
            if not pedido.time:
                faltantes.append(f"Qual é o time do {pedido.pessoa}?")
            else:
                resultado = await self.cliente_mcp.consultar_time(pedido.time)
                if not resultado.get("encontrado"):
                    faltantes.append(
                        f"O time '{pedido.time}' não existe no diretório. Qual é o time correto?"
                    )

            if not pedido.cargo:
                faltantes.append(f"Qual é o cargo do {pedido.pessoa}?")

            if not pedido.nivel:
                faltantes.append(f"Qual é o nível do {pedido.pessoa}?")

        return faltantes
