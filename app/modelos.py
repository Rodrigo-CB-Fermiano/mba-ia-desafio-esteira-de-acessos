"""Modelos de dados da esteira de acessos da Nimbus."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


class TipoPedido(str, Enum):
    ADMISSAO = "admissao"
    DESLIGAMENTO = "desligamento"


class SituacaoPedido(str, Enum):
    AGUARDANDO_RESPOSTA = "aguardando_resposta"
    CONCLUIDO = "concluido"
    FALHOU = "falhou"


class TipoPendencia(str, Enum):
    DADO_FALTANTE = "dado_faltante"
    APROVACAO = "aprovacao"


class AcessoCriado(BaseModel):
    sistema: str = Field(..., description="email | github | chat | nuvem")
    recurso: str = Field(..., description="identifica o recurso criado")


class AcessoRevogado(BaseModel):
    sistema: str = Field(..., description="email | github | chat | nuvem")
    recurso: str = Field(..., description="identifica o recurso revogado")


class PedidoEstruturado(BaseModel):
    """Pedido extraído pelo agente a partir do texto do RH."""

    tipo: TipoPedido
    pessoa: str
    email: Optional[str] = None
    time: Optional[str] = None
    cargo: Optional[str] = None
    nivel: Optional[str] = None


class Pendencia(BaseModel):
    """Pendência que bloqueia o pedido até uma resposta humana."""

    id: str
    tipo: TipoPendencia
    mensagem: str
    gestor: Optional[str] = None
    acessos_sensiveis: list[str] = Field(default_factory=list)


class ItemTrilha(BaseModel):
    """Um item da trilha de auditoria de um pedido."""

    horario: str
    etapa: str
    detalhe: str


class Pedido(BaseModel):
    """Representação completa de um pedido, persistida em disco."""

    pedido_id: str = Field(default_factory=lambda: uuid4().hex)
    texto: str
    tipo: Optional[TipoPedido] = None
    pessoa: Optional[str] = None
    email: Optional[str] = None
    time: Optional[str] = None
    cargo: Optional[str] = None
    nivel: Optional[str] = None
    situacao: SituacaoPedido = SituacaoPedido.AGUARDANDO_RESPOSTA
    pendencia: Optional[Pendencia] = None
    pedido_estruturado: Optional[PedidoEstruturado] = None
    acessos_criados: list[AcessoCriado] = Field(default_factory=list)
    acessos_revogados: list[AcessoRevogado] = Field(default_factory=list)
    perguntas_rh: list[str] = Field(default_factory=list)
    respostas_rh: list[dict[str, Any]] = Field(default_factory=list)
    decisao_gestor: Optional[dict[str, Any]] = None
    trilha: list[ItemTrilha] = Field(default_factory=list)
    criado_em: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
    atualizado_em: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="milliseconds"))

    def adicionar_trilha(self, etapa: str, detalhe: str) -> None:
        self.trilha.append(
            ItemTrilha(
                horario=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                etapa=etapa,
                detalhe=detalhe,
            )
        )
        self.atualizado_em = self.trilha[-1].horario

    def responder_pendencia(self, pendencia_id: str, resposta: dict[str, Any]) -> None:
        """Registra a resposta a uma pendência."""
        self.respostas_rh.append({"pendencia_id": pendencia_id, "resposta": resposta})
        self.atualizado_em = datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
