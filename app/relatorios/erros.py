# -*- coding: utf-8 -*-
"""
relatorios/erros.py -- /relatorios/erros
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
# /relatorios/erros
# ---------------------------------------------------------------------------

@bp.route("/erros")
@login_required
@_rota_segura
def erros():
    import re as _re
    pd  = _pd()
    con = _conn()
    now = datetime.now()

    STATUS_INACESSIVEL = ("OFFLINE", "PING ALTO", "DESCONFIGURADO")

    # ── Erro 1: mais câmeras ativas do que canais cadastrados ─────────────
    # canais_cadastrado define o mosaico esperado (ex: 4ch para 2×2).
    # O operador pode registrar menos canais do que o DVR tem fisicamente —
    # isso é intencional. O erro real é quando canais_ativos > cadastrado,
    # pois o mosaico vai perder câmeras que estão gravando.
    rows_div = con.execute("""
        SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.cliente,
               d.canais           AS cadastrado,
               ds.canais_ativos   AS ativos,
               ds.canais_total    AS total_dvr,
               m.status
        FROM dvrs d
        JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        JOIN dvr_monitor m             ON m.dvr_id  = d.id
        WHERE d.ativo = 1
          AND d.canais IS NOT NULL
          AND ds.canais_ativos > d.canais
          AND m.status NOT IN ('OFFLINE','PING ALTO','DESCONFIGURADO')
        ORDER BY (ds.canais_ativos - d.canais) DESC, d.zona, d.codigo
    """).fetchall()
    divergencia = []
    for r in rows_div:
        d = dict(r)
        d["excesso"] = d["ativos"] - d["cadastrado"]   # câmeras ativas além do cadastro
        divergencia.append(d)

    # ── Erro 2: DVR online sem diagnóstico ou canais_total = 0 ────────────
    sem_diag = [dict(r) for r in con.execute("""
        SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.cliente,
               m.status,
               COALESCE(ds.verificado_em, '') AS verificado_em,
               COALESCE(ds.canais_total, -1)  AS canais_total
        FROM dvrs d
        JOIN dvr_monitor m ON m.dvr_id = d.id
        LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        WHERE d.ativo = 1
          AND m.status = 'ONLINE'
          AND (ds.dvr_id IS NULL OR ds.canais_total = 0 OR ds.canais_total IS NULL)
        ORDER BY d.zona, d.codigo
    """).fetchall()]

    # ── Erro 3: todos os canais sem sinal (DVR acessível) ─────────────────
    # canais_ativos = 0 E cameras_sem_sinal = canais_total → todas perderam sinal
    todos_sem_sinal = [dict(r) for r in con.execute("""
        SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.cliente,
               ds.canais_total, ds.cameras_sem_sinal, ds.canais_ignorados,
               ds.verificado_em, m.status
        FROM dvrs d
        JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        JOIN dvr_monitor m             ON m.dvr_id  = d.id
        WHERE d.ativo = 1
          AND m.status NOT IN ('OFFLINE','PING ALTO')
          AND ds.canais_total > 0
          AND ds.canais_ativos = 0
          AND ds.cameras_sem_sinal > 0
        ORDER BY ds.cameras_sem_sinal DESC, d.zona, d.codigo
    """).fetchall()]

    # ── Erro 4: canais ignorados excessivos (> 50% do total) ─────────────
    # Indica que o DVR tem muitos slots vazios cadastrados — suspeito de
    # erro no número de canais registrado ou câmeras não instaladas.
    ignorados_exc = []
    for r in con.execute("""
        SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.cliente,
               ds.canais_total, ds.canais_ignorados, ds.canais_ativos,
               ds.cameras_sem_sinal,
               ROUND(ds.canais_ignorados * 100.0 / ds.canais_total, 0) AS pct_vazios,
               m.status
        FROM dvrs d
        JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        JOIN dvr_monitor m             ON m.dvr_id  = d.id
        WHERE d.ativo = 1
          AND ds.canais_total > 0
          AND (ds.canais_ignorados * 1.0 / ds.canais_total) > 0.5
          AND m.status NOT IN ('OFFLINE','PING ALTO')
        ORDER BY pct_vazios DESC, d.zona, d.codigo
    """).fetchall():
        ignorados_exc.append(dict(r))

    # ── Erro 5: modelo implica N canais, cadastro diz M ───────────────────
    def _canais_do_modelo(modelo):
        if not modelo:
            return 0
        s = str(modelo).upper().strip()
        s = _re.split(r"\s*/\s*", s)[0].strip()
        m = _re.search(r"\d{2}(\d{2})", s)
        if m:
            return int(m.group(1))
        m = _re.search(r"(\d{2,4})(?:-|$|\s)", s)
        if m:
            return int(m.group(1)[-2:])
        return 0

    modelo_div = []
    for r in con.execute("""
        SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.cliente,
               d.canais AS cadastrado, d.modelo, d.tipo_stream,
               m.status
        FROM dvrs d
        JOIN dvr_monitor m ON m.dvr_id = d.id
        WHERE d.ativo = 1
          AND d.modelo IS NOT NULL AND d.modelo != ''
        ORDER BY d.zona, d.codigo
    """).fetchall():
        d = dict(r)
        ch_modelo = _canais_do_modelo(d["modelo"])
        if ch_modelo > 0 and ch_modelo != (d["cadastrado"] or 0):
            d["canais_modelo"] = ch_modelo
            d["diferenca"]     = ch_modelo - (d["cadastrado"] or 0)
            modelo_div.append(d)

    # ── KPIs ──────────────────────────────────────────────────────────────
    total_erros = (
        len(divergencia) + len(sem_diag) +
        len(todos_sem_sinal) + len(ignorados_exc) + len(modelo_div)
    )

    con.close()
    return render_template("relatorios/erros.html",
        divergencia=divergencia,
        sem_diag=sem_diag,
        todos_sem_sinal=todos_sem_sinal,
        ignorados_exc=ignorados_exc,
        modelo_div=modelo_div,
        total_erros=total_erros,
        now=now.strftime("%d/%m/%Y %H:%M"),
    )
