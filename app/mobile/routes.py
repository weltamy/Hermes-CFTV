# -*- coding: utf-8 -*-
"""
app/mobile/routes.py

Versao smartphone do painel (/m). Telas proprias em templates/mobile/,
foco em SUPORTE: fila de alertas, diagnostico de conexao, ao vivo e acoes.
A versao PC (base.html / dashboard.html) nao e alterada.

- Celular que abre "/" ou "/dashboard" vai para /m automaticamente.
- /m/desktop grava o cookie hermes_desktop=1 -> para de redirecionar.
- Abrir /m de novo apaga o cookie (volta a redirecionar).
- Acoes (verificar, ajustar hora, reiniciar, stream) usam as rotas /api e
  /stream que ja existem; aqui so ha leitura enxuta e o diagnostico de rede.
"""
import re
import socket
import platform
import subprocess
import logging
from concurrent.futures import ThreadPoolExecutor

from flask import (Blueprint, render_template, request, redirect, url_for,
                   jsonify, make_response)
from flask_login import login_required, current_user

from ..extensions import csrf, limiter
from ..database import get_db
from ..utils import obter_config

logger = logging.getLogger("hermes")

bp = Blueprint("mobile", __name__, url_prefix="/m")

_UA_CELULAR = re.compile(r"Mobi|iPhone|iPod", re.I)   # tablet fica na versao PC
_COOKIE_PC  = "hermes_desktop"
_MARCAS     = {"hikvision": "HIKVISION", "jfl": "JFL",
               "intelbras": "INTELBRAS", "inpex": "INPEX"}


def _eh_celular():
    return bool(_UA_CELULAR.search(request.headers.get("User-Agent", "")))


@bp.before_app_request
def _redirecionar_celular():
    if (request.method == "GET"
            and request.path in ("/", "/dashboard")
            and request.cookies.get(_COOKIE_PC) != "1"
            and _eh_celular()):
        return redirect(url_for("mobile.painel"))


def _sessao_ok():
    """POST/JSON so com o cabecalho proprio (mesma regra do /api)."""
    return (current_user.is_authenticated
            and request.headers.get("X-Hermes-Sessao") == "1")


# ── Telas ────────────────────────────────────────────────────────────────────

@bp.route("/")
@login_required
def painel():
    resp = make_response(render_template("mobile/painel.html", aba="painel"))
    resp.delete_cookie(_COOKIE_PC)
    return resp


@bp.route("/dvr/<int:dvr_id>")
@login_required
def dvr(dvr_id):
    cfg = obter_config()
    return render_template(
        "mobile/dvr.html", dvr_id=dvr_id,
        stream_habilitado=str(cfg.get("stream_habilitado", "0")) == "1",
        pode_reiniciar=not current_user.is_monitor,   # tambem "Sincronizar hora" (monitor so testa)
        pode_print=bool(getattr(current_user, "is_admin", False)),
    )


@bp.route("/desktop")
@login_required
def desktop():
    resp = redirect(url_for("monitoramento.dashboard"))
    resp.set_cookie(_COOKIE_PC, "1", max_age=60 * 60 * 24 * 180, samesite="Lax")
    return resp


# ── JSON ─────────────────────────────────────────────────────────────────────

_SQL_BASE = """
    SELECT d.id, d.codigo, d.nome_local, d.modelo, d.tipo_stream, d.ip,
           d.rtsp_port, d.zona, d.bairro, d.cliente, d.canais, d.canais_detectados,
           COALESCE(m.status,'')            AS status,
           COALESCE(m.detalhe_hd,'')        AS detalhe_hd,
           COALESCE(m.detalhe_datetime,'')  AS detalhe_dt,
           COALESCE(m.detalhe_grav,'')      AS detalhe_grav,
           COALESCE(m.verificado_em,'')     AS verificado_em,
           COALESCE(m.offline_desde,'')     AS offline_desde,
           COALESCE(m.hd_erro_desde,'')     AS hd_erro_desde,
           COALESCE(ds.cameras_sem_sinal,0) AS cameras_sem_sinal
    FROM dvrs d
    LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
    LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
"""


def _linha(r):
    try:
        canais = int(r["canais_detectados"] or r["canais"] or 1)
    except (TypeError, ValueError):
        canais = 1
    ts = (r["tipo_stream"] or "").lower()
    return {
        "id": r["id"], "codigo": r["codigo"], "nome_local": r["nome_local"] or "",
        "modelo": r["modelo"] or "", "marca": _MARCAS.get(ts, ts.upper()),
        "ip": r["ip"] or "", "rtsp_port": int(r["rtsp_port"] or 554),
        "zona": r["zona"] or "", "bairro": r["bairro"] or "",
        "cliente": r["cliente"] or "", "canais": canais,
        "status": r["status"], "detalhe_hd": r["detalhe_hd"],
        "detalhe_dt": r["detalhe_dt"], "detalhe_grav": r["detalhe_grav"],
        "verificado_em": r["verificado_em"], "offline_desde": r["offline_desde"],
        "hd_erro_desde": r["hd_erro_desde"],
        "cameras_sem_sinal": int(r["cameras_sem_sinal"] or 0),
    }


