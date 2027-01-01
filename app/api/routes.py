# -*- coding: utf-8 -*-
import os
import io
import re
import base64
import sqlite3
import logging
import threading
import time
from datetime import datetime, timedelta
from flask import Blueprint, request, jsonify, send_file

bp = Blueprint("api", __name__, url_prefix="/api")
from ..extensions import limiter, csrf
from ..database import get_db, DB_PATH, BASE_DIR, conectar
from ..monitor import (_monitor_status, _monitor_thread, _checar_dvr_completo,
                        _salvar_resultado_monitor, _rodar_monitoramento, _get_dvr_tools,
                        MONITOR_PORTA_HTTP)
from ..diagnostico import status_diagnostico, forcar_rodada
from ..utils import (texto_limpo, to_int, parse_senhas, exportar_json,
                      salvar_imagem_indexada, registrar_log_aprendizado,
                      contar_imagens_ativas_por_codigo_categoria,
                      executar_aprovacao_solicitacao, executar_rejeicao_solicitacao,
                      resolver_caminho_imagem,
                      TIPOS_STREAM_VALIDOS, CATEGORIAS_IMAGEM, ORIGENS_IMAGEM,
                      EXTENSOES_IMAGEM_PERMITIDAS,
                      pasta_da_categoria, MAX_IMAGENS_POR_CODIGO_CATEGORIA)
from ..telegram import notificar_admins_nova_solicitacao
from ..crypto import enc, dec
import threading as _threading
from dvr_core import marcas as _marcas

logger = logging.getLogger("hermes")

_app_start_time = datetime.now()


# ── Autenticacao da API ──────────────────────────────────────────────────────
# Antes: so o PANEL_API_TOKEN, e ele ia embutido no HTML do dashboard e da relacao
# offline — qualquer usuario logado (ate monitor) copiava o token e chamava QUALQUER
# rota /api/*, inclusive as do bot (aprovar acesso ao bot, trocar senha de DVR via
# update-learning, gravar imagem), sem registro de quem fez.
# Agora:
#  - token (X-Panel-Token): so o bot. Comparacao em tempo constante.
#  - sessao do painel: SO as rotas que as telas usam (API_SESSAO), e so com o
#    cabecalho X-Hermes-Sessao — cabecalho proprio obriga preflight CORS, entao
#    outro site nao consegue disparar a chamada com o cookie do usuario (CSRF).
#  - toda chamada POST vai para o audit_log com o usuario (ou "bot").
API_SESSAO = {
    "api.api_dashboard_status", "api.api_dashboard_devices", "api.api_dashboard_check",
    "api.api_dashboard_run_now", "api.api_action_sub_estado", "api.api_dashboard_historico",
    "api.api_action_testar", "api.api_action_ajustar_datahora",
    "api.api_action_reiniciar", "api.api_action_desativar",
    "api.api_relacao_list", "api.api_relacao_add", "api.api_relacao_update",
    "api.api_relacao_fechar", "api.api_relacao_check",
}
# Monitor (nivel 0) so consulta: das acoes, so "checar" (testar / relacao check).
# As que mudam DVR ou a relacao de atendimento sao recusadas para ele (decisao 01/12/2026).
API_NEGADAS_MONITOR = {
    "api.api_action_ajustar_datahora", "api.api_action_reiniciar", "api.api_action_desativar",
    "api.api_relacao_add", "api.api_relacao_update", "api.api_relacao_fechar",
}


def _quem_chamou() -> str:
    """Para registrar quem pediu um comando ao worker (bot via token ou usuario)."""
    try:
        from flask_login import current_user
        if current_user.is_authenticated:
            return current_user.username
    except Exception:
        pass
    return "bot/token"


def _token_ok():
    import hmac
    token = os.getenv("PANEL_API_TOKEN", "")
    auth  = request.headers.get("X-Panel-Token", "")
    if token and auth and hmac.compare_digest(auth.encode(), token.encode()):
        ok, quem = True, "bot"
    else:
        from flask_login import current_user
        ok = (request.endpoint in API_SESSAO
              and request.headers.get("X-Hermes-Sessao") == "1"
              and current_user.is_authenticated
              and not (current_user.is_monitor and request.endpoint in API_NEGADAS_MONITOR))
        quem = current_user.username if ok else ""
    if ok and request.method == "POST":
        try:
            from ..utils import _audit
            args = ",".join(f"{k}={v}" for k, v in (request.view_args or {}).items())
            _audit("api:" + (request.endpoint or "").replace("api.", ""),
                   f"por={quem} {args}".strip())
        except Exception as e:
            # A chamada segue, mas sem registro de quem fez: avisar.
            logger.warning("API: audit_log nao gravado para %s por %s (%s: %s)",
                           request.endpoint, quem, type(e).__name__, e)
    return ok


# ---------------------------------------------------------------------------
# Config do bot (Fase 2.3): substitui a leitura do saida_bot.json pelo bot
# ---------------------------------------------------------------------------
# Mesmo payload do arquivo (utils.montar_payload_json via dvr_repo: cache
# 60 s + invalidado a cada edicao). Contem senhas em claro, por isso:
#   - so token (fora de API_SESSAO: sessao de navegador nao acessa);
#   - so loopback (o bot roda na mesma maquina: 127.0.0.1).
# ETag: o bot manda If-None-Match e recebe 304 quando nada mudou.
_bot_cfg_cache = {"chave": None, "corpo": None, "etag": None}
_bot_cfg_lock  = threading.Lock()


def _negar_se_nao_for_bot():
    """None se a chamada vem do bot (loopback + token); senao a resposta de erro."""
    import ipaddress as _ipa
    try:
        loopback = _ipa.ip_address((request.remote_addr or "").split("%")[0]).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        return jsonify({"ok": False, "error": "somente local"}), 403
    import hmac
    token = os.getenv("PANEL_API_TOKEN", "")
    auth  = request.headers.get("X-Panel-Token", "")
    if not (token and auth and hmac.compare_digest(auth.encode(), token.encode())):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return None


