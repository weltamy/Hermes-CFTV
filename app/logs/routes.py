# -*- coding: utf-8 -*-
"""
app/logs/routes.py

Visualizador de logs do painel, do Hermes-Worker e do bot.
Acesso restrito a administradores (nivel >= 2).
"""
import os
import re
import logging
from collections import deque
from flask import Blueprint, render_template, request, jsonify, flash, redirect, url_for, abort
from flask_login import login_required, current_user

bp = Blueprint("logs", __name__)
from ..utils import LOG_DIR, LOG_PATH, BASE_DIR, to_int
from ..extensions import csrf

logger = logging.getLogger("hermes")

# Caminho do log do bot — mesmo diretório de logs do painel.
# Fallback: tenta também o diretório pai de BASE_DIR (caso bot.py esteja
# em cftv_app/ e o painel em cftv_app/app/).
def _resolver_bot_log() -> str:
    candidatos = [
        os.path.join(LOG_DIR, "bot.log"),                          # cftv_app/logs/bot.log
        os.path.join(BASE_DIR, "..", "logs", "bot.log"),           # um nível acima
        os.path.join(BASE_DIR, "logs", "bot.log"),                 # dentro de app/
    ]
    for c in candidatos:
        norm = os.path.normpath(c)
        if os.path.exists(norm):
            return norm
    # retorna o caminho esperado mesmo que ainda não exista
    return os.path.normpath(candidatos[0])

BOT_LOG_PATH = _resolver_bot_log()
WORKER_LOG_PATH = os.path.join(LOG_DIR, "worker.log")   # servico Hermes-Worker (worker.py)

# Abas da pagina: id -> (nome, caminho). Origem desconhecida cai no painel.
_ORIGENS = (("painel", "Painel", LOG_PATH),
            ("worker", "Worker", WORKER_LOG_PATH),
            ("bot",    "Bot",    BOT_LOG_PATH))


def _caminho_origem(origem: str) -> str:
    for oid, _nome, caminho in _ORIGENS:
        if oid == origem:
            return caminho
    return LOG_PATH

# Padrões que indicam travamento / erro grave
_PADROES_CRITICOS = re.compile(
    r"(Traceback|Exception|Error|CRITICAL|thread.*dead|watchdog|"
    r"thread_alive.*false|falhou|FALHOU|timeout|Timeout|nao.*respondeu)",
    re.IGNORECASE,
)

# Níveis com prioridade
_NIVEL_ORDEM = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2, "INFO": 3, "DEBUG": 4}

_LOG_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d+)?)"
    r"\s*\|\s*(?P<level>DEBUG|INFO|WARNING|ERROR|CRITICAL)"
    r"\s*\|\s*(?P<msg>.*)$"
)


def _ler_ultimas_linhas(caminho: str, n: int = 500) -> list[dict]:
    """Lê as últimas ``n`` linhas do arquivo, agrupa Tracebacks em um bloco."""
    if not caminho or not os.path.exists(caminho):
        return []
    try:
        with open(caminho, "r", encoding="utf-8", errors="replace") as f:
            raw = list(deque(f, maxlen=n))
    except OSError as e:
        logger.warning("Erro ao ler log %s: %s", caminho, e)
        return []

    entradas = []
    buf_tb = []   # buffer de linhas de Traceback
    nivel_tb = "ERROR"
    ts_tb = ""

    def _flush_tb():
        if buf_tb:
            entradas.append({
                "ts": ts_tb, "level": nivel_tb,
                "msg": "\n".join(buf_tb),
                "critico": True,
            })
            buf_tb.clear()

    for linha in raw:
        linha = linha.rstrip("\n")
        m = _LOG_LINE_RE.match(linha)
        if m:
            _flush_tb()
            level = m.group("level")
            msg   = m.group("msg")
            critico = bool(_PADROES_CRITICOS.search(msg)) or level in ("ERROR", "CRITICAL")
            entradas.append({
                "ts":      m.group("ts"),
                "level":   level,
                "msg":     msg,
                "critico": critico,
            })
        else:
            # Linha de Traceback ou continuação — agrega
            if entradas and not buf_tb:
                ultimo = entradas.pop()
                ts_tb    = ultimo["ts"]
                nivel_tb = ultimo["level"]
                buf_tb.append(ultimo["msg"])
            buf_tb.append(linha)

    _flush_tb()
    return entradas


def _filtrar(entradas: list[dict], nivel: str, busca: str) -> list[dict]:
    ordem_max = _NIVEL_ORDEM.get(nivel, 4)
    busca_low = busca.lower() if busca else ""
    resultado = []
    for e in entradas:
        if _NIVEL_ORDEM.get(e["level"], 4) > ordem_max:
            continue
        if busca_low and busca_low not in e["msg"].lower():
            continue
        resultado.append(e)
    return resultado


