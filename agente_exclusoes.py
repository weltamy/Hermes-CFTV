# -*- coding: utf-8 -*-
"""Lista de exclusao do agente de correcoes.

DVRs listados em agente_exclusoes.json -- por codigo ou por texto no nome (ex.: SEDE) -- NAO podem
ser modificados pelo agente nem pelas skills (renomear, corrigir configuracao) sem permissao
explicita do operador. "liberados": codigos que a regra do nome nao bloqueia. Ler/checar continua
liberado. "itens": configuracoes que nao se altera em
nenhum DVR (ex.: movimento.sensib) -- ver item_protegido().

Uso:
    from agente_exclusoes import excluido
    motivo = excluido("44", "CLIENTE SEDE - 44")   # -> str com o motivo, ou None se liberado
"""
from __future__ import annotations

import json
import os

ARQUIVO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agente_exclusoes.json")


def _normalizar(codigo: str) -> str:
    """'48 - A' / '48A' / '48 A' -> '48A' (mesma chave para qualquer grafia)."""
    return "".join(ch for ch in (codigo or "").upper() if ch.isalnum())


def carregar(arquivo: str = ARQUIVO) -> dict:
    """Le a lista. Sem o arquivo = lista vazia (nada excluido); arquivo ilegivel levanta erro.
    Modelo: agente_exclusoes.example.json."""
    try:
        with open(arquivo, encoding="utf-8") as f:
            dados = json.load(f)
    except FileNotFoundError:
        dados = {}
    return {"nome_contem": tuple(dados.get("nome_contem") or ()), "dvrs": tuple(dados.get("dvrs") or ()),
            "liberados": tuple(dados.get("liberados") or ()),
            "itens": tuple(dados.get("itens") or ()), "canais": tuple(dados.get("canais") or ())}


def excluido(codigo: str, nome_atual: str | None = None, arquivo: str = ARQUIVO) -> str | None:
    """Motivo da exclusao, ou None se o agente pode mexer. Erro ao ler a lista = bloqueia (seguro)."""
    try:
        dados = carregar(arquivo)
    except (OSError, ValueError) as exc:
        return f"lista de exclusao ilegivel ({exc.__class__.__name__}): nada e alterado"
    chave = _normalizar(codigo)
    for item in dados["dvrs"]:
        if _normalizar(str(item.get("codigo", ""))) == chave:
            return f"{item.get('unidade', '')}: {item.get('motivo', 'na lista de exclusao')}".strip(": ")
    if any(_normalizar(str(item.get("codigo", ""))) == chave for item in dados["liberados"]):
        return None   # excecao da regra do nome; quem esta em "dvrs" continua bloqueado
    nome = (nome_atual or "").upper()
    for regra in dados["nome_contem"]:
        texto = str(regra.get("texto", "")).upper()
        if texto and texto in nome:
            return f"nome contem '{texto}': {regra.get('motivo', '')}".rstrip(": ")
    return None


def item_protegido(item: str, arquivo: str = ARQUIVO) -> str | None:
    """Item de configuracao (chave do checador, ex. 'movimento.sensib') que o agente nao altera em
    NENHUM DVR sem permissao: devolve o motivo, ou None. Lista ilegivel = protegido (seguro)."""
    try:
        dados = carregar(arquivo)
    except (OSError, ValueError) as exc:
        return f"lista de exclusao ilegivel ({exc.__class__.__name__}): nada e alterado"
    for regra in dados["itens"]:
        if regra.get("item") == item:
            return regra.get("motivo") or "item protegido"
    return None


def canal_especial(codigo: str, canal: int, arquivo: str = ARQUIVO) -> str | None:
    """Canal com ajuste tecnico (ex. recebe a saida de video de outro DVR): o checador nao cobra o
    nome e o agente nao altera o canal sem permissao. Devolve o motivo, ou None. Lista ilegivel =
    protegido (seguro)."""
    try:
        dados = carregar(arquivo)
    except (OSError, ValueError) as exc:
        return f"lista de exclusao ilegivel ({exc.__class__.__name__}): nada e alterado"
    chave = _normalizar(codigo)
    for regra in dados["canais"]:
        if _normalizar(str(regra.get("codigo", ""))) == chave and int(regra.get("canal", 0)) == int(canal):
            return regra.get("motivo") or "canal com ajuste tecnico"
    return None


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("uso: python agente_exclusoes.py <codigo> [nome_atual]")
        sys.exit(2)
    m = excluido(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(f"EXCLUIDO: {m}" if m else "liberado")
