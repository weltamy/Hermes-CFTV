# -*- coding: utf-8 -*-
"""
relatorios/comum.py -- blueprint "relatorios" e helpers (pandas, conexao, _rota_segura).
Cada pagina mora no seu modulo (disponibilidade, equipamentos, cameras,
busca, exportacao); routes.py so os importa para registrar as rotas.
"""
import io
import logging
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, send_file, abort
from flask_login import login_required, current_user

bp = Blueprint("relatorios", __name__, url_prefix="/relatorios")
from ..database import get_db
from ..utils import texto_limpo, to_int
from ..extensions import csrf

logger = logging.getLogger("hermes")

# Status "fora do ar" = o mesmo conjunto do monitor, inclusive os combinados
# (ERRO DE HD+OFFLINE / +DESCONFIGURADO), que antes caiam no card "erros".
from ..monitor import STATUS_OFFLINE  # noqa: E402
SQL_STATUS_OFFLINE = "(" + ",".join(f"'{s}'" for s in sorted(STATUS_OFFLINE)) + ")"


# ---------------------------------------------------------------------------
# Helpers pandas
# ---------------------------------------------------------------------------

_PD_CACHE = {"mod": None, "checked": False}

def _pd():
    """
    Importa pandas com cache. Captura QUALQUER excecao -- em Windows com
    Python 3.13, pandas com binario numpy incompativel lanca ValueError
    em vez de ImportError. Sem pandas, as rotas usam fallback SQL puro.
    """
    if _PD_CACHE["checked"]:
        return _PD_CACHE["mod"]
    _PD_CACHE["checked"] = True
    try:
        import pandas as pd
        _PD_CACHE["mod"] = pd
    except Exception as e:
        logger.warning("relatorios: pandas indisponivel (%s: %s) -- usando fallback SQL",
                       type(e).__name__, e)
        _PD_CACHE["mod"] = None
    return _PD_CACHE["mod"]


def _df_from_sql(query, conn, params=()):
    pd = _pd()
    if pd is None:
        return None
    try:
        return pd.read_sql_query(query, conn, params=list(params))
    except Exception as e:
        logger.warning("relatorios: read_sql erro: %s", e)
        return None


def _conn():
    """Retorna conexao sqlite3 direta (pandas precisa de conexao, nao flask-g)."""
    import sqlite3
    from ..database import DB_PATH, conectar
    con = conectar(timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _safe_pct(num, den, casas=1):
    if not den:
        return 0.0
    return round(num / den * 100, casas)


def _sanitize_rows(rows):
    """Converte float('nan') e None para string vazia em lista de dicts do pandas."""
    import math
    def _clean(v):
        if v is None:
            return ""
        if isinstance(v, float) and math.isnan(v):
            return ""
        return v
    return [{k: _clean(v) for k, v in row.items()} for row in rows]




def _esc_html(t):
    from markupsafe import escape
    return str(escape(t))


def _rota_segura(f):
    """Captura excecoes da rota, loga traceback no logger hermes e
    devolve pagina de erro legivel em vez de 500 silencioso."""
    import functools
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        try:
            return f(*args, **kwargs)
        except Exception as e:
            import traceback as _tb
            logger.error("relatorios.%s: %s\n%s", f.__name__, e, _tb.format_exc())
            return (
                "<div style='font-family:monospace;padding:30px;'>"
                "<h2>Erro ao gerar relatorio</h2>"
                f"<p><b>{type(e).__name__}</b>: {_esc_html(str(e))}</p>"
                "<p>Detalhes registrados em logs/painel.log</p>"
                "<p><a href='javascript:history.back()'>Voltar</a></p>"
                "</div>"
            ), 500
    return wrapper
