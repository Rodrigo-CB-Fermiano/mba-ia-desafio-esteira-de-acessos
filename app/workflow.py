"""Workflow da esteira de acessos da Nimbus.

Orquestra:
- Interpretação do pedido pelo agente
- Validação no diretório via MCP
- Cálculo de acessos pela política (código, não modelo)
- Provisionamento em paralelo nos 4 sistemas (Garantia 4)
- Idempotência: nenhum acesso criado duas vezes (Garantia 3)
- Aprovação humana para acessos sensíveis (Garantia 2)
- Desligamento que revoga tudo sem deixar sobra (Garantia 5)
- Persistência em disco para sobreviver a reinício da API
- Trilha de auditoria por pedido
"""

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from app.agente import AgenteInterpretador
from app.cliente_mcp import ClienteMCP
from app.cliente_sistemas import ClienteSistemas
from app.email_utils import gerar_email
from app.modelos import (
    AcessoCriado,
    AcessoRevogado,
    ItemTrilha,
    Pendencia,
    Pedido,
    PedidoEstruturado,
    SituacaoPedido,
    TipoPendencia,
    TipoPedido,
    agora_iso,
)
from app.politica import carregar_politica, calcular_acessos, separar_sensiveis

RAIZ = Path(__file__).resolve().parent.parent
CAMINHO_PEDIDOS = RAIZ / "var" / "pedidos"


