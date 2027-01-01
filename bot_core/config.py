# -*- coding: utf-8 -*-
"""bot_core/config.py -- CONFIGURACAO: config do painel (/api/bot/config) com contingencia saida_bot.json
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (ARQUIVO_DVRS, PANEL_API_TOKEN, json, logging, os, requests, threading, time)  # noqa: F401

# =============================================================================
# CONFIGURAÇÃO
# =============================================================================

# Fase 2.3: a config (DVRs, senhas, controle de acesso) vem do PAINEL
# (/api/bot/config, so token + loopback, com ETag). O saida_bot.json virou
# so contingencia: usado se o painel nao responder e nao houver copia em
# memoria (ex.: bot subindo com o painel parado).
from .base import _url_painel
PANEL_BOT_CONFIG_URL = _url_painel("PANEL_BOT_CONFIG_URL", "/api/bot/config")
_cfg_painel      = {"etag": None, "corpo": None}
_cfg_painel_lock = threading.Lock()


def _config_do_arquivo():
    if not os.path.exists(ARQUIVO_DVRS):
        raise FileNotFoundError(f"Arquivo de configuração não encontrado: {ARQUIVO_DVRS}")
    with open(ARQUIVO_DVRS, "r", encoding="utf-8") as f:
        dados = json.load(f)
    if dados.get("senhas_cifradas"):     # saida_bot.json 1.7: senhas Fernet no disco
        from app.crypto import decifrar_payload_json   # chave: FLASK_SECRET_KEY do .env
        dados = decifrar_payload_json(dados)
    return dados


def carregar_config():
    """Devolve SEMPRE um dict novo (json.loads), como antes com o arquivo:
    quem chama pode alterar sem afetar o cache."""
    with _cfg_painel_lock:
        etag, corpo = _cfg_painel["etag"], _cfg_painel["corpo"]
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    if etag and corpo:
        headers["If-None-Match"] = etag
    try:
        r = requests.get(PANEL_BOT_CONFIG_URL, headers=headers, timeout=10)
        if r.status_code == 304 and corpo:
            return json.loads(corpo)
        if r.status_code == 200:
            dados = r.json()
            if isinstance(dados, dict) and "dvrs" in dados:
                with _cfg_painel_lock:
                    _cfg_painel["etag"]  = (r.headers.get("ETag") or "").strip('"') or None
                    _cfg_painel["corpo"] = r.text
                return dados
        logging.getLogger(__name__).warning(
            "Config: painel respondeu HTTP %s em /api/bot/config", r.status_code)
    except Exception as e:
        logging.getLogger(__name__).warning("Config: painel indisponivel (%s)", e)
    if corpo:                                   # ultima copia boa do painel
        return json.loads(corpo)
    logging.getLogger(__name__).warning("Config: usando %s (contingencia)", ARQUIVO_DVRS)
    return _config_do_arquivo()


def parse_hora_hhmm(valor: str, padrao: str) -> time:
    txt = str(valor or padrao).strip()
    try:
        partes = txt.split(":")
        return time(hour=int(partes[0]), minute=int(partes[1]))
    except Exception:
        partes = padrao.split(":")
        return time(hour=int(partes[0]), minute=int(partes[1]))


def carregar_access_control(config: dict):
    import hermes_config as _hc
    padrao = _hc.acesso_bot_padrao()
    ac = config.get("access_control", {}) or {}
    timezone_str = str(ac.get("timezone", "")).strip() or padrao["access_timezone"]
    weekdays_only = bool(ac.get("weekdays_only", padrao["access_weekdays_only"] == "1"))

    admin_user_ids = set()
    for x in ac.get("admin_user_ids", []):
        try:
            admin_user_ids.add(int(x))
        except Exception:
            pass

    allowed_user_ids = set()
    for x in ac.get("allowed_user_ids", []):
        try:
            allowed_user_ids.add(int(x))
        except Exception:
            pass

    operador_user_ids = set()
    for x in ac.get("operador_user_ids", []):
        try:
            operador_user_ids.add(int(x))
        except Exception:
            pass

    topologia_user_ids = set(admin_user_ids)      # admin sempre; demais pelo painel
    for x in ac.get("topologia_user_ids", []):
        try:
            topologia_user_ids.add(int(x))
        except Exception:
            pass

    start_time = parse_hora_hhmm(ac.get("start_time"), padrao["access_start_time"])
    end_time = parse_hora_hhmm(ac.get("end_time"), padrao["access_end_time"])

    return {
        "timezone":          timezone_str,
        "weekdays_only":     weekdays_only,
        "start_time":        start_time,
        "end_time":          end_time,
        "admin_user_ids":    admin_user_ids,
        "operador_user_ids": operador_user_ids,
        "allowed_user_ids":  allowed_user_ids,
        "topologia_user_ids": topologia_user_ids,
    }
