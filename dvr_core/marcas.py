# -*- coding: utf-8 -*-
"""
dvr_core/marcas.py -- registro unico das marcas de equipamento.

Cada marca diz:
  familia  -- protocolo de gerencia: "isapi" (Hikvision/JFL), "rpc2" (Intelbras/Dahua)
              ou "onvif" (ONVIF + LAPI, INPEX/Uniview). Monitor, diagnostico, serial,
              gateway e retencao escolhem o caminho pela familia.
  rtsp     -- padrao de URL RTSP, de uma das marcas embutidas (hikvision, jfl,
              intelbras, inpex). Stream, bot, prints e P/B montam as URLs por ele.
  nome     -- como aparece no painel.
  modelos  -- prefixos/trechos de modelo para autodetectar a marca (opcional).

Marca nova que fala um protocolo ja suportado entra pelo hermes.toml, sem codigo:

    [marcas.dahua]
    nome = "DAHUA"
    familia = "rpc2"
    rtsp = "intelbras"
    modelos = ["DH-", "XVR"]

Familia nova (outro protocolo) ainda precisa de codigo em dvr_core/.
"""
import logging

import hermes_config as _hc

logger = logging.getLogger("hermes")

FAMILIAS = ("isapi", "rpc2", "onvif")
PERFIS_RTSP = ("hikvision", "jfl", "intelbras", "inpex")

EMBUTIDAS = {
    "hikvision": {"nome": "HIKVISION", "familia": "isapi", "rtsp": "hikvision",
                  "modelos": ["DS-", "IDS-", "HIK"]},
    "jfl":       {"nome": "JFL", "familia": "isapi", "rtsp": "jfl",
                  "modelos": ["DHD-", "WD-", "JFL"]},
    "intelbras": {"nome": "INTELBRAS", "familia": "rpc2", "rtsp": "intelbras",
                  "modelos": ["MHDX", "INVD", "NVD", "INTELBRAS"]},
    "inpex":     {"nome": "INPEX", "familia": "onvif", "rtsp": "inpex",
                  "modelos": ["IPX-"]},
}


def _carregar():
    marcas = {k: dict(v) for k, v in EMBUTIDAS.items()}
    for chave, extra in (_hc.cfg("marcas") or {}).items():
        if not isinstance(extra, dict):
            continue
        chave = str(chave).strip().lower()
        base = marcas.get(chave, {"nome": chave.upper(), "familia": "", "rtsp": "", "modelos": []})
        base.update({k: v for k, v in extra.items() if k in ("nome", "familia", "rtsp", "modelos")})
        base["familia"] = str(base.get("familia") or "").lower()
        base["rtsp"] = str(base.get("rtsp") or "").lower()
        if base["familia"] not in FAMILIAS:
            logger.warning("Marcas: %s ignorada -- familia %r invalida (use %s)",
                           chave, base["familia"], ", ".join(FAMILIAS))
            continue
        if base["rtsp"] not in PERFIS_RTSP:
            logger.warning("Marcas: %s ignorada -- rtsp %r invalido (use %s)",
                           chave, base["rtsp"], ", ".join(PERFIS_RTSP))
            continue
        base["modelos"] = [str(m).upper() for m in (base.get("modelos") or [])]
        marcas[chave] = base
    return marcas


MARCAS = _carregar()
# Marca usada quando o cadastro nao diz nenhuma valida (dvr.marca_padrao no hermes.toml).
PADRAO = str(_hc.cfg("dvr.marca_padrao", "hikvision") or "hikvision").lower()
if PADRAO not in MARCAS:
    PADRAO = "hikvision"


def de_familia(familia):
    """Tupla das marcas de uma familia (ex.: de_familia("isapi"))."""
    return tuple(k for k, v in MARCAS.items() if v["familia"] == familia)


def valida(tipo):
    return str(tipo or "").strip().lower() in MARCAS


def normalizar(tipo):
    """Marca do cadastro -> chave valida (PADRAO quando vazia ou desconhecida)."""
    t = str(tipo or "").strip().lower()
    return t if t in MARCAS else PADRAO


def familia(tipo):
    m = MARCAS.get(str(tipo or "").strip().lower())
    return m["familia"] if m else ""


def perfil_rtsp(tipo):
    """Marca -> padrao de URL RTSP embutido. Desconhecida: devolve como veio
    (quem chama ja trata o caso "tenta todos os padroes")."""
    t = str(tipo or "").strip().lower()
    m = MARCAS.get(t)
    return m["rtsp"] if m else t


def nome(tipo):
    m = MARCAS.get(str(tipo or "").strip().lower())
    return m["nome"] if m else str(tipo or "").upper()


def por_modelo(modelo):
    """Marca pelo modelo (prefixo ou trecho), ou "". Os prefixos mais longos
    vencem: "IPX-NVR..." e INPEX, nao Intelbras por conter "NVR"."""
    m = str(modelo or "").upper().strip()
    if not m:
        return ""
    candidatos = []
    for chave, info in MARCAS.items():
        for trecho in info.get("modelos") or []:
            if m.startswith(trecho):
                candidatos.append((2, len(trecho), chave))
            elif trecho in m:
                candidatos.append((1, len(trecho), chave))
    return max(candidatos)[2] if candidatos else ""
