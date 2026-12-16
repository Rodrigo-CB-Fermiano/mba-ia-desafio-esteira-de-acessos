"""Cliente MCP para consultar o diretório da empresa.

O diretório é consultado exclusivamente pelo servidor MCP em
http://localhost:8765/mcp, nunca lendo dados/diretorio.json diretamente.
Isso é requisito do desafio (passo 12 dos critérios de aceite).
"""

from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


class ClienteMCP:
    """Cliente assíncrono para o servidor MCP streamable-HTTP da Nimbus.

    Usa o cliente oficial do pacote `mcp`, que gerencia corretamente a
    sessão streamable-HTTP (incluindo MCP-Session-Id).
    """

    def __init__(self, url: str = "http://localhost:8765/mcp") -> None:
        self.url = url

    async def _chamar(self, nome: str, argumentos: dict[str, Any]) -> dict[str, Any]:
        async with streamablehttp_client(self.url) as (leitura, escrita, _):
            async with ClientSession(leitura, escrita) as sessao:
                await sessao.initialize()
                resultado = await sessao.call_tool(nome, argumentos)
                for bloco in resultado.content:
                    if hasattr(bloco, "text"):
                        import json

                        try:
                            return json.loads(bloco.text)
                        except json.JSONDecodeError:
                            return {"texto": bloco.text}
        return {}

    async def listar_times(self) -> dict[str, Any]:
        return await self._chamar("listar_times", {})

    async def consultar_time(self, nome_ou_id: str) -> dict[str, Any]:
        return await self._chamar("consultar_time", {"nome_ou_id": nome_ou_id})

    async def listar_cargos(self) -> dict[str, Any]:
        return await self._chamar("listar_cargos", {})

    async def consultar_colaborador(self, nome_ou_email: str) -> dict[str, Any]:
        return await self._chamar("consultar_colaborador", {"nome_ou_email": nome_ou_email})

    async def fechar(self) -> None:
        pass
