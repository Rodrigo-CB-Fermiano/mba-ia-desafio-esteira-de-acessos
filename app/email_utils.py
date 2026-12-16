"""Utilitários para endereços de e-mail da Nimbus.

O endereço é: primeiro nome + último sobrenome, minúsculas, sem acentos,
separados por ponto, seguidos de @nimbus.dev.
"""

import unicodedata


def normalizar_texto(texto: str) -> str:
    """Remove acentos e converte para minúsculas."""
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def gerar_email(nome_completo: str) -> str:
    """Gera o e-mail corporativo a partir do nome completo.

    Exemplo: "Carla Mendes" -> "carla.mendes@nimbus.dev"
    """
    partes = nome_completo.strip().split()
    if len(partes) < 2:
        # Sobrenome ausente: usa o próprio nome como sobrenome
        primeiro = normalizar_texto(partes[0])
        ultimo = primeiro
    else:
        primeiro = normalizar_texto(partes[0])
        ultimo = normalizar_texto(partes[-1])
    return f"{primeiro}.{ultimo}@nimbus.dev"
