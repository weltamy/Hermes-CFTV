# -*- coding: utf-8 -*-
"""
relatorios/manutencao.py -- /relatorios/manutencao (+ agendar)
(dividido do antigo relatorios/routes.py em 27/11/2026; codigo sem alteracao)
"""
import io
import logging
from datetime import datetime, timedelta
from flask import render_template, request, send_file, abort
from flask_login import login_required, current_user

from ..database import get_db
from ..utils import texto_limpo, to_int
from ..extensions import csrf
from .comum import (bp, logger, _pd, _df_from_sql, _conn, _safe_pct,  # noqa: F401
                    _sanitize_rows, _esc_html, _rota_segura)


# ---------------------------------------------------------------------------
# /relatorios/manutencao
# ---------------------------------------------------------------------------

@bp.route("/manutencao")
@login_required
@_rota_segura
def manutencao():
    pd  = _pd()
    con = _conn()
    now = datetime.now()

    zona_filtro   = texto_limpo(request.args.get("zona"))
    status_filtro = texto_limpo(request.args.get("status_atend"))

    where = ["ch.dt_fim IS NULL"]
    params = []
    if zona_filtro:
        where.append("d.zona = ?")
        params.append(zona_filtro)
    if status_filtro:
        where.append("ch.status_atend = ?")
        params.append(status_filtro)

    sql = f"""
        SELECT ch.id, ch.dvr_id, ch.codigo, d.nome_local, d.zona, d.bairro,
               d.ip, ch.canal, ch.dt_inicio, ch.status_atend,
               ch.dt_agendamento, ch.observacao,
               m.status AS mon_status
        FROM dvr_camera_hist ch
        JOIN dvrs d ON d.id = ch.dvr_id
        LEFT JOIN dvr_monitor m ON m.dvr_id = ch.dvr_id
        WHERE {' AND '.join(where)}
        ORDER BY
            CASE ch.status_atend WHEN 'pendente' THEN 0 WHEN 'programado' THEN 1 ELSE 2 END,
            ch.dt_inicio ASC
    """

    rows = []
    if pd:
        df = _df_from_sql(sql, con, params)
        if df is not None and not df.empty:
            df["duracao_aberto"] = df["dt_inicio"].apply(
                lambda d: round((now - datetime.strptime(d, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1)
                if d else 0
            )
            rows = df.to_dict("records")
    else:
        raw = con.execute(sql, params).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            di = d.get("dt_inicio") or ""
            try:
                d["duracao_aberto"] = round(
                    (now - datetime.strptime(di, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1
                ) if di else 0.0
            except Exception:
                d["duracao_aberto"] = 0.0
            rows.append(d)

    # Contadores por status
    pendentes   = sum(1 for r in rows if r.get("status_atend") == "pendente")
    programados = sum(1 for r in rows if r.get("status_atend") == "programado")

    zonas = [r[0] for r in con.execute(
        "SELECT DISTINCT zona FROM dvrs WHERE zona!='' AND ativo=1 ORDER BY zona"
    ).fetchall()]

    con.close()
    return render_template("relatorios/manutencao.html",
        rows=rows, pendentes=pendentes, programados=programados,
        zonas=zonas, zona_filtro=zona_filtro, status_filtro=status_filtro,
        now=now.strftime("%d/%m/%Y %H:%M"),
    )


@bp.route("/manutencao/agendar/<int:hist_id>", methods=["POST"])
@csrf.exempt
@login_required
def manutencao_agendar(hist_id):
    """Atualiza status_atend e dt_agendamento de um registro de camera_hist."""
    from flask import jsonify
    data       = request.get_json(silent=True) or {}
    novo_status = texto_limpo(data.get("status_atend"))
    dt_agend    = texto_limpo(data.get("dt_agendamento"))

    VALIDOS = {"pendente", "programado", "concluido"}
    if novo_status not in VALIDOS:
        return jsonify({"ok": False, "error": "status invalido"}), 400

    db = get_db()
    row = db.execute("SELECT id FROM dvr_camera_hist WHERE id=?", (hist_id,)).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "registro nao encontrado"}), 404

    db.execute(
        "UPDATE dvr_camera_hist SET status_atend=?, dt_agendamento=? WHERE id=?",
        (novo_status, dt_agend or None, hist_id)
    )
    # Se concluido e ainda sem dt_fim, fechar agora
    if novo_status == "concluido":
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.execute(
            "UPDATE dvr_camera_hist SET dt_fim=?, duracao_horas=("
            "  (julianday(?) - julianday(dt_inicio)) * 24"
            ") WHERE id=? AND dt_fim IS NULL",
            (agora, agora, hist_id)
        )
    db.commit()
    return jsonify({"ok": True})