@bp.route("/bot/topologia")
@csrf.exempt
def api_bot_topologia():
    """Croqui + estado ao vivo da Topologia. Quem pode ver e decidido no bot
    (access_control.topologia_user_ids, cadastro em Usuarios do bot)."""
    negado = _negar_se_nao_for_bot()
    if negado:
        return negado
    from ..topologia.routes import dados_para_bot
    dados = dados_para_bot()
    if dados is None:
        return jsonify({"ok": False, "error": "croqui_nao_encontrado"}), 404
    return jsonify({"ok": True, **dados})


@bp.route("/bot/config")
@csrf.exempt
def api_bot_config():
    negado = _negar_se_nao_for_bot()
    if negado:
        return negado
    import hashlib, json as _json
    from .. import dvr_repo
    chave, payload = dvr_repo.fonte_config()
    with _bot_cfg_lock:
        if _bot_cfg_cache["chave"] != chave:
            corpo = _json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            _bot_cfg_cache.update(chave=chave, corpo=corpo,
                                  etag=hashlib.md5(corpo.encode("utf-8")).hexdigest())
        corpo, etag = _bot_cfg_cache["corpo"], _bot_cfg_cache["etag"]
    return _resposta_etag(corpo, etag)


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@bp.route("/health")
@csrf.exempt
def health_check():
    uptime_seg = int((datetime.now() - _app_start_time).total_seconds())
    h, rem     = divmod(uptime_seg, 3600)
    m, s       = divmod(rem, 60)
    from .. import worker_estado as _we
    mon        = _we.estado("monitor")
    thread_ok  = bool(mon.get("thread_alive"))
    diag       = _we.estado("diagnostico")
    resp = {
        "status":       "ok" if thread_ok else "degraded",
        "uptime":       f"{h}h{m:02d}m{s:02d}s",
        "version_json": "1.7",
        "api_version":  "4.3",
        "rotinas":      _we.modo(),            # painel | worker
        "monitor": {
            "thread_alive":   thread_ok,
            "em_andamento":   mon["em_andamento"],
            "ultima_rodada":  mon["ultima_rodada"],
            "proxima_rodada": mon["proxima_rodada"],
            "total_dvrs":     mon["total"],
        },
        "diagnostico": diag,
    }
    if _we.modo() == "worker":
        vivo, idade, hb = _we.worker_vivo()
        resp["worker"] = {"vivo": vivo, "heartbeat_idade_seg": idade, **hb}
        if not vivo:
            resp["status"] = "degraded"
            resp["alerta"] = "Hermes-Worker parado (sem heartbeat)"
    return jsonify(resp)


@bp.route("/teste")
@csrf.exempt
def teste():
    return jsonify({"status": "ok", "message": "painel online"})


# ---------------------------------------------------------------------------
# Dashboard API
# ---------------------------------------------------------------------------

@bp.route("/dashboard/status")
@csrf.exempt
def api_dashboard_status():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db        = get_db()
    # so DVRs ativos: desativados/excluidos deixavam linhas em dvr_monitor
    rows      = db.execute("SELECT m.status, COUNT(*) as n FROM dvr_monitor m "
                           "JOIN dvrs d ON d.id = m.dvr_id AND d.ativo = 1 "
                           "GROUP BY m.status").fetchall()
    contadores = {r["status"]: r["n"] for r in rows}
    total_ativos = db.execute("SELECT COUNT(*) FROM dvrs WHERE ativo=1").fetchone()[0]
    from .. import worker_estado as _we
    mon = _we.estado("monitor")
    return jsonify({
        "ok": True,
        "total_ativos":      total_ativos,
        "total_monitorados": sum(contadores.values()),
        "contadores":        contadores,
        "thread": {
            "em_andamento":  mon["em_andamento"],
            "ultima_rodada": mon["ultima_rodada"],
            "proxima_rodada":mon["proxima_rodada"],
            "progresso":     mon["progresso"],
            "total":         mon["total"],
            "fonte":         mon.get("fonte"),
            "thread_alive":  mon.get("thread_alive"),
        },
    })


# ── Cache + ETag do /dashboard/devices ───────────────────────────────────────
# O dashboard pede os 1.214 DVRs (limit 9999, ~0,8 MB) a cada 15 s por aba, e os
# dados so mudam quando uma rodada grava. Cache curto compartilhado entre abas
# (mesma query string) + ETag: resposta igual -> 304 sem corpo; o navegador
# reaproveita o que ja tem (fetch usa o cache HTTP, sem mudar o JS).
_DEVICES_CACHE_TTL = 5.0
_devices_cache     = {}   # query_string -> (t, corpo, etag)
_devices_lock      = threading.Lock()


def _json_com_etag(payload):
    import hashlib, json as _json
    from flask import Response
    corpo = _json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    etag  = hashlib.md5(corpo.encode("utf-8")).hexdigest()
    qs    = request.query_string.decode("utf-8", "replace")
    with _devices_lock:
        if len(_devices_cache) > 64:
            _devices_cache.clear()
        _devices_cache[qs] = (time.monotonic(), corpo, etag)
    return _resposta_etag(corpo, etag)


def _resposta_etag(corpo, etag):
    from flask import Response
    if request.if_none_match and etag in request.if_none_match:
        resp = Response(status=304)
    else:
        resp = Response(corpo, mimetype="application/json")
    resp.set_etag(etag)
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp


