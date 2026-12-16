"""Cálculo de acessos a partir de dados/politica.json.

Esta é a Garantia 1: quem decide o acesso é a política, aplicada em código.
O modelo de linguagem não escolhe, não acrescenta e não remove acessos.
"""

import json
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"


def carregar_politica(caminho: Path = CAMINHO_POLITICA) -> dict[str, Any]:
    with caminho.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def calcular_acessos(politica: dict[str, Any], time: str, nivel: str) -> dict[str, Any]:
    """Aplica a política a um time e um nível e devolve os acessos esperados.

    Soma os três blocos: `todos`, `por_time[time]` e `por_nivel[nivel]`.
    """
    todos = politica.get("todos", {})
    do_time = politica.get("por_time", {}).get(time, {})
    do_nivel = politica.get("por_nivel", {}).get(nivel, {})
    camadas = (todos, do_time, do_nivel)
    return {
        "email": any(camada.get("email", False) for camada in camadas),
        "times_github": _sem_repetir([t for c in camadas for t in c.get("times_github", [])]),
        "canais": _sem_repetir([t for c in camadas for t in c.get("canais", [])]),
        "papeis_nuvem": _sem_repetir([t for c in camadas for t in c.get("papeis_nuvem", [])]),
    }


def separar_sensiveis(
    acessos: dict[str, Any], politica: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Separa acessos em normais e sensíveis com base no bloco `sensiveis` da política.

    Devolve (normais, sensiveis), cada um com a mesma estrutura de `calcular_acessos`.
    """
    sensiveis_politica = politica.get("sensiveis", {})
    sensiveis_times = set(sensiveis_politica.get("times_github", []))
    sensiveis_papeis = set(sensiveis_politica.get("papeis_nuvem", []))
    sensiveis_canais = set(sensiveis_politica.get("canais", []))

    normais = {
        "email": acessos["email"],
        "times_github": [t for t in acessos["times_github"] if t not in sensiveis_times],
        "canais": [c for c in acessos["canais"] if c not in sensiveis_canais],
        "papeis_nuvem": [p for p in acessos["papeis_nuvem"] if p not in sensiveis_papeis],
    }
    sensiveis = {
        "email": False,
        "times_github": [t for t in acessos["times_github"] if t in sensiveis_times],
        "canais": [c for c in acessos["canais"] if c in sensiveis_canais],
        "papeis_nuvem": [p for p in acessos["papeis_nuvem"] if p in sensiveis_papeis],
    }
    return normais, sensiveis