class Workflow:
    def __init__(
        self,
        cliente_mcp: ClienteMCP,
        cliente_sistemas: ClienteSistemas,
        caminho_pedidos: Path = CAMINHO_PEDIDOS,
    ) -> None:
        self.cliente_mcp = cliente_mcp
        self.cliente_sistemas = cliente_sistemas
        self.caminho_pedidos = caminho_pedidos
        self.caminho_pedidos.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}

    def _caminho_pedido(self, pedido_id: str) -> Path:
        return self.caminho_pedidos / f"{pedido_id}.json"

    def _obter_lock(self, pedido_id: str) -> asyncio.Lock:
        if pedido_id not in self._locks:
            self._locks[pedido_id] = asyncio.Lock()
        return self._locks[pedido_id]

    def salvar(self, pedido: Pedido) -> None:
        caminho = self._caminho_pedido(pedido.pedido_id)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        dados = pedido.model_dump(mode="json")
        caminho.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")

    def carregar(self, pedido_id: str) -> Pedido | None:
        caminho = self._caminho_pedido(pedido_id)
        if not caminho.exists():
            return None
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        return Pedido(**dados)

    def listar_pedidos(self) -> list[str]:
        return sorted(p.stem for p in self.caminho_pedidos.glob("*.json"))

    # ------------------------------------------------------------------
    # Entrada: abrir um novo pedido
    # ------------------------------------------------------------------
    async def abrir_pedido(self, texto: str) -> Pedido:
        pedido = Pedido(texto=texto)
        pedido.adicionar_trilha("recebido", f"Texto do RH recebido: {texto[:120]}")

        # 1. Interpretar com o agente
        agente = AgenteInterpretador(self.cliente_mcp)
        pedido_estruturado = await agente.interpretar(texto)
        pedido.pedido_estruturado = pedido_estruturado
        pedido.tipo = pedido_estruturado.tipo
        pedido.pessoa = pedido_estruturado.pessoa
        pedido.email = pedido_estruturado.email
        pedido.time = pedido_estruturado.time
        pedido.cargo = pedido_estruturado.cargo
        pedido.nivel = pedido_estruturado.nivel
        pedido.adicionar_trilha(
            "interpretacao",
            f"Agente extraiu: tipo={pedido_estruturado.tipo}, pessoa={pedido_estruturado.pessoa}, "
            f"time={pedido_estruturado.time}, cargo={pedido_estruturado.cargo}, "
            f"nivel={pedido_estruturado.nivel}",
        )

        # 2. Validar no diretório via MCP
        faltantes = await agente.validar_no_diretorio(pedido_estruturado)
        if faltantes:
            pendencia_id = uuid.uuid4().hex
            mensagem = " | ".join(faltantes)
            pedido.pendencia = Pendencia(
                id=pendencia_id,
                tipo=TipoPendencia.DADO_FALTANTE,
                mensagem=mensagem,
            )
            pedido.perguntas_rh.append(mensagem)
            pedido.situacao = SituacaoPedido.AGUARDANDO_RESPOSTA
            pedido.adicionar_trilha("pendencia_dado_faltante", mensagem)
            self.salvar(pedido)
            return pedido

        # 3. Todos os dados estão presentes. Gerar email se for admissão.
        if pedido.tipo == TipoPedido.ADMISSAO and not pedido.email:
            pedido.email = gerar_email(pedido.pessoa or "")

        # 4. Calcular acessos pela política
        politica = carregar_politica()
        if pedido.tipo == TipoPedido.ADMISSAO:
            assert pedido.time and pedido.nivel
            acessos = calcular_acessos(politica, pedido.time, pedido.nivel)
            normais, sensiveis = separar_sensiveis(acessos, politica)

            pedido.adicionar_trilha(
                "politica_aplicada",
                f"Acessos calculados pela política para time={pedido.time}, nivel={pedido.nivel}: "
                f"normais={json.dumps(normais)}, sensiveis={json.dumps(sensiveis)}",
            )

            # 5. Criar acessos não sensíveis em paralelo nos 4 sistemas
            await self._provisionar_acessos_normais(pedido, normais)

            # 6. Se houver sensíveis, criar pendência de aprovação
            tem_sensiveis = any(
                len(sensiveis[chave]) > 0 for chave in ("times_github", "canais", "papeis_nuvem")
            )
            if tem_sensiveis:
                # Buscar gestor do time
                resultado_time = await self.cliente_mcp.consultar_time(pedido.time or "")
                gestor_nome = ""
                gestor_email = ""
                if resultado_time.get("encontrado"):
                    gestor = resultado_time.get("gestor", {})
                    gestor_nome = gestor.get("nome", "")
                    gestor_email = gestor.get("email", "")

                acessos_sensiveis_lista: list[str] = []
                for t in sensiveis["times_github"]:
                    acessos_sensiveis_lista.append(f"github:{t}")
                for c in sensiveis["canais"]:
                    acessos_sensiveis_lista.append(f"chat:{c}")
                for p in sensiveis["papeis_nuvem"]:
                    acessos_sensiveis_lista.append(f"nuvem:{p}")

                pendencia_id = uuid.uuid4().hex
                pedido.pendencia = Pendencia(
                    id=pendencia_id,
                    tipo=TipoPendencia.APROVACAO,
                    mensagem=f"O gestor do time precisa aprovar os acessos sensíveis de {pedido.pessoa}.",
                    gestor=gestor_nome,
                    acessos_sensiveis=acessos_sensiveis_lista,
                )
                pedido.situacao = SituacaoPedido.AGUARDANDO_RESPOSTA
                pedido.adicionar_trilha(
                    "pendencia_aprovacao",
                    f"Aguardando aprovação do gestor {gestor_nome} ({gestor_email}) para: "
                    f"{', '.join(acessos_sensiveis_lista)}",
                )
                self.salvar(pedido)
                return pedido

            # Sem sensíveis: concluir imediatamente
            pedido.situacao = SituacaoPedido.CONCLUIDO
            pedido.pendencia = None
            pedido.adicionar_trilha("concluido", "Admissão concluída sem acessos sensíveis pendentes.")
            self.salvar(pedido)
            return pedido

        else:
            # Desligamento: revogar todos os acessos nos 4 sistemas
            assert pedido.email
            await self._desligar_pessoa(pedido)
            pedido.situacao = SituacaoPedido.CONCLUIDO
            pedido.pendencia = None
            pedido.adicionar_trilha("concluido", "Desligamento concluído: todos os acessos revogados.")
            self.salvar(pedido)
            return pedido

    # ------------------------------------------------------------------
    # Responder a uma pendência
    # ------------------------------------------------------------------
    async def responder_pendencia(
        self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]
    ) -> Pedido:
        pedido = self.carregar(pedido_id)
        if pedido is None:
            raise FileNotFoundError(f"Pedido {pedido_id} não encontrado")

        if pedido.pendencia is None or pedido.pendencia.id != pendencia_id:
            raise ValueError(f"Pendência {pendencia_id} não existe neste pedido")

        async with self._obter_lock(pedido_id):
            pedido = self.carregar(pedido_id)
            assert pedido is not None
            if pedido.pendencia is None or pedido.pendencia.id != pendencia_id:
                raise ValueError(f"Pendência {pendencia_id} não existe mais neste pedido (já respondida)")

            pedido.responder_pendencia(pendencia_id, resposta)
            pendencia = pedido.pendencia

            if pendencia.tipo == TipoPendencia.DADO_FALTANTE:
                # O RH respondeu com o dado faltante. Re-interpretar o texto combinado.
                texto_resposta = resposta.get("texto", "")
                if not texto_resposta:
                    raise ValueError("Resposta ao dado faltante deve conter o campo 'texto'")

                pedido.perguntas_rh.append(texto_resposta)
                pedido.adicionar_trilha("resposta_dado_faltante", texto_resposta)

                # Re-interpretar o texto original + a resposta
                texto_combinado = f"{pedido.texto}. Informação adicional: {texto_resposta}"
                agente = AgenteInterpretador(self.cliente_mcp)
                pedido_estruturado = await agente.interpretar(texto_combinado)

                # Atualizar campos do pedido
                pedido.tipo = pedido_estruturado.tipo
                pedido.pessoa = pedido_estruturado.pessoa
                pedido.email = pedido_estruturado.email
                pedido.time = pedido_estruturado.time
                pedido.cargo = pedido_estruturado.cargo
                pedido.nivel = pedido_estruturado.nivel
                pedido.pedido_estruturado = pedido_estruturado
                pedido.pendencia = None

                # Re-validar no diretório
                faltantes = await agente.validar_no_diretorio(pedido_estruturado)
                if faltantes:
                    # Mantém o mesmo id da pendência para o RH responder novamente
                    pedido.pendencia = Pendencia(
                        id=pendencia.id,
                        tipo=TipoPendencia.DADO_FALTANTE,
                        mensagem=" | ".join(faltantes),
                    )
                    pedido.perguntas_rh.append(" | ".join(faltantes))
                    pedido.situacao = SituacaoPedido.AGUARDANDO_RESPOSTA
                    pedido.adicionar_trilha("pendencia_dado_faltante", " | ".join(faltantes))
                    self.salvar(pedido)
                    return pedido

                # Seguir para provisionamento
                if pedido.tipo == TipoPedido.ADMISSAO and not pedido.email:
                    pedido.email = gerar_email(pedido.pessoa or "")

                politica = carregar_politica()
                assert pedido.time and pedido.nivel
                acessos = calcular_acessos(politica, pedido.time, pedido.nivel)
                normais, sensiveis = separar_sensiveis(acessos, politica)

                pedido.adicionar_trilha(
                    "politica_aplicada",
                    f"Acessos calculados pela política para time={pedido.time}, nivel={pedido.nivel}",
                )

                await self._provisionar_acessos_normais(pedido, normais)

                tem_sensiveis = any(
                    len(sensiveis[chave]) > 0 for chave in ("times_github", "canais", "papeis_nuvem")
                )
                if tem_sensiveis:
                    resultado_time = await self.cliente_mcp.consultar_time(pedido.time or "")
                    gestor_nome = ""
                    if resultado_time.get("encontrado"):
                        gestor_nome = resultado_time.get("gestor", {}).get("nome", "")

                    acessos_sensiveis_lista: list[str] = []
                    for t in sensiveis["times_github"]:
                        acessos_sensiveis_lista.append(f"github:{t}")
                    for c in sensiveis["canais"]:
                        acessos_sensiveis_lista.append(f"chat:{c}")
                    for p in sensiveis["papeis_nuvem"]:
                        acessos_sensiveis_lista.append(f"nuvem:{p}")

                    novo_pendencia_id = uuid.uuid4().hex
                    pedido.pendencia = Pendencia(
                        id=novo_pendencia_id,
                        tipo=TipoPendencia.APROVACAO,
                        mensagem=f"O gestor do time precisa aprovar os acessos sensíveis de {pedido.pessoa}.",
                        gestor=gestor_nome,
                        acessos_sensiveis=acessos_sensiveis_lista,
                    )
                    pedido.situacao = SituacaoPedido.AGUARDANDO_RESPOSTA
                    pedido.adicionar_trilha(
                        "pendencia_aprovacao",
                        f"Aguardando aprovação do gestor {gestor_nome} para: "
                        f"{', '.join(acessos_sensiveis_lista)}",
                    )
                    self.salvar(pedido)
                    return pedido

                pedido.situacao = SituacaoPedido.CONCLUIDO
                pedido.pendencia = None
                pedido.adicionar_trilha("concluido", "Admissão concluída após resposta do RH.")
                self.salvar(pedido)
                return pedido

            elif pendencia.tipo == TipoPendencia.APROVACAO:
                aprovado = resposta.get("aprovado")
                if aprovado is None:
                    raise ValueError("Resposta à aprovação deve conter o campo 'aprovado' booleano")

                pedido.decisao_gestor = {"aprovado": bool(aprovado), "pendencia_id": pendencia_id}
                pedido.adicionar_trilha(
                    "decisao_gestor",
                    f"Gestor {pendencia.gestor or 'desconhecido'} {'aprovou' if aprovado else 'recusou'} "
                    f"os acessos sensíveis.",
                )

                if bool(aprovado):
                    # Criar acessos sensíveis em paralelo
                    politica = carregar_politica()
                    assert pedido.time and pedido.nivel
                    acessos = calcular_acessos(politica, pedido.time, pedido.nivel)
                    _, sensiveis = separar_sensiveis(acessos, politica)
                    await self._provisionar_acessos_sensiveis(pedido, sensiveis)

                pedido.situacao = SituacaoPedido.CONCLUIDO
                pedido.pendencia = None
                pedido.adicionar_trilha(
                    "concluido",
                    f"Pedido concluído após decisão do gestor ({'aprovado' if aprovado else 'recusado'}).",
                )
                self.salvar(pedido)
                return pedido

        raise ValueError(f"Tipo de pendência desconhecido: {pendencia.tipo}")

    # ------------------------------------------------------------------
    # Provisionamento em paralelo nos 4 sistemas
    # ------------------------------------------------------------------
    async def _provisionar_acessos_normais(
        self, pedido: Pedido, normais: dict[str, Any]
    ) -> None:
        """Cria acessos não sensíveis em paralelo nos 4 sistemas (Garantia 4)."""
        assert pedido.email

        tarefas: list[asyncio.Task] = []

        if normais["email"]:
            tarefas.append(
                asyncio.create_task(self._criar_email(pedido, pedido.email))
            )

        for time_github in normais["times_github"]:
            tarefas.append(
                asyncio.create_task(self._criar_github(pedido, time_github, pedido.email))
            )

        for canal in normais["canais"]:
            chave = f"admissao-{pedido.pedido_id}-{canal}-{pedido.email}"
            tarefas.append(
                asyncio.create_task(self._criar_chat(pedido, canal, pedido.email, chave))
            )

        for papel in normais["papeis_nuvem"]:
            tarefas.append(
                asyncio.create_task(self._criar_nuvem(pedido, pedido.email, papel))
            )

        if tarefas:
            await asyncio.gather(*tarefas)

    async def _provisionar_acessos_sensiveis(
        self, pedido: Pedido, sensiveis: dict[str, Any]
    ) -> None:
        """Cria acessos sensíveis após aprovação, em paralelo nos 4 sistemas."""
        assert pedido.email

        tarefas: list[asyncio.Task] = []

        for time_github in sensiveis["times_github"]:
            tarefas.append(
                asyncio.create_task(self._criar_github(pedido, time_github, pedido.email))
            )

        for canal in sensiveis["canais"]:
            chave = f"admissao-{pedido.pedido_id}-{canal}-{pedido.email}-sensivel"
            tarefas.append(
                asyncio.create_task(self._criar_chat(pedido, canal, pedido.email, chave))
            )

        for papel in sensiveis["papeis_nuvem"]:
            tarefas.append(
                asyncio.create_task(self._criar_nuvem(pedido, pedido.email, papel))
            )

        # E-mail nunca é sensível na política atual, mas por garantia:
        if sensiveis["email"]:
            tarefas.append(
                asyncio.create_task(self._criar_email(pedido, pedido.email))
            )

        if tarefas:
            await asyncio.gather(*tarefas)

    # ------------------------------------------------------------------
    # Operações individuais por sistema (com idempotência)
    # ------------------------------------------------------------------
    async def _criar_email(self, pedido: Pedido, email: str) -> None:
        status, efeito = await self.cliente_sistemas.garantir_conta_email(email)
        pedido.acessos_criados.append(
            AcessoCriado(sistema="email", recurso=email)
        )
        pedido.adicionar_trilha(
            "sistema_email",
            f"{email}: status={status}, efeito={efeito}",
        )
        self.salvar(pedido)

    async def _criar_github(self, pedido: Pedido, time: str, email: str) -> None:
        status, efeito = await self.cliente_sistemas.garantir_membro_github(time, email)
        pedido.acessos_criados.append(
            AcessoCriado(sistema="github", recurso=f"{time}:{email}")
        )
        pedido.adicionar_trilha(
            "sistema_github",
            f"{time}:{email}: status={status}, efeito={efeito}",
        )
        self.salvar(pedido)

    async def _criar_chat(self, pedido: Pedido, canal: str, email: str, chave_idempotencia: str) -> None:
        status, efeito = await self.cliente_sistemas.garantir_membro_chat(
            canal, email, chave_idempotencia
        )
        pedido.acessos_criados.append(
            AcessoCriado(sistema="chat", recurso=f"{canal}:{email}")
        )
        pedido.adicionar_trilha(
            "sistema_chat",
            f"{canal}:{email}: status={status}, efeito={efeito}",
        )
        self.salvar(pedido)

    async def _criar_nuvem(self, pedido: Pedido, email: str, papel: str) -> None:
        status, efeito = await self.cliente_sistemas.garantir_papel_nuvem(email, papel)
        pedido.acessos_criados.append(
            AcessoCriado(sistema="nuvem", recurso=f"{email}:{papel}")
        )
        pedido.adicionar_trilha(
            "sistema_nuvem",
            f"{email}:{papel}: status={status}, efeito={efeito}",
        )
        self.salvar(pedido)

    # ------------------------------------------------------------------
    # Desligamento
    # ------------------------------------------------------------------
    async def _desligar_pessoa(self, pedido: Pedido) -> None:
        """Revoga todos os acessos da pessoa nos 4 sistemas (Garantia 5)."""
        assert pedido.email
        email = pedido.email

        # Buscar times e canais da pessoa na política para saber onde revogar
        politica = carregar_politica()
        todos_times = set()
        todos_canais = set()
        for info_time in politica.get("por_time", {}).values():
            todos_times.update(info_time.get("times_github", []))
            todos_canais.update(info_time.get("canais", []))
        todos_canais.update(politica.get("todos", {}).get("canais", []))

        # Se soubermos o time da pessoa, adicionar seus times/canais específicos
        if pedido.time:
            info = politica.get("por_time", {}).get(pedido.time, {})
            todos_times.update(info.get("times_github", []))
            todos_canais.update(info.get("canais", []))

        tarefas: list[asyncio.Task] = []

        # E-mail
        tarefas.append(asyncio.create_task(self._remover_email(pedido, email)))

        # GitHub: remover de todos os times possíveis
        for time in sorted(todos_times):
            tarefas.append(asyncio.create_task(self._remover_github(pedido, time, email)))

        # Chat: remover de todos os canais possíveis
        for canal in sorted(todos_canais):
            tarefas.append(asyncio.create_task(self._remover_chat(pedido, canal, email)))

        # Nuvem: remover todas as atribuições da pessoa
        tarefas.append(asyncio.create_task(self._remover_nuvem(pedido, email)))

        if tarefas:
            await asyncio.gather(*tarefas)

    async def _remover_email(self, pedido: Pedido, email: str) -> None:
        status, efeito = await self.cliente_sistemas.desligar_email(email)
        if efeito != "erro":
            pedido.acessos_revogados.append(AcessoRevogado(sistema="email", recurso=email))
        pedido.adicionar_trilha(
            "sistema_email_remocao",
            f"{email}: status={status}, efeito={efeito}",
        )
        self.salvar(pedido)

    async def _remover_github(self, pedido: Pedido, time: str, email: str) -> None:
        status, efeito = await self.cliente_sistemas.desligar_github(time, email)
        if efeito != "erro":
            pedido.acessos_revogados.append(AcessoRevogado(sistema="github", recurso=f"{time}:{email}"))
        pedido.adicionar_trilha(
            "sistema_github_remocao",
            f"{time}:{email}: status={status}, efeito={efeito}",
        )
        self.salvar(pedido)

    async def _remover_chat(self, pedido: Pedido, canal: str, email: str) -> None:
        status, efeito = await self.cliente_sistemas.desligar_chat(canal, email)
        if efeito != "erro":
            pedido.acessos_revogados.append(AcessoRevogado(sistema="chat", recurso=f"{canal}:{email}"))
        pedido.adicionar_trilha(
            "sistema_chat_remocao",
            f"{canal}:{email}: status={status}, efeito={efeito}",
        )
        self.salvar(pedido)

    async def _remover_nuvem(self, pedido: Pedido, email: str) -> None:
        resultados = await self.cliente_sistemas.desligar_nuvem(email)
        for status, efeito in resultados:
            if efeito != "erro":
                # Não sabemos o papel sem consultar, mas registramos a remoção
                pedido.acessos_revogados.append(
                    AcessoRevogado(sistema="nuvem", recurso=f"{email}:<papel>")
                )
            pedido.adicionar_trilha(
                "sistema_nuvem_remocao",
                f"{email}: status={status}, efeito={efeito}",
            )
            self.salvar(pedido)