@bp.route("/dashboard/devices")
@csrf.exempt
def api_dashboard_devices():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    qs = request.query_string.decode("utf-8", "replace")
    with _devices_lock:
        hit = _devices_cache.get(qs)
    if hit and time.monotonic() - hit[0] < _DEVICES_CACHE_TTL:
        return _resposta_etag(hit[1], hit[2])
    db      = get_db()
    offset  = to_int(request.args.get("offset"), 0)
    limit   = min(to_int(request.args.get("limit"), 50), 9999)
    zona    = texto_limpo(request.args.get("zona"))
    bairro  = texto_limpo(request.args.get("bairro"))
    cliente = texto_limpo(request.args.get("cliente"))
    status  = texto_limpo(request.args.get("status"))
    busca   = texto_limpo(request.args.get("q"))

    where, params = ["d.ativo = 1"], []
    if zona:
        where.append("d.zona = ?"); params.append(zona)
    if bairro:
        where.append("d.bairro = ?"); params.append(bairro)
    if cliente:
        where.append("d.cliente = ?"); params.append(cliente)
    if busca:
        where.append("(d.codigo LIKE ? OR d.nome_local LIKE ? OR d.ip LIKE ?)")
        params += [f"%{busca}%"] * 3
    if status:
        if status == "__sem_check__":
            where.append("m.status IS NULL")
        elif status == "__cameras__":
            where.append("COALESCE(ds.cameras_sem_sinal, 0) > 0")
        elif status == "__pb__":
            where.append("COALESCE(pb.n, 0) > 0")
        elif status == "__erros__":
            where.append("m.status IN ('ERRO DE HD','ERRO DE DATA/HORA','ERRO DE HD+DATA/HORA')")
        elif status == "__desconf__":
            where.append("m.status IN ('DESCONFIGURADO','ERRO DE HD+DESCONFIGURADO')")
        else:
            where.append("m.status = ?"); params.append(status)

    sql_where = "WHERE " + " AND ".join(where)
    from ..pb_auto import SQL_PB_POR_DVR, canais_pb_txt
    join      = ("LEFT JOIN dvr_monitor m ON m.dvr_id = d.id "
                 "LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id "
                 f"LEFT JOIN {SQL_PB_POR_DVR} pb ON pb.dvr_id = d.id")

    total = db.execute(f"SELECT COUNT(*) FROM dvrs d {join} {sql_where}", params).fetchone()[0]
    rows  = db.execute(
        f"""SELECT d.id, d.codigo, d.nome_local, d.modelo, d.tipo_stream,
                   COALESCE(d.tipo_equipamento, 'dvr') AS tipo_equipamento,
                   d.ip, d.rtsp_port, d.zona, d.bairro, d.cliente,
                   d.canais, d.canais_detectados,
                   d.ultimo_sucesso_em,
                   COALESCE(m.status,'')           AS mon_status,
                   COALESCE(m.detalhe_hd,'')       AS mon_hd,
                   COALESCE(m.detalhe_datetime,'') AS mon_dt,
                   COALESCE(m.verificado_em,'')    AS mon_em,
                   COALESCE(m.offline_desde,'')    AS mon_offline_desde,
                   COALESCE(m.detalhe_grav,'')     AS mon_grav,
                   COALESCE(m.sub_estado,'')       AS mon_sub_estado,
                   COALESCE(m.hd_erro_desde,'')    AS mon_hd_erro_desde,
                   COALESCE(ds.cameras_sem_sinal,0) AS diag_cameras_sem_sinal,
                   COALESCE(pb.n,0)  AS pb_n,
                   COALESCE(pb.nb,0) AS pb_nb,
                   COALESCE(pb.chs,'') AS pb_chs,
                   COALESCE(pb.desde,'') AS pb_desde,
                   CASE WHEN EXISTS(
                       SELECT 1 FROM dvr_camera_hist ch
                       WHERE ch.dvr_id=d.id AND ch.dt_fim IS NULL
                       AND ch.status_atend='programado'
                   ) THEN 1 ELSE 0 END             AS diag_cam_atend
            FROM dvrs d {join}
            {sql_where}
            ORDER BY d.codigo LIMIT ? OFFSET ?""",
        params + [limit, offset],
    ).fetchall()

    devices = [{
        "id": r["id"], "codigo": r["codigo"],
        "nome_local": r["nome_local"] or "",
        "modelo":     r["modelo"] or "N/D",
        "marca":      _marcas.nome(r["tipo_stream"]),
        "ip":         r["ip"], "rtsp_port": r["rtsp_port"],
        "zona":       r["zona"] or "", "bairro": r["bairro"] or "",
        "cliente":    r["cliente"] or "",
        "status":              r["mon_status"],
        "detalhe_hd":         r["mon_hd"],
        "detalhe_dt":         r["mon_dt"],
        "verificado_em":      r["mon_em"],
        "offline_desde":      r["mon_offline_desde"],
        "detalhe_grav":       r["mon_grav"],
        "sub_estado":         r["mon_sub_estado"],
        "hd_erro_desde":      r["mon_hd_erro_desde"],
        "cameras_sem_sinal":  r["diag_cameras_sem_sinal"],
        "cameras_atendimento": bool(r["diag_cam_atend"]),
        # canais preto e branco (camera presa no IR) -- app/pb_auto.py, rodada diaria
        "cameras_pb":          r["pb_n"],
        "cameras_pb_barra":    r["pb_nb"],
        "pb_canais":           canais_pb_txt(r["pb_chs"]) if r["pb_n"] else "",
        # dia (AAAA-MM-DD) do canal P/B mais novo do DVR: ordena os ONLINE no filtro P/B
        "pb_desde":            r["pb_desde"] if r["pb_n"] else "",
        "canais":              r["canais"] or 1,
        "canais_detectados":   r["canais_detectados"] or 0,
        # tipo_equipamento: so a logica de HD usa. Quem decide o PTZ no player
        # e a FAMILIA -- hikvision/jfl falam ISAPI PTZCtrl.
        "tipo_equipamento":    (r["tipo_equipamento"] or "dvr").lower(),
        "tipo_stream":         (r["tipo_stream"] or "").lower(),
    } for r in rows]

    return _json_com_etag({"ok": True, "total": total, "offset": offset, "devices": devices})