@bp.route("/logs")
@login_required
def visualizar_logs():
    if not current_user.is_admin:
        flash("Acesso restrito a administradores.", "danger")
        return redirect(url_for("monitoramento.dashboard"))

    origem  = request.args.get("origem", "painel")   # painel | bot
    nivel   = request.args.get("nivel",  "WARNING")
    busca   = request.args.get("q",      "").strip()
    linhas  = min(max(to_int(request.args.get("linhas"), 500), 50), 5000)

    if origem not in {o[0] for o in _ORIGENS}:
        origem = "painel"
    caminho = _caminho_origem(origem)
    todas   = _ler_ultimas_linhas(caminho, linhas)
    entries = _filtrar(todas, nivel, busca)

    origens = [
        {"id": oid, "nome": nome, "arquivo": os.path.relpath(cam, BASE_DIR),
         "existe": os.path.exists(cam), "tamanho": _tamanho_fmt(cam)}
        for oid, nome, cam in _ORIGENS
    ]
    atual = next(o for o in origens if o["id"] == origem)

    return render_template(
        "logs.html",
        entries=entries,
        origem=origem, nivel=nivel, busca=busca, linhas=linhas,
        origens=origens,
        origem_existe=atual["existe"], origem_arquivo=atual["arquivo"],
        total_filtrado=len(entries), total_bruto=len(todas),
    )


@bp.route("/logs/api")
@login_required
@csrf.exempt
def logs_api():
    """Endpoint JSON para auto-refresh via fetch."""
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "forbidden"}), 403

    origem = request.args.get("origem", "painel")
    nivel  = request.args.get("nivel",  "WARNING")
    busca  = request.args.get("q",      "").strip()
    linhas = min(max(to_int(request.args.get("linhas"), 500), 50), 5000)

    caminho = _caminho_origem(origem)
    todas   = _ler_ultimas_linhas(caminho, linhas)
    entries = _filtrar(todas, nivel, busca)

    return jsonify({
        "ok": True,
        "entries": entries,
        "total_filtrado": len(entries),
        "total_bruto": len(todas),
    })


def _tamanho_fmt(path: str) -> str:
    try:
        sz = os.path.getsize(path)
        if sz < 1024:
            return f"{sz} B"
        if sz < 1024 ** 2:
            return f"{sz/1024:.1f} KB"
        return f"{sz/1024**2:.1f} MB"
    except OSError:
        return "—"


# ---------------------------------------------------------------------------
# Consumo do sistema (CPU/memoria dos servicos do Hermes e do croqui)
# Coleta: Hermes-Worker (app/consumo.py) -> instance/consumo.db. So admin.
# ---------------------------------------------------------------------------
@bp.route("/logs/consumo")
@login_required
def consumo():
    if not current_user.is_admin:
        flash("Acesso restrito a administradores.", "danger")
        return redirect(url_for("monitoramento.dashboard"))
    import hermes_config as _hc
    if not _hc.ativo("modulos.consumo"):
        abort(404)
    from .. import consumo as C
    host = request.host.split(":")[0]
    porta_croqui = int(_hc.cfg("croqui_externo.porta", 5100))
    links_log = {
        "Hermes-Painel": url_for("logs.visualizar_logs", origem="painel", nivel="WARNING"),
        "Hermes-Worker": url_for("logs.visualizar_logs", origem="worker", nivel="WARNING"),
        "Hermes-Bot":    url_for("logs.visualizar_logs", origem="bot", nivel="WARNING"),
        "Croqui-Painel": f"http://{host}:{porta_croqui}/logs?fonte=painel",
        "Croqui-Bot":    f"http://{host}:{porta_croqui}/logs?fonte=servico",
    }
    return render_template("consumo.html", servicos=list(C.SERVICOS), links_log=links_log,
                           periodos=list(C.PERIODOS), limites=C.LIMITES, intervalo=C.INTERVALO_S,
                           retencao=C.RETENCAO_DIAS)


def _dados_armazenamento():
    """None = falhou: o bloco avisa, sem derrubar o resto da pagina."""
    from .. import armazenamento
    try:
        return armazenamento.dados()
    except Exception as e:
        logger.warning("Armazenamento: falha ao ler dados (%s: %s)", type(e).__name__, e)
        return None


@bp.route("/logs/consumo/dados")
@login_required
def consumo_dados():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "forbidden"}), 403
    from .. import consumo as C
    periodo = request.args.get("periodo", "1h")
    if periodo not in C.PERIODOS:
        periodo = "1h"
    try:
        return jsonify({**C.dados(periodo), "armazenamento": _dados_armazenamento()})
    except Exception as e:
        logger.warning("Consumo: falha ao ler dados (%s: %s)", type(e).__name__, e)
        return jsonify({"ok": False, "error": "falha ao ler o historico"}), 500
