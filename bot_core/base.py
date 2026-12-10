# -*- coding: utf-8 -*-
"""bot_core/base.py -- cabecalho: imports, .env, trava de instancia unica (porta 47891), log, constantes
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
import sys
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    BotCommand,
    MenuButtonCommands,
)
from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
from PIL import Image, ImageDraw
from io import BytesIO
try:
    from zoneinfo import ZoneInfo
    def _get_tz(name: str):
        try:
            return ZoneInfo(name)
        except Exception:
            raise
except ImportError:
    ZoneInfo = None  # type: ignore

def _get_tz(name: str):
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    try:
        import pytz
        return pytz.timezone(name)
    except Exception:
        return None

from datetime import datetime, time
import hashlib
import subprocess
import math
import re
import os
import json
import socket
import asyncio
import threading
import urllib.parse
import xml.etree.ElementTree as ET
import uuid as _uuid
import logging
import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth
import base64

# ── Instância única — impede duas cópias rodando ao mesmo tempo ───────────────
import hermes_config as _hc
_PORTA_TRAVA = int(_hc.cfg("travas.bot", 47891))


def _garantir_instancia_unica():
    """Cria um socket de lock na porta travas.bot (47891; localhost only).
    Se outra instância já estiver rodando, encerra imediatamente.
    A porta é liberada automaticamente ao encerrar o processo.
    """
    import socket as _socket
    _s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    _s.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 0)
    try:
        _s.bind(("127.0.0.1", _PORTA_TRAVA))
        _s.listen(1)
        return _s  # manter referência viva
    except OSError:
        logging.critical(
            "Outra instância do bot já está rodando (porta %d ocupada). "
            "Encerrando para evitar conflito 409 no Telegram.", _PORTA_TRAVA
        )
        raise SystemExit(1)

_INSTANCE_LOCK = _garantir_instancia_unica()
# ─────────────────────────────────────────────────────────────────────────────

TOKEN = os.getenv("BOT_TOKEN", "").strip()
FFMPEG_BIN = os.getenv("FFMPEG_BIN", "ffmpeg")
ARQUIVO_DVRS = os.getenv("ARQUIVO_DVRS", "saida_bot.json")

# URL do painel: PANEL_BASE_URL (.env) ou bot.painel_url (hermes.toml).
# As variaveis antigas com a URL completa (PANEL_API_URL, ...) ainda valem.
import hermes_config as _hc
PANEL_BASE_URL = (os.getenv("PANEL_BASE_URL") or str(_hc.cfg("bot.painel_url") or "")
                  or "http://127.0.0.1:%d" % int(_hc.cfg("servidor.porta", 5000))).rstrip("/")


def _url_painel(var, caminho):
    return os.getenv(var) or (PANEL_BASE_URL + caminho)


PANEL_API_URL             = _url_painel("PANEL_API_URL", "/api/access-requests")
PANEL_UPDATE_API_URL      = _url_painel("PANEL_UPDATE_API_URL", "/api/update-learning")
PANEL_IMAGE_API_URL       = _url_painel("PANEL_IMAGE_API_URL", "/api/save-captured-image")
PANEL_IMAGE_LIST_API_URL  = _url_painel("PANEL_IMAGE_LIST_API_URL", "/api/images")
PANEL_IMAGE_FILE_API_URL  = _url_painel("PANEL_IMAGE_FILE_API_URL", "/api/images")
PANEL_APPROVE_API_URL     = _url_painel("PANEL_APPROVE_API_URL", "/api/access-requests/approve")
PANEL_REJECT_API_URL      = _url_painel("PANEL_REJECT_API_URL", "/api/access-requests/reject")
# Rota /api/access-requests/<id>/notifs (app/api/routes.py).
PANEL_REQUEST_NOTIFS_URL  = _url_painel("PANEL_REQUEST_NOTIFS_URL", "/api/access-requests")
PANEL_API_TOKEN           = os.getenv("PANEL_API_TOKEN", "").strip()
PANEL_REGISTRO_ACESSO_URL = _url_painel("PANEL_REGISTRO_ACESSO_URL", "/api/registrar-acesso")

# Padrao do mosaico (celula 640x360, q92, 4:4:4) vive em mosaico_comum.py --
# compartilhado com os scripts standalone para os formatos nao divergirem.
# A justificativa da escolha esta documentada la.
from mosaico_comum import (THUMB_W, THUMB_H, MOSAICO_JPEG_Q, MOSAICO_SUBSAMPLING,
                           obter_filtro_video, imagem_erro,
                           obter_grade_mosaico, combinar_mosaico)

MAX_CAPTURAS_PARALELAS = 6
# Limite global de ffmpeg simultaneos (todas as consultas, todos os usuarios).
# Necessario com concurrent_updates: sem ele, N usuarios = N x canais ffmpeg.
_SEM_FFMPEG = threading.BoundedSemaphore(MAX_CAPTURAS_PARALELAS)

# Timeouts de captura (segundos)
# FFMPEG_TO_KNOWN   : DVR com tipo e senha já aprendidos (hit rápido esperado)
# FFMPEG_TO_DEFAULT : Captura padrão / descoberta
# FFMPEG_TO_NOTURNA : Playback RTSP (pode demorar mais que live)
# GLOBAL_TO_PER_CH  : Multiplicador por canal para timeout global da sessão
FFMPEG_TO_KNOWN   = 8
FFMPEG_TO_DEFAULT = 12
FFMPEG_TO_NOTURNA = 25
GLOBAL_TO_PER_CH  = 15   # segundos por canal; clamped em [60, 120] para live/hist

ESTADO_PEDIR_NOME = "pedir_nome"
ESTADO_PEDIR_SETOR = "pedir_setor"

MODO_CONSULTA_LIVE = "live"
MODO_CONSULTA_HISTORY = "history"
MODO_CONSULTA_NIGHT = "night"
MODO_CONSULTA_ADD_HISTORY = "add_history"
MODO_CONSULTA_ADD_NIGHT = "add_night"

# Chaves para prévia pendente de confirmação (add_history / add_night)
PREVIEW_KEY_HISTORY = "preview_pendente_historico"
PREVIEW_KEY_NOTURNA = "preview_pendente_noturna"

# ── Logging: console + arquivo (compatível com visualizador do painel) ────────
def _configurar_logging_bot():
    _BOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raiz da cftv_app (bot_core/ fica um nivel abaixo)
    _LOG_DIR = os.path.join(_BOT_DIR, "logs")
    os.makedirs(_LOG_DIR, exist_ok=True)
    _LOG_PATH = os.path.join(_LOG_DIR, "bot.log")
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Na tela so em terminal: como servico o NSSM copiava tudo para bot_stderr.log
    # (duplicata do bot.log). O stderr fica so com erro fora do logger.
    if not root.handlers and sys.stderr is not None and sys.stderr.isatty():
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    # FileHandler: rotaciona a cada 5 MB, mantém 3 arquivos
    try:
        from logging.handlers import RotatingFileHandler
        fh = RotatingFileHandler(_LOG_PATH, maxBytes=5*1024*1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception as _e:
        logging.warning("Nao foi possivel criar FileHandler para bot.log: %s", _e)

_configurar_logging_bot()
# httpx (usado pelo python-telegram-bot) loga cada request em INFO com a URL
# completa — que CONTEM O TOKEN DO BOT (/bot<token>/getUpdates). So avisos.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