@bp.route("/dashboard/check/<int:dvr_id>", methods=["POST"])
@csrf.exempt
@limiter.limit("30 per minute")
def api_dashboard_check(dvr_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db  = get_db()
    row = db.execute(
        "SELECT id, codigo, ip, rtsp_port FROM dvrs WHERE id = ? AND ativo = 1", (dvr_id,)
    ).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "DVR nao encontrado"}), 404
    res = _checar_dvr_completo(row["id"], row["codigo"], row["ip"], int(row["rtsp_port"] or 554),
                               gravacao_ao_vivo=True)   # "Checar" manual: medicao completa
    _salvar_resultado_monitor(res)
    return jsonify({
        "ok": True, "id": dvr_id, "status": res["status"],
        "detalhe_hd": res.get("detalhe_hd", ""),
        "detalhe_datetime": res.get("detalhe_datetime", ""),
        "detalhe_gravacao": res.get("detalhe_grav", ""),
        "verificado_em": res["verificado_em"],
        "offline_desde": res.get("offline_desde", ""),
        "hd_erro_desde": res.get("hd_erro_desde", ""),
    })


@bp.route("/dashboard/diagnostico-tools")
@csrf.exempt
def api_diagnostico_tools():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    candidatos = [
        os.path.join(BASE_DIR, "dvr_tools.py"),
        os.path.join(os.getcwd(), "dvr_tools.py"),
    ]
    existem = {c: os.path.exists(c) for c in candidatos}
    mod     = _get_dvr_tools()
    return jsonify({
        "ok": mod is not None, "base_dir": BASE_DIR, "cwd": os.getcwd(),
        "candidatos": existem, "modulo_carregado": mod is not None,
        "tem_monitorar": hasattr(mod, "monitorar") if mod else False,
    })


@bp.route("/dashboard/run-now", methods=["POST"])
@csrf.exempt
@limiter.limit("3 per minute")
def api_dashboard_run_now():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    from .. import worker_estado as _we
    if _we.estado("monitor")["em_andamento"]:
        return jsonify({"ok": False, "error": "rodada ja em andamento"})
    if _we.modo() == "worker":
        if not _we.worker_vivo()[0]:
            return jsonify({"ok": False, "error": "Hermes-Worker parado: rodada nao iniciada"})
        _we.enfileirar("monitor_rodar", _quem_chamou())
        return jsonify({"ok": True, "message": "rodada solicitada ao Hermes-Worker (inicia em ate 5 s)"})
    threading.Thread(target=_rodar_monitoramento, daemon=True).start()
    return jsonify({"ok": True, "message": "rodada iniciada"})



@bp.route("/dashboard/action/<int:dvr_id>/sub_estado", methods=["POST"])
@csrf.exempt
@limiter.limit("30 per minute")
def api_action_sub_estado(dvr_id):
    """
    Define o sub_estado de um DVR OFFLINE via menu 3 pontos.
    Valores validos: SEM_REDE | SEM_ENERGIA | TROCA_INFOVIA | EM_REFORMA | (vazio = limpar)
    O sub_estado e limpo automaticamente quando o DVR volta ONLINE (feito no monitor.py).
    """
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    VALORES_VALIDOS = {"SEM_REDE", "SEM_ENERGIA", "TROCA_INFOVIA", "EM_REFORMA", ""}
    data       = request.get_json(silent=True) or {}
    sub_estado = texto_limpo(data.get("sub_estado", "")).upper()

    if sub_estado not in VALORES_VALIDOS:
        return jsonify({"ok": False,
                        "error": f"sub_estado invalido: {sub_estado}"}), 400

    db  = get_db()
    row = db.execute(
        "SELECT id, codigo FROM dvrs WHERE id = ? AND ativo = 1", (dvr_id,)
    ).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "DVR nao encontrado"}), 404

    mon = db.execute(
        "SELECT status FROM dvr_monitor WHERE dvr_id = ?", (dvr_id,)
    ).fetchone()
    if not mon:
        return jsonify({"ok": False, "error": "DVR sem registro de monitoramento"}), 404

    db.execute(
        "UPDATE dvr_monitor SET sub_estado = ? WHERE dvr_id = ?",
        (sub_estado, dvr_id)
    )
    db.commit()
    return jsonify({
        "ok":        True,
        "dvr_id":    dvr_id,
        "codigo":    row["codigo"],
        "sub_estado": sub_estado,
    })