@bp.route("/api/alertas")
@login_required
def api_alertas():
    """So o que precisa de atencao (~80 de 1.220) + resumo. Busca opcional ?q=."""
    from ..worker_estado import estado as _estado_rotina
    _monitor_status = _estado_rotina("monitor")
    db = get_db()
    q  = (request.args.get("q") or "").strip()[:60]
    if q:
        rows = db.execute(
            _SQL_BASE + " WHERE d.ativo = 1 AND (d.codigo LIKE ? OR d.nome_local LIKE ?"
            " OR d.ip LIKE ?) ORDER BY d.codigo LIMIT 40", [f"%{q}%"] * 3).fetchall()
    else:
        rows = db.execute(
            _SQL_BASE + " WHERE d.ativo = 1 AND m.status IS NOT NULL AND m.status <> ''"
            " AND (m.status <> 'ONLINE' OR COALESCE(ds.cameras_sem_sinal,0) > 0)"
            " ORDER BY d.codigo").fetchall()
    total  = db.execute("SELECT COUNT(*) FROM dvrs WHERE ativo=1").fetchone()[0]
    online = db.execute(
        "SELECT COUNT(*) FROM dvr_monitor m JOIN dvrs d ON d.id=m.dvr_id AND d.ativo=1"
        " WHERE m.status='ONLINE'").fetchone()[0]
    return jsonify({
        "ok": True, "total": total, "online": online, "busca": bool(q),
        "rodada": {"ultima": _monitor_status.get("ultima_rodada"),
                   "proxima": _monitor_status.get("proxima_rodada"),
                   "em_andamento": _monitor_status.get("em_andamento")},
        "devices": [_linha(r) for r in rows],
    })


@bp.route("/api/dvr/<int:dvr_id>")
@login_required
def api_dvr(dvr_id):
    r = get_db().execute(_SQL_BASE + " WHERE d.id = ? AND d.ativo = 1",
                         (dvr_id,)).fetchone()
    if not r:
        return jsonify({"ok": False, "error": "DVR nao encontrado"}), 404
    return jsonify({"ok": True, "dvr": _linha(r)})


# ── Diagnostico de conexao ───────────────────────────────────────────────────

def _ping(ip, timeout_ms=1000):
    if not ip:
        return False, ""
    if platform.system().lower().startswith("win"):
        cmd = ["ping", "-n", "1", "-w", str(timeout_ms), ip]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), ip]
        flags = 0
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                             timeout=timeout_ms / 1000 + 2, creationflags=flags).stdout
    except Exception:
        return False, ""
    m = re.search(r"(?:tempo|time)[=<]\s*([\d.,]+)\s*ms", out, re.I)
    ok = bool(m) or ("TTL=" in out.upper() and "INACESS" not in out.upper()
                     and "UNREACHABLE" not in out.upper())
    return ok, (m.group(1).replace(",", ".") + " ms") if m else ""


def _tcp(ip, porta, timeout=1.5):
    try:
        with socket.create_connection((ip, int(porta)), timeout=timeout):
            return True
    except Exception:
        return False


@bp.route("/api/dvr/<int:dvr_id>/diagnostico", methods=["POST"])
@csrf.exempt
@login_required
@limiter.limit("20 per minute")
def api_diagnostico(dvr_id):
    if not _sessao_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    from ..monitor import MONITOR_PORTA_HTTP
    r = get_db().execute("SELECT ip, rtsp_port FROM dvrs WHERE id=? AND ativo=1",
                         (dvr_id,)).fetchone()
    if not r:
        return jsonify({"ok": False, "error": "DVR nao encontrado"}), 404
    ip   = (r["ip"] or "").strip()
    rtsp = int(r["rtsp_port"] or 554)
    partes = ip.split(".")
    gw = ".".join(partes[:3] + ["1"]) if len(partes) == 4 else ""

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_gw   = ex.submit(_ping, gw)
        f_dvr  = ex.submit(_ping, ip)
        f_http = ex.submit(_tcp, ip, MONITOR_PORTA_HTTP)
        f_rtsp = ex.submit(_tcp, ip, rtsp)
        gw_ok, gw_ms = f_gw.result()
        dv_ok, dv_ms = f_dvr.result()
        http_ok, rtsp_ok = f_http.result(), f_rtsp.result()

    testes = [
        {"nome": "Gateway da unidade (.1)", "alvo": gw, "ok": gw_ok,
         "res": gw_ms or ("responde" if gw_ok else "sem resposta")},
        {"nome": "Ping no DVR", "alvo": ip, "ok": dv_ok,
         "res": dv_ms or ("responde" if dv_ok else "timeout")},
        {"nome": "Porta HTTP", "alvo": f":{MONITOR_PORTA_HTTP}", "ok": http_ok,
         "res": "aberta" if http_ok else "fechada"},
        {"nome": "Porta RTSP", "alvo": f":{rtsp}", "ok": rtsp_ok,
         "res": "aberta" if rtsp_ok else "fechada"},
    ]
    if http_ok and rtsp_ok:
        leitura = "DVR acessível pela rede. Se o painel ainda mostra erro, use Verificar agora."
    elif dv_ok and not http_ok:
        leitura = ("DVR responde ao ping, mas a porta HTTP está fechada: serviço web travado "
                   "ou porta alterada. Tente reiniciar o DVR ou conferir a configuração de rede.")
    elif gw_ok and not dv_ok:
        leitura = ("O gateway da unidade responde, mas o DVR não. Provável DVR desligado/travado "
                   "ou cabo/porta do switch local. Peça para verificar a energia do DVR antes "
                   "de acionar a operadora.")
    elif not gw_ok and not dv_ok:
        leitura = ("Nem o gateway nem o DVR respondem: provável queda do link da unidade "
                   "(rede/energia do local ou operadora).")
    else:
        leitura = "Resultado parcial: repita o teste em alguns segundos."
    try:
        from ..utils import _audit
        _audit("mobile:diagnostico", f"por={current_user.username} dvr_id={dvr_id}")
    except Exception:
        pass
    return jsonify({"ok": True, "testes": testes, "leitura": leitura})
