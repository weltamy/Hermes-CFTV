# -*- coding: utf-8 -*-
"""
agente_plano.py -- decide, SEM tocar em DVR nem em banco, o que o agente de lote corrige e o que so informa.
Regras = padroes conferidos em uso real. Na duvida: pendencia, nunca acao.
So ISAPI (Hikvision/JFL): no Intelbras e preciso olhar a imagem depois de mexer no OSD, entao se faz a parte.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import hermes_config as _hc

# Leitura falsa conferida (JFL): so informar
FIRMWARE_SO_INFORMAR = {"V3.4.1", "V3.4.76"}
NOMES_DE_FABRICA = {"EMBEDDED NET DVR", "DVR", "XVR", "MHDX", "IMHDX"}
_CANAL_GENERICO = re.compile(r"(?:CAM|CAMERA|CÂMERA|IPCAMERA|CANAL|CH|CHANNEL)[ ._-]*0*(\d+)")
_EXCECAO = {"hd_erro": ("diskerror", "beep+center"), "gravacao_falha": ("recordingfailure", "center"),
            "disco_cheio": ("diskfull", "nenhuma"), "rede_desconectada": ("nicbroken", "nenhuma"),
            "ip_conflito": ("ipconflict", "nenhuma"), "acesso_ilegal": ("illaccess", "nenhuma"),
            "video_anormal": ("badvideo", "nenhuma"), "resolucao_incompativel": ("resolutionmismatch", "nenhuma")}
# item do checador -> acao do corrigir_dvr, quando basta o valor achado ser um destes (None = qualquer valor lido)
_GERAL_ISAPI = {"ddns": ("ddns-off", {"true"}), "p2p": ("p2p-off", {"true"}),
                "hora.fuso_cidade": ("fuso", None), "regiao": ("regiao", None)}
_CANAL_ISAPI = {"osd.dia_semana": ("semana", {"false"}), "osd.data": ("data", None), "osd.fonte": ("fonte", None),
                "principal.audio": ("audio-off", {"true"}), "principal.h265plus": ("h265plus", {"false"})}
_ORDEM = ("ntp", "regiao", "fuso", "idioma", "p2p-off", "ddns-off", "gatilho", "nome-canal", "videoloss-off", "videoloss-on",
          "gravacao", "semana", "data", "fonte", "audio-off", "codec", "fps", "vbr", "media", "h265plus", "nome")


@dataclass(frozen=True)
class Leitura:
    """O que a coleta mostrou. nomes/com_video: canal -> nome / tem imagem agora (None = nao lido)."""
    jfl: bool
    modelo: str
    firmware: str
    nome_dvr: str
    nome_esperado: str
    difs: tuple[tuple[str, object, object], ...]
    nomes: dict[int, str] = field(default_factory=dict)
    com_video: dict[int, bool | None] = field(default_factory=dict)
    smart: dict[int, bool] = field(default_factory=dict)       # H.265+ ligado agora
    movimento: dict[int, bool] = field(default_factory=dict)   # deteccao de movimento ligada


@dataclass(frozen=True)
class Plano:
    acoes: tuple[str, ...]
    depois_do_reinicio: tuple[str, ...]
    pendencias: tuple[str, ...]


def faixa(canais: list[int]) -> str:
    return ",".join(map(str, sorted(set(canais))))


def nome_dvr_seguro(atual: str | None, esperado: str) -> bool:
    """So troca nome de fabrica ou o mesmo prefixo+codigo escrito de outro jeito (`CA - 63A`, `42 - CB`).
    Qualquer outro nome pode ser proposital (`CENTRAL X - 126`)."""
    def partes(t: str) -> list[str]:
        return sorted(re.findall(r"[^\W\d_]+|\d+", t.upper()))
    atual = (atual or "").strip()
    return atual.upper() in NOMES_DE_FABRICA or (bool(atual) and partes(atual) == partes(esperado))


def nome_canal_seguro(atual: str | None, n: int) -> bool:
    """`CAM 1`, `Camera 1`, `CAMERA 01` no canal 1 -> Camera 01. Nome por local ou numero de outro canal: nao."""
    m = _CANAL_GENERICO.fullmatch((atual or "").strip().upper())
    return bool(m) and int(m[1]) == n


def _sem_camera(nome: str | None) -> bool:
    return (nome or "").strip().upper().replace("Â", "A") == "SEM CAMERA"


def nome_certo(atual: str | None, n: int) -> str:
    return "SEM CAMERA" if _sem_camera(atual) else f"Camera {n:02d}"


def _grava_por_movimento(l: Leitura) -> bool:
    """Se o menu oferece MOTION. V4.30 do Hikvision nao tem; JFL e V3 nao se mexe."""
    m = re.match(r"V(\d+)\.(\d+)", l.firmware)
    return not l.jfl and bool(m) and int(m[1]) == 4 and int(m[2]) != 30


def _planejar_canal(l: Leitura, n: int, item: str, achado: object) -> tuple[str | None, str]:
    """(acao, "") ou (None, motivo de so informar)."""
    texto, nome = str(achado), l.nomes.get(n, "")
    if item == "nome":
        if _sem_camera(nome) and not l.com_video.get(n):
            return "nome-canal", ""
        if not nome_canal_seguro(nome, n):
            return None, f"nome {nome!r} fora do padrao: confirmar"
        return ("nome-canal", "") if l.com_video.get(n) else (None, f"nome {nome!r} e sem video: e SEM CAMERA?")
    if item == "videoloss":
        if _sem_camera(nome):
            return (None, "SEM CAMERA com imagem: conferir o nome") if l.com_video.get(n) else ("videoloss-off", "")
        if l.com_video.get(n):
            return "videoloss-on", ""
        return None, "video loss desligado e canal sem video: tem camera?" if l.com_video.get(n) is False else \
            "video loss desligado: conferir se ha camera"
    if item == "grav_principal":
        if not re.fullmatch(r"ON 7 blocos 24h AllEvent", texto):
            return None, f"gravacao {texto}: conferir"
        if not l.movimento.get(n):
            return None, f"gravacao {texto} e deteccao de movimento desligada: conferir"
        return ("gravacao", "") if _grava_por_movimento(l) else (
            None, "gravacao AllEvent: o firmware parece nao ter gravacao por movimento")
    if item == "principal.fps":
        return ("fps", "") if texto.endswith("(padrao 15)") else (None, f"fps {texto}")
    if item == "principal.bitrate":
        if not texto.endswith("(padrao 1536)"):
            return None, f"taxa {texto}"
        return ("media", "") if l.smart.get(n) else (None, f"taxa {texto} sem H.265+")
    if item == "principal.codec":
        return ("codec", "") if texto == "H.264 (padrao H.265)" else (None, f"codec {texto}")
    if item == "principal.tipo_taxa":
        return ("vbr", "") if texto.startswith("CBR ") else (None, f"tipo de taxa {texto}")
    if item == "osd.fonte" and not re.fullmatch(r"\d+\*\d+", texto):
        return None, f"fonte do OSD {texto}: conferir na tela"   # V3 usa codigo numerico
    acao, valores = _CANAL_ISAPI.get(item, (None, None))
    if acao and achado is not None and (valores is None or texto in valores):
        return acao, ""
    return None, f"{item} = {texto}"


def _planejar_geral(l: Leitura, item: str, achado: object) -> tuple[str | None, str]:
    texto = str(achado)
    if achado is None:
        return None, f"{item} nao lido"
    if item in ("ntp.servidor", "ntp.intervalo_min", "ntp.porta"):
        return "ntp", ""
    if item == "idioma":
        return (None, "idioma sem rota") if texto.startswith("(") else (f"idioma={_hc.cfg('agente.idioma')}", "")
    if item.startswith("excecao.") and item[8:] in _EXCECAO:
        return "gatilho={}:{}".format(*_EXCECAO[item[8:]]), ""
    acao, valores = _GERAL_ISAPI.get(item, (None, None))
    if acao and (valores is None or texto in valores):
        return acao, ""
    return None, f"{item} = {texto}"


def planejar(l: Leitura) -> Plano:
    gerais: set[str] = set()
    por_canal: dict[str, list[int]] = {}
    pendencias: dict[str, list[int]] = {}
    for chave, _, achado in l.difs:
        m = re.match(r"c(\d+)\.(.*)", chave)
        if "ALERTA" in str(achado):   # sensibilidade: item protegido, nunca vira acao
            pendencias.setdefault(f"sensibilidade {achado}", []).append(int(m[1]) if m else 0)
            continue
        n = int(m[1]) if m else 0
        acao, motivo = _planejar_canal(l, n, m[2], achado) if m else _planejar_geral(l, chave, achado)
        if not acao:
            pendencias.setdefault(motivo, []).append(n)
        elif m:
            por_canal.setdefault(acao, []).append(n)
        else:
            gerais.add(acao)
    if not l.nome_esperado:
        pendencias["cliente vazio no cadastro: nome do DVR nao conferido"] = [0]
    elif l.nome_dvr != l.nome_esperado:
        if nome_dvr_seguro(l.nome_dvr, l.nome_esperado):
            gerais.add(f"nome={l.nome_esperado}")
        else:
            pendencias[f"nome do DVR {l.nome_dvr!r}, esperado {l.nome_esperado!r}"] = [0]
    # a taxa que so depende do H.265+ que vai ser ligado agora se acerta depois do reinicio
    ligando = por_canal.get("h265plus", [])
    for motivo in [p for p in pendencias if p.startswith("taxa ") and p.endswith("sem H.265+")]:
        resto = [n for n in pendencias.pop(motivo) if n not in ligando]
        if resto:
            pendencias[motivo] = resto
    # canal que passa a VBR com o H.265+ ja ligado: a media tambem precisa ficar em 1536
    em_vbr = [n for n in por_canal.get("vbr", []) if l.smart.get(n) and n not in por_canal.get("media", [])]
    if em_vbr:
        por_canal["media"] = [*por_canal.get("media", []), *em_vbr]
    acoes = sorted(gerais)
    for acao, canais in por_canal.items():
        acoes += [f"nome-canal={n}:{nome_certo(l.nomes.get(n), n)}" for n in canais] if acao == "nome-canal" else [f"{acao}={faixa(canais)}"]
    acoes.sort(key=lambda a: _ORDEM.index(a.partition("=")[0]))
    textos = [p + (f" (canais {faixa(c)})" if any(c) else "") for p, c in pendencias.items()]
    if l.firmware in FIRMWARE_SO_INFORMAR:
        return Plano((), (), tuple([f"firmware {l.firmware} so informa (leitura nao confiavel)"] + acoes + textos))
    return Plano(tuple(acoes), (f"media={faixa(ligando)}",) if ligando else (), tuple(textos))