@bp.route("/dashboard/action/<int:dvr_id>/historico")
@csrf.exempt
def api_dashboard_historico(dvr_id):
    """
    Retorna snapshots de status das ultimas 24h para o grafico de area
    de um DVR especifico (usado no modal de detalhe do card).
    """
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    db    = get_db()
    desde = (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    rows  = db.execute(
        """SELECT snapshot_em, online, offline, ping_alto, erro_hd, desconfigurado, outros
           FROM dvr_monitor_hist
           WHERE snapshot_em >= ?
           ORDER BY snapshot_em ASC""",
        (desde,)
    ).fetchall()
    snapshots = [dict(r) for r in rows]
    return jsonify({"ok": True, "dvr_id": dvr_id, "snapshots": snapshots})


@bp.route("/diagnostico/forcar", methods=["POST"])
@csrf.exempt
@limiter.limit("2 per minute")
def api_diagnostico_forcar():
    """
    Dispara uma rodada imediata do dvr-diagnostico sem aguardar o ciclo de 2h.
    Requer nivel admin (nivel >= 2).
    """
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    from .. import worker_estado as _we
    if _we.estado("diagnostico").get("em_andamento"):
        return jsonify({"ok": False, "error": "diagnostico ja em andamento"})
    if _we.modo() == "worker":
        if not _we.worker_vivo()[0]:
            return jsonify({"ok": False, "error": "Hermes-Worker parado: diagnostico nao iniciado"})
        _we.enfileirar("diagnostico_forcar", _quem_chamou())
        return jsonify({"ok": True, "message": "diagnostico solicitado ao Hermes-Worker (inicia em ate 5 s)"})
    forcar_rodada()
    return jsonify({"ok": True, "message": "rodada de diagnostico iniciada"})


def _executar_dvr_tools(dvr_id: int, acao: str) -> dict:
    db  = conectar(timeout=10)
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT id, codigo FROM dvrs WHERE id = ? AND ativo = 1", (dvr_id,)).fetchone()
    db.close()
    if not row:
        return {"ok": False, "error": "DVR nao encontrado"}
    mod = _get_dvr_tools()
    if not mod:
        return {"ok": False, "error": "dvr_tools.py nao encontrado"}
    buf = io.StringIO()
    try:
        mod._set_thread_stdout(buf)
        if acao == "testar":
            mod.testar(row["codigo"], porta_http=MONITOR_PORTA_HTTP)
        elif acao == "ajustar_datahora":
            mod.ajustar_datahora(row["codigo"], porta_http=MONITOR_PORTA_HTTP)
        elif acao == "reiniciar":
            mod.reiniciar(row["codigo"], porta_http=MONITOR_PORTA_HTTP)
        else:
            mod._set_thread_stdout(None)
            return {"ok": False, "error": f"acao desconhecida: {acao}"}
        return {"ok": True, "codigo": row["codigo"], "output": buf.getvalue()}
    except Exception as e:
        return {"ok": False, "error": str(e), "output": buf.getvalue()}
    finally:
        mod._set_thread_stdout(None)


@bp.route("/dashboard/action/<int:dvr_id>/testar", methods=["POST"])
@csrf.exempt
@limiter.limit("20 per minute")
def api_action_testar(dvr_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return jsonify(_executar_dvr_tools(dvr_id, "testar"))


@bp.route("/dashboard/action/<int:dvr_id>/ajustar_datahora", methods=["POST"])
@csrf.exempt
@limiter.limit("20 per minute")
def api_action_ajustar_datahora(dvr_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return jsonify(_executar_dvr_tools(dvr_id, "ajustar_datahora"))


@bp.route("/dashboard/action/<int:dvr_id>/reiniciar", methods=["POST"])
@csrf.exempt
@limiter.limit("5 per minute")
def api_action_reiniciar(dvr_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return jsonify(_executar_dvr_tools(dvr_id, "reiniciar"))


@bp.route("/dashboard/action/<int:dvr_id>/desativar", methods=["POST"])
@csrf.exempt
def api_action_desativar(dvr_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db  = get_db()
    row = db.execute("SELECT id, codigo FROM dvrs WHERE id = ?", (dvr_id,)).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "DVR nao encontrado"}), 404
    db.execute("UPDATE dvrs SET ativo = 0 WHERE id = ?", (dvr_id,))
    db.commit()
    exportar_json()
    return jsonify({"ok": True, "codigo": row["codigo"]})


# ---------------------------------------------------------------------------
# Relacao offline API
# ---------------------------------------------------------------------------

@bp.route("/relacao-offline/list")
@csrf.exempt
def api_relacao_list():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db   = get_db()
    aba  = request.args.get("aba", "geral")
    agora = datetime.now()
    rows  = db.execute(
        """SELECT r.id, r.dvr_id, r.codigo, r.nome_local, r.bairro, r.zona,
                  r.ip, r.observacao, r.offline_desde, r.fechado, r.fechado_em,
                  COALESCE(m.status,'') AS mon_status
           FROM dvr_offline_relacao r
           JOIN dvrs d ON d.id = r.dvr_id AND d.ativo = 1
           LEFT JOIN dvr_monitor m ON m.dvr_id = r.dvr_id
           WHERE r.fechado != 1
           ORDER BY r.offline_desde ASC NULLS LAST"""
    ).fetchall()
    registros = []
    for r in rows:
        od    = r["offline_desde"] or ""
        horas = 0
        if od:
            try:
                horas = (agora - datetime.strptime(od, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
            except Exception:
                pass
        cinco_dias = horas >= (5 * 24)
        if aba == "cinco_dias" and not cinco_dias:
            continue
        registros.append({
            "id": r["id"], "dvr_id": r["dvr_id"], "codigo": r["codigo"],
            "nome_local": r["nome_local"] or "", "bairro": r["bairro"] or "",
            "zona": r["zona"] or "", "ip": r["ip"] or "",
            "observacao": r["observacao"] or "", "offline_desde": od,
            "fechado": r["fechado"], "mon_status": r["mon_status"],
            "cinco_dias": cinco_dias,
        })
    return jsonify({"ok": True, "registros": registros, "total": len(registros)})


@bp.route("/relacao-offline/add", methods=["POST"])
@csrf.exempt
def api_relacao_add():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data   = request.json or {}
    codigo = texto_limpo(data.get("codigo"))
    aba    = data.get("aba", "geral")
    if not codigo:
        return jsonify({"ok": False, "error": "codigo obrigatorio"}), 400
    db  = get_db()
    dvr = db.execute("SELECT id, nome_local, bairro, zona, ip FROM dvrs WHERE codigo = ?",
                     (codigo,)).fetchone()
    if not dvr:
        return jsonify({"ok": False, "error": f"Codigo '{codigo}' nao encontrado"}), 404
    agora = datetime.now()
    fmt   = "%Y-%m-%d %H:%M:%S"
    offline_desde = (agora - timedelta(days=5, hours=1)).strftime(fmt) \
                    if aba == "cinco_dias" else agora.strftime(fmt)
    try:
        db.execute(
            """INSERT INTO dvr_offline_relacao
                   (dvr_id, codigo, nome_local, bairro, zona, ip, observacao, offline_desde, fechado)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
               ON CONFLICT(dvr_id) DO UPDATE SET fechado=0,
                   offline_desde = CASE
                       WHEN excluded.offline_desde < offline_desde OR offline_desde=''
                       THEN excluded.offline_desde ELSE offline_desde END""",
            (dvr["id"], codigo, dvr["nome_local"] or "", dvr["bairro"] or "",
             dvr["zona"] or "", dvr["ip"] or "", data.get("observacao", ""), offline_desde),
        )
        db.commit()
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify({"ok": True})


@bp.route("/relacao-offline/update/<int:reg_id>", methods=["POST"])
@csrf.exempt
def api_relacao_update(reg_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.json or {}
    db   = get_db()
    reg  = db.execute("SELECT dvr_id FROM dvr_offline_relacao WHERE id = ?", (reg_id,)).fetchone()
    if not reg:
        return jsonify({"ok": False, "error": "registro nao encontrado"}), 404
    dvr_id = reg["dvr_id"]
    if "observacao" in data:
        db.execute("UPDATE dvr_offline_relacao SET observacao = ? WHERE id = ?",
                   (data["observacao"], reg_id))
    if "offline_desde" in data:
        novo = data["offline_desde"]
        db.execute("UPDATE dvr_offline_relacao SET offline_desde = ? WHERE id = ?", (novo, reg_id))
        if dvr_id:
            db.execute("UPDATE dvr_monitor SET offline_desde = ? WHERE dvr_id = ?", (novo, dvr_id))
    db.commit()
    return jsonify({"ok": True, "dvr_id": dvr_id})


@bp.route("/relacao-offline/fechar/<int:reg_id>", methods=["POST"])
@csrf.exempt
def api_relacao_fechar(reg_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db = get_db()
    db.execute("UPDATE dvr_offline_relacao SET fechado = 1, fechado_em = ? WHERE id = ?",
               (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), reg_id))
    db.commit()
    return jsonify({"ok": True})


@bp.route("/relacao-offline/check/<int:reg_id>", methods=["POST"])
@csrf.exempt
def api_relacao_check(reg_id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db  = get_db()
    row = db.execute("SELECT dvr_id, codigo FROM dvr_offline_relacao WHERE id = ?", (reg_id,)).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "registro nao encontrado"}), 404
    dvr = db.execute("SELECT ip, rtsp_port FROM dvrs WHERE id = ? AND ativo = 1",
                     (row["dvr_id"],)).fetchone()
    if not dvr:
        return jsonify({"ok": False, "error": "DVR nao encontrado"}), 404
    res = _checar_dvr_completo(row["dvr_id"], row["codigo"], dvr["ip"], int(dvr["rtsp_port"] or 554),
                               gravacao_ao_vivo=True)
    _salvar_resultado_monitor(res)
    return jsonify({"ok": True, "status": res["status"],
                    "offline_desde": res.get("offline_desde", "")})


# ---------------------------------------------------------------------------
# Bot API
# ---------------------------------------------------------------------------

@bp.route("/registrar-acesso", methods=["POST"])
@csrf.exempt
def api_registrar_acesso():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    tid  = data.get("telegram_user_id")
    if not tid:
        return jsonify({"ok": False, "error": "telegram_user_id obrigatorio"}), 400
    try:
        db    = get_db()
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.execute("UPDATE access_users SET ultimo_acesso = ? WHERE telegram_user_id = ?",
                   (agora, int(tid)))
        db.commit()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/access-requests", methods=["POST"])
@csrf.exempt
def api_access_requests():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data     = request.get_json(silent=True) or {}
    tid_raw  = data.get("telegram_user_id")
    username = texto_limpo(data.get("username"))
    nome     = texto_limpo(data.get("nome"))
    setor    = texto_limpo(data.get("setor"))
    if not tid_raw or not nome or not setor:
        return jsonify({"ok": False, "error": "dados obrigatorios ausentes"}), 400
    try:
        tid = int(tid_raw)
    except Exception:
        return jsonify({"ok": False, "error": "telegram_user_id invalido"}), 400

    db = get_db()
    if db.execute("SELECT id FROM access_users WHERE telegram_user_id = ?", (tid,)).fetchone():
        return jsonify({"ok": True, "status": "already_authorized"})

    pendente = db.execute(
        "SELECT id FROM access_requests WHERE telegram_user_id = ? AND status = 'pendente'"
        " ORDER BY id DESC LIMIT 1", (tid,)
    ).fetchone()

    if pendente:
        db.execute(
            "UPDATE access_requests SET username=?, nome=?, setor=?, atualizado_em=CURRENT_TIMESTAMP"
            " WHERE id=?", (username, nome, setor, pendente["id"])
        )
        db.commit()
        _threading.Thread(
            target=notificar_admins_nova_solicitacao,
            args=(pendente["id"], tid, username, nome, setor),
            daemon=True
        ).start()
        return jsonify({"ok": True, "status": "updated_pending"})

    db.execute(
        "INSERT INTO access_requests (telegram_user_id, username, nome, setor, status)"
        " VALUES (?, ?, ?, ?, 'pendente')", (tid, username, nome, setor)
    )
    db.commit()
    novo_id = db.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    _threading.Thread(
        target=notificar_admins_nova_solicitacao,
        args=(novo_id, tid, username, nome, setor),
        daemon=True
    ).start()
    return jsonify({"ok": True, "status": "created"})


@bp.route("/access-requests/approve", methods=["POST"])
@csrf.exempt
def api_approve_access_request():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data       = request.get_json(silent=True) or {}
    request_id = to_int(data.get("request_id"), 0)
    tipo       = texto_limpo(data.get("tipo"), "comum").lower()
    if request_id <= 0:
        return jsonify({"ok": False, "error": "request_id invalido"}), 400
    db = get_db()
    try:
        item = executar_aprovacao_solicitacao(db, request_id, tipo, "telegram_bot")
        return jsonify({"ok": True, "status": "approved", "request_id": request_id,
                        "telegram_user_id": item["telegram_user_id"]})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@bp.route("/access-requests/reject", methods=["POST"])
@csrf.exempt
def api_reject_access_request():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data       = request.get_json(silent=True) or {}
    request_id = to_int(data.get("request_id"), 0)
    if request_id <= 0:
        return jsonify({"ok": False, "error": "request_id invalido"}), 400
    db = get_db()
    try:
        item = executar_rejeicao_solicitacao(db, request_id, "telegram_bot")
        return jsonify({"ok": True, "status": "rejected", "request_id": request_id,
                        "telegram_user_id": item["telegram_user_id"]})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@bp.route("/update-learning", methods=["POST"])
@csrf.exempt
def api_update_learning():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data             = request.get_json(silent=True) or {}
    codigo           = texto_limpo(data.get("codigo"))
    ip               = texto_limpo(data.get("ip"))
    nova_senha       = texto_limpo(data.get("senha_valida"))
    novo_stream      = texto_limpo(data.get("tipo_stream_validado")).lower()
    modelo_detectado = re.sub(r'\s*/\s*', '/', texto_limpo(data.get("modelo_detectado")))
    canais_detectados = to_int(data.get("canais_detectados"), 0)

    db  = get_db()
    row = db.execute("SELECT * FROM dvrs WHERE ip = ? ORDER BY id LIMIT 1", (ip,)).fetchone() if ip else None
    if not row and codigo:
        row = db.execute("SELECT * FROM dvrs WHERE codigo = ? ORDER BY id LIMIT 1", (codigo,)).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "dvr nao encontrado"}), 404

    atualizacoes = []
    txt = texto_limpo

    if nova_senha and nova_senha != dec(txt(row["ultima_senha_valida"])):
        db.execute(
            "UPDATE dvrs SET ultima_senha_valida=?, senha_principal=?,"
            " ultimo_sucesso_em=datetime('now','localtime'), falhas_auth_consecutivas=0,"
            " status_validacao='validado' WHERE id=?",
            (enc(nova_senha), enc(nova_senha), row["id"]),
        )
        registrar_log_aprendizado(db, row["id"], row["codigo"], "ultima_senha_valida",
                                   dec(txt(row["ultima_senha_valida"])), nova_senha, "bot_auto",
                                   "Senha valida aprendida automaticamente")
        atualizacoes.append("senha")

    if novo_stream and novo_stream in TIPOS_STREAM_VALIDOS and novo_stream != txt(row["tipo_stream_detectado"]):
        db.execute(
            "UPDATE dvrs SET tipo_stream=?, tipo_stream_detectado=?,"
            " ultimo_sucesso_em=datetime('now','localtime'), status_validacao='validado' WHERE id=?",
            (novo_stream, novo_stream, row["id"]),
        )
        registrar_log_aprendizado(db, row["id"], row["codigo"], "tipo_stream_detectado",
                                   txt(row["tipo_stream_detectado"]), novo_stream, "bot_auto",
                                   "Tipo de stream validado automaticamente")
        atualizacoes.append("tipo_stream")

    if modelo_detectado and modelo_detectado != txt(row["modelo_detectado"]):
        db.execute("UPDATE dvrs SET modelo_detectado=? WHERE id=?", (modelo_detectado, row["id"]))
        registrar_log_aprendizado(db, row["id"], row["codigo"], "modelo_detectado",
                                   txt(row["modelo_detectado"]), modelo_detectado, "bot_auto",
                                   "Modelo detectado atualizado")
        atualizacoes.append("modelo_detectado")

    if canais_detectados > 0 and canais_detectados != to_int(row["canais_detectados"], 0):
        db.execute("UPDATE dvrs SET canais_detectados=? WHERE id=?", (canais_detectados, row["id"]))
        registrar_log_aprendizado(db, row["id"], row["codigo"], "canais_detectados",
                                   str(to_int(row["canais_detectados"], 0)),
                                   str(canais_detectados), "bot_auto",
                                   "Canais detectados atualizados")
        atualizacoes.append("canais_detectados")

    db.commit()
    if atualizacoes:   # nada mudou -> nao regrava o JSON (e nao invalida os caches)
        exportar_json()
    return jsonify({"ok": True, "updated": atualizacoes,
                    "modelo_detectado": modelo_detectado,
                    "canais_detectados": canais_detectados if canais_detectados > 0 else ""})


_RE_COMPONENTE_PROIBIDO = re.compile(r'[\\/:*?"<>|\x00-\x1f]|\.\.')


def _nome_seguro_imagem(nome, codigo, categoria) -> str:
    """So o nome base, caracteres seguros, extensao de imagem permitida."""
    from werkzeug.utils import secure_filename
    base = secure_filename(os.path.basename(str(nome or "").replace("\\", "/")))
    raiz, ext = os.path.splitext(base)
    if not raiz:
        raiz = secure_filename(f"{codigo}_{categoria}") or "imagem"
    if ext.lower() not in EXTENSOES_IMAGEM_PERMITIDAS:
        ext = ".jpg"
    return f"{raiz[:80]}{ext.lower()}"


def _validar_imagem_captura(codigo, nome_arquivo, imagem_b64):
    """Devolve texto do erro, ou '' se ok."""
    # codigo vira nome de pasta: um unico componente, sem separador nem ".."
    if _RE_COMPONENTE_PROIBIDO.search(codigo) or codigo.strip(" .") != codigo:
        return "codigo_invalido"
    try:
        conteudo = base64.b64decode(imagem_b64, validate=True)
    except Exception:
        return "base64_invalido"
    try:
        from PIL import Image
        with Image.open(io.BytesIO(conteudo)) as im:
            im.verify()          # e mesmo uma imagem (nao um .py com nome de .jpg)
    except Exception:
        return "conteudo_nao_e_imagem"
    return ""


@bp.route("/save-captured-image", methods=["POST"])
@csrf.exempt
def api_save_captured_image():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data         = request.get_json(silent=True) or {}
    codigo       = texto_limpo(data.get("codigo"))
    categoria    = texto_limpo(data.get("categoria"))
    imagem_b64   = data.get("imagem_base64")
    nome_arquivo = texto_limpo(data.get("nome_arquivo"), f"{codigo}_{categoria}.jpg")
    origem       = texto_limpo(data.get("origem"), "captura_manual_admin")
    overwrite    = bool(data.get("overwrite", False))
    observacao   = texto_limpo(data.get("observacao"))

    if categoria not in CATEGORIAS_IMAGEM or not codigo or not imagem_b64:
        return jsonify({"ok": False, "error": "dados invalidos"}), 400
    if origem not in ORIGENS_IMAGEM:
        return jsonify({"ok": False, "error": f"origem invalida: {origem}"}), 400

    db  = get_db()
    dvr = db.execute("SELECT * FROM dvrs WHERE codigo = ? ORDER BY id LIMIT 1", (codigo,)).fetchone()
    if not dvr:
        return jsonify({"ok": False, "error": "DVR nao encontrado"}), 404

    total_ativas = contar_imagens_ativas_por_codigo_categoria(db, codigo, categoria)
    if total_ativas >= MAX_IMAGENS_POR_CODIGO_CATEGORIA and not overwrite:
        return jsonify({"ok": False, "error": "limite_excedido",
                        "message": f"Limite de {MAX_IMAGENS_POR_CODIGO_CATEGORIA} imagens."}), 400

    existe_principal = db.execute(
        "SELECT id FROM image_bank WHERE dvr_id = ? AND categoria = ? AND principal = 1 AND ativo = 1",
        (dvr["id"], categoria),
    ).fetchone()

    if existe_principal and not overwrite and origem == "rotina_inicial_bot":
        return jsonify({"ok": True, "status": "exists_skipped"})

    # ── Seguranca: caminho e conteudo ────────────────────────────────────────
    # nome_arquivo vinha cru do JSON para o os.path.join: com "x/../../app/a.py"
    # gravava bytes arbitrarios em qualquer lugar (no Windows o ".." e resolvido
    # pelo texto do caminho) -> sobrescrever codigo do painel. Agora: so o nome
    # base saneado, extensao de imagem, conteudo que decodifica como imagem e
    # destino obrigatoriamente dentro da pasta do DVR.
    erro = _validar_imagem_captura(codigo, nome_arquivo, imagem_b64)
    if erro:
        logger.warning("save-captured-image recusado (codigo=%r nome=%r): %s",
                       codigo, nome_arquivo, erro)
        return jsonify({"ok": False, "error": erro}), 400
    nome_arquivo, conteudo = _nome_seguro_imagem(nome_arquivo, codigo, categoria), \
                             base64.b64decode(imagem_b64, validate=False)

    base         = pasta_da_categoria(categoria)
    pasta        = os.path.join(base, codigo)
    nome_arquivo = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{nome_arquivo}"
    caminho_abs  = os.path.join(pasta, nome_arquivo)
    base_real    = os.path.realpath(base)
    if os.path.commonpath([base_real, os.path.realpath(caminho_abs)]) != base_real:
        logger.warning("save-captured-image: caminho fora do acervo recusado: %r", caminho_abs)
        return jsonify({"ok": False, "error": "caminho_invalido"}), 400
    os.makedirs(pasta, exist_ok=True)
    # Armazena caminho RELATIVO (<categoria>/<codigo>/<arquivo>) — portável entre máquinas/usuários
    caminho_rel  = os.path.join(categoria, codigo, nome_arquivo)

    with open(caminho_abs, "wb") as f:
        f.write(conteudo)

    salvar_imagem_indexada(db, dvr["id"], codigo, categoria, origem, caminho_rel, nome_arquivo,
                            principal=1 if overwrite or not existe_principal else 0,
                            observacao=observacao)
    db.commit()
    return jsonify({"ok": True, "status": "saved", "path": caminho_abs, "codigo": codigo,
                    "categoria": categoria,
                    "total_ativas": contar_imagens_ativas_por_codigo_categoria(db, codigo, categoria)})


@bp.route("/images", methods=["GET"])
@csrf.exempt
def api_get_images():
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    codigo    = texto_limpo(request.args.get("codigo"))
    categoria = texto_limpo(request.args.get("categoria"))
    if not codigo or categoria not in CATEGORIAS_IMAGEM:
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    db   = get_db()
    rows = db.execute(
        "SELECT id, caminho_arquivo, nome_arquivo, principal, criado_em"
        " FROM image_bank WHERE codigo = ? AND categoria = ? AND ativo = 1"
        " ORDER BY principal DESC, criado_em DESC",
        (codigo, categoria),
    ).fetchall()
    imagens = []
    for row in rows:
        caminho = resolver_caminho_imagem(row)
        if caminho and os.path.exists(caminho):
            imagens.append({"id": row["id"], "caminho_arquivo": caminho,
                            "nome_arquivo": row["nome_arquivo"],
                            "principal": row["principal"], "criado_em": row["criado_em"]})
        else:
            logger.warning("Imagem id=%s sem arquivo fisico: %s", row["id"], row["caminho_arquivo"])
    return jsonify({"ok": True, "codigo": codigo, "categoria": categoria, "imagens": imagens})


@bp.route("/access-requests/<int:request_id>/notifs", methods=["GET"])
@csrf.exempt
def api_get_request_notifs(request_id):
    """Retorna os pares (admin_telegram_id, message_id) da notificação
    de uma solicitação de acesso — usado pelo bot para editar mensagens
    dos demais admins quando um deles conclui a aprovação/rejeição."""
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db   = get_db()
    rows = db.execute(
        "SELECT admin_telegram_id, message_id FROM access_request_notif"
        " WHERE request_id = ?",
        (request_id,),
    ).fetchall()
    notifs = [{"admin_id": r["admin_telegram_id"], "message_id": r["message_id"]} for r in rows]
    return jsonify({"ok": True, "request_id": request_id, "notifs": notifs})



@bp.route("/images/<int:id>/file", methods=["GET"])
@csrf.exempt
def api_get_image_file(id):
    if not _token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    db  = get_db()
    row = db.execute(
        "SELECT ib.caminho_arquivo, ib.nome_arquivo, ib.categoria, d.codigo"
        " FROM image_bank ib"
        " LEFT JOIN dvrs d ON d.id = ib.dvr_id"
        " WHERE ib.id = ? AND ib.ativo = 1",
        (id,),
    ).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "imagem nao encontrada"}), 404
    caminho = resolver_caminho_imagem(row)
    if not caminho or not os.path.exists(caminho):
        return jsonify({"ok": False, "error": "arquivo fisico ausente"}), 404
    ext = os.path.splitext(caminho)[1].lower().lstrip(".")
    mime_map = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp"}
    mime = mime_map.get(ext, "application/octet-stream")
    nome_dl = row["nome_arquivo"] or f"imagem_{id}.{ext}"
    return send_file(caminho, mimetype=mime, as_attachment=False, download_name=nome_dl)
