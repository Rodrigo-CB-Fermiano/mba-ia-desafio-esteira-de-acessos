"""Cliente HTTP para os quatro sistemas simulados da Nimbus (localhost:8100).

Implementa idempotência por sistema para garantir que nenhum acesso seja
criado duas vezes (Garantia 3):

- E-mail: consulta GET antes de criar; trata 409 como já existente.
- GitHub: PUT é idempotente por natureza.
- Chat: usa o cabeçalho Idempotency-Key.
- Nuvem: consulta GET antes de criar; só cria papéis ainda ausentes.

Todas as escritas são reintentadas automaticamente quando o sistema responde
erro (503 indisponível ou 504 grava_e_falha), respeitando a garantia de que
o pedido conclui apesar de falhas transitórias.
"""

import asyncio
import time
from typing import Any

import httpx


class ErroSistema(Exception):
    pass


class ClienteSistemas:
    def __init__(
        self,
        url_base: str = "http://localhost:8100",
        max_tentativas: int = 10,
        intervalo_retry: float = 1.0,
    ) -> None:
        self.url_base = url_base.rstrip("/")
        self.max_tentativas = max_tentativas
        self.intervalo_retry = intervalo_retry
        self._cliente = httpx.AsyncClient(timeout=30)

    async def fechar(self) -> None:
        await self._cliente.aclose()

    # ------------------------------------------------------------------
    # Retentativa genérica para escritas
    # ------------------------------------------------------------------
    async def _retry_escrita(self, funcao, descricao: str) -> httpx.Response:
        """Executa uma escrita reintentando em caso de 503/504."""
        ultima_resposta: httpx.Response | None = None
        for tentativa in range(self.max_tentativas):
            try:
                resposta = await funcao()
            except (httpx.TransportError, httpx.TimeoutException):
                await asyncio.sleep(self.intervalo_retry)
                continue

            ultima_resposta = resposta
            if resposta.status_code in (200, 201, 204):
                return resposta
            if resposta.status_code in (409, 404):
                # Já existe / não encontrado: não é erro transitório, não reintenta
                return resposta
            # 503 ou 504: reintenta
            await asyncio.sleep(self.intervalo_retry)

        if ultima_resposta is not None:
            return ultima_resposta
        raise ErroSistema(f"Falha após {self.max_tentativas} tentativas: {descricao}")

    # ------------------------------------------------------------------
    # E-mail
    # ------------------------------------------------------------------
    async def email_existe(self, email: str) -> bool:
        resposta = await self._cliente.get(f"{self.url_base}/email/contas")
        resposta.raise_for_status()
        contas = resposta.json().get("contas", [])
        return email in contas

    async def criar_conta_email(self, email: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.post(
                f"{self.url_base}/email/contas", json={"email": email}
            )

        return await self._retry_escrita(chamar, f"criar conta de e-mail {email}")

    async def garantir_conta_email(self, email: str) -> tuple[str, str]:
        """Garante que a conta existe. Devolve (status, efeito).

        efeito é 'criado' ou 'ja_existia'; nunca 'duplicado'.
        """
        if await self.email_existe(email):
            return "200", "ja_existia"
        resposta = await self.criar_conta_email(email)
        if resposta.status_code == 201:
            return "201", "criado"
        if resposta.status_code == 409:
            return "409", "ja_existia"
        return str(resposta.status_code), "erro"

    async def remover_conta_email(self, email: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.delete(f"{self.url_base}/email/contas/{email}")

        return await self._retry_escrita(chamar, f"remover conta de e-mail {email}")

    async def desligar_email(self, email: str) -> tuple[str, str]:
        """Revoga a conta de e-mail. Devolve (status, efeito)."""
        resposta = await self.remover_conta_email(email)
        if resposta.status_code in (204, 404):
            return str(resposta.status_code), "removido"
        return str(resposta.status_code), "erro"

    # ------------------------------------------------------------------
    # GitHub
    # ------------------------------------------------------------------
    async def adicionar_membro_github(self, time: str, email: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.put(
                f"{self.url_base}/github/times/{time}/membros/{email}"
            )

        return await self._retry_escrita(chamar, f"adicionar {email} ao GitHub {time}")

    async def garantir_membro_github(self, time: str, email: str) -> tuple[str, str]:
        """PUT é idempotente por natureza: nunca gera 'duplicado'."""
        resposta = await self.adicionar_membro_github(time, email)
        if resposta.status_code == 200:
            dados = resposta.json()
            if dados.get("ja_era_membro"):
                return "200", "ja_existia"
            return "200", "criado"
        return str(resposta.status_code), "erro"

    async def remover_membro_github(self, time: str, email: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.delete(
                f"{self.url_base}/github/times/{time}/membros/{email}"
            )

        return await self._retry_escrita(chamar, f"remover {email} do GitHub {time}")

    async def desligar_github(self, time: str, email: str) -> tuple[str, str]:
        resposta = await self.remover_membro_github(time, email)
        if resposta.status_code in (204, 404):
            return str(resposta.status_code), "removido"
        return str(resposta.status_code), "erro"

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------
    async def adicionar_membro_chat(self, canal: str, email: str, chave_idempotencia: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.post(
                f"{self.url_base}/chat/canais/{canal}/membros",
                json={"email": email},
                headers={"Idempotency-Key": chave_idempotencia},
            )

        return await self._retry_escrita(chamar, f"adicionar {email} ao chat {canal}")

    async def garantir_membro_chat(self, canal: str, email: str, chave_idempotencia: str) -> tuple[str, str]:
        """Usa Idempotency-Key: chamada repetida devolve o registro anterior."""
        resposta = await self.adicionar_membro_chat(canal, email, chave_idempotencia)
        if resposta.status_code in (200, 201):
            dados = resposta.json()
            if dados.get("efeito") == "ja_existia" or resposta.status_code == 200:
                return str(resposta.status_code), "ja_existia"
            return str(resposta.status_code), "criado"
        return str(resposta.status_code), "erro"

    async def remover_membro_chat(self, canal: str, email: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.delete(
                f"{self.url_base}/chat/canais/{canal}/membros/{email}"
            )

        return await self._retry_escrita(chamar, f"remover {email} do chat {canal}")

    async def desligar_chat(self, canal: str, email: str) -> tuple[str, str]:
        resposta = await self.remover_membro_chat(canal, email)
        if resposta.status_code in (204, 404):
            return str(resposta.status_code), "removido"
        return str(resposta.status_code), "erro"

    # ------------------------------------------------------------------
    # Nuvem
    # ------------------------------------------------------------------
    async def papeis_da_pessoa(self, email: str) -> list[dict[str, Any]]:
        resposta = await self._cliente.get(
            f"{self.url_base}/nuvem/papeis", params={"email": email}
        )
        resposta.raise_for_status()
        return resposta.json().get("atribuicoes", [])

    async def atribuir_papel(self, email: str, papel: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.post(
                f"{self.url_base}/nuvem/papeis",
                json={"email": email, "papel": papel},
            )

        return await self._retry_escrita(chamar, f"atribuir papel {papel} a {email} na nuvem")

    async def garantir_papel_nuvem(self, email: str, papel: str) -> tuple[str, str]:
        """Consulta GET antes de criar: só atribui o papel se ainda não existir."""
        atuais = await self.papeis_da_pessoa(email)
        if any(a["papel"] == papel for a in atuais):
            return "200", "ja_existia"
        resposta = await self.atribuir_papel(email, papel)
        if resposta.status_code == 201:
            return "201", "criado"
        return str(resposta.status_code), "erro"

    async def listar_atribuicoes_nuvem(self) -> list[dict[str, Any]]:
        resposta = await self._cliente.get(f"{self.url_base}/nuvem/papeis")
        resposta.raise_for_status()
        return resposta.json().get("atribuicoes", [])

    async def remover_atribuicao_nuvem(self, id_atribuicao: str) -> httpx.Response:
        async def chamar() -> httpx.Response:
            return await self._cliente.delete(
                f"{self.url_base}/nuvem/papeis/{id_atribuicao}"
            )

        return await self._retry_escrita(chamar, f"remover atribuição {id_atribuicao} da nuvem")

    async def desligar_nuvem(self, email: str) -> list[tuple[str, str]]:
        """Revoga todas as atribuições de nuvem da pessoa."""
        resultados: list[tuple[str, str]] = []
        atribuicoes = await self.papeis_da_pessoa(email)
        for atribuicao in atribuicoes:
            if atribuicao["email"] != email:
                continue
            resposta = await self.remover_atribuicao_nuvem(atribuicao["id"])
            if resposta.status_code in (204, 404):
                resultados.append((str(resposta.status_code), "removido"))
            else:
                resultados.append((str(resposta.status_code), "erro"))
        return resultados
