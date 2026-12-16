"""API da esteira de acessos da Nimbus.

Expõe o contrato definido no desafio:
- POST /pedidos          -> abre um pedido (201)
- POST /pedidos/{id}/respostas  -> responde uma pendência (200 / 409)
- GET /pedidos/{id}      -> consulta um pedido (200 / 404)
- GET /pedidos/{id}/trilha      -> trilha de auditoria (200 / 404)

A API responde em http://localhost:8000 e sobe com:
    uv run nimbus-api
"""

import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.cliente_mcp import ClienteMCP
from app.cliente_sistemas import ClienteSistemas
from app.modelos import Pedido
from app.workflow import Workflow

# Carrega .env se existir (não versionado)
load_dotenv()

SISTEMAS_URL = os.getenv("NIMBUS_SISTEMAS_URL", "http://localhost:8100")
DIRETORIO_URL = os.getenv("NIMBUS_DIRETORIO_URL", "http://localhost:8765/mcp")

# Instâncias globais (inicializadas no lifespan)
workflow: Workflow | None = None
cliente_sistemas: ClienteSistemas | None = None
cliente_mcp: ClienteMCP | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global workflow, cliente_sistemas, cliente_mcp

    cliente_sistemas = ClienteSistemas(url_base=SISTEMAS_URL)
    cliente_mcp = ClienteMCP(url=DIRETORIO_URL)
    workflow = Workflow(cliente_mcp=cliente_mcp, cliente_sistemas=cliente_sistemas)

    yield

    if cliente_sistemas:
        await cliente_sistemas.fechar()
    if cliente_mcp:
        cliente_mcp.fechar()


app = FastAPI(title="Nimbus - Esteira de Acessos", lifespan=lifespan)


@app.exception_handler(Exception)
async def erro_nao_tratado(request: Request, exc: Exception):
    import traceback

    traceback.print_exc()
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {str(exc)}"},
    )


def _pedido_para_resposta(pedido: Pedido) -> dict:
    """Monta o objeto de resposta padronizado das rotas de pedidos."""
    pendencia_dict = None
    if pedido.pendencia is not None:
        pendencia_dict = {
            "id": pedido.pendencia.id,
            "tipo": pedido.pendencia.tipo,
            "mensagem": pedido.pendencia.mensagem,
        }
        if pedido.pendencia.gestor:
            pendencia_dict["gestor"] = pedido.pendencia.gestor
        if pedido.pendencia.acessos_sensiveis:
            pendencia_dict["acessos_sensiveis"] = pedido.pendencia.acessos_sensiveis

    pedido_estruturado_dict = None
    if pedido.pedido_estruturado is not None:
        pe = pedido.pedido_estruturado
        pedido_estruturado_dict = {
            "tipo": pe.tipo,
            "pessoa": pe.pessoa,
        }
        if pe.email:
            pedido_estruturado_dict["email"] = pe.email
        if pe.time:
            pedido_estruturado_dict["time"] = pe.time
        if pe.cargo:
            pedido_estruturado_dict["cargo"] = pe.cargo
        if pe.nivel:
            pedido_estruturado_dict["nivel"] = pe.nivel

    return {
        "pedido_id": pedido.pedido_id,
        "situacao": pedido.situacao,
        "pendencia": pendencia_dict,
        "pedido": pedido_estruturado_dict,
        "acessos": {
            "criados": [
                {"sistema": a.sistema, "recurso": a.recurso} for a in pedido.acessos_criados
            ],
            "revogados": [
                {"sistema": a.sistema, "recurso": a.recurso} for a in pedido.acessos_revogados
            ],
        },
    }


@app.post("/pedidos", status_code=201)
async def abrir_pedido( corpo: dict ):
    """Abre um novo pedido de admissão ou desligamento."""
    if workflow is None:
        raise HTTPException(status_code=500, detail="Workflow não inicializado")

    texto = corpo.get("texto")
    if not texto or not isinstance(texto, str):
        raise HTTPException(status_code=422, detail="Campo 'texto' é obrigatório")

    pedido = await workflow.abrir_pedido(texto)
    return _pedido_para_resposta(pedido)


@app.post("/pedidos/{pedido_id}/respostas")
async def responder_pendencia(pedido_id: str, corpo: dict):
    """Responde a uma pendência de dado_faltante ou aprovacao."""
    if workflow is None:
        raise HTTPException(status_code=500, detail="Workflow não inicializado")

    pendencia_id = corpo.get("pendencia_id")
    resposta = corpo.get("resposta")

    if not pendencia_id or not isinstance(pendencia_id, str):
        raise HTTPException(status_code=422, detail="Campo 'pendencia_id' é obrigatório")
    if not isinstance(resposta, dict):
        raise HTTPException(status_code=422, detail="Campo 'resposta' é obrigatório")

    # Verificar se a pendência existe antes de processar
    pedido_atual = workflow.carregar(pedido_id)
    if pedido_atual is None:
        raise HTTPException(status_code=404, detail=f"Pedido {pedido_id} não encontrado")
    if pedido_atual.pendencia is None or pedido_atual.pendencia.id != pendencia_id:
        raise HTTPException(status_code=409, detail=f"Pendência {pendencia_id} não existe neste pedido")

    try:
        pedido = await workflow.responder_pendencia(pedido_id, pendencia_id, resposta)
    except ValueError as erro:
        raise HTTPException(status_code=409, detail=str(erro))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Pedido {pedido_id} não encontrado")

    return _pedido_para_resposta(pedido)


@app.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str):
    """Consulta o estado de um pedido."""
    if workflow is None:
        raise HTTPException(status_code=500, detail="Workflow não inicializado")

    pedido = workflow.carregar(pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail=f"Pedido {pedido_id} não encontrado")
    return _pedido_para_resposta(pedido)


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str):
    """Consulta a trilha de auditoria de um pedido."""
    if workflow is None:
        raise HTTPException(status_code=500, detail="Workflow não inicializado")

    pedido = workflow.carregar(pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail=f"Pedido {pedido_id} não encontrado")

    trilha = [
        {"horario": item.horario, "etapa": item.etapa, "detalhe": item.detalhe}
        for item in pedido.trilha
    ]
    return {"pedido_id": pedido_id, "trilha": trilha}


def main():
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
