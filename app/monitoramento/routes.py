# -*- coding: utf-8 -*-
import os
import logging
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

bp = Blueprint("monitoramento", __name__)
from ..extensions import limiter
from ..database import get_db
from ..utils import texto_limpo, to_int_seguro, ITENS_POR_PAGINA, obter_config

logger = logging.getLogger("hermes")


@bp.route("/dashboard")
@login_required
def dashboard():
    from ..monitor import _monitor_status
    db = get_db()
    zonas = [r[0] for r in db.execute(
        "SELECT DISTINCT zona FROM dvrs WHERE zona != '' AND ativo=1 ORDER BY zona"
    ).fetchall()]
    bairros = [r[0] for r in db.execute(
        "SELECT DISTINCT bairro FROM dvrs WHERE bairro != '' AND ativo=1 ORDER BY bairro"
    ).fetchall()]
    clientes = [r[0] for r in db.execute(
        "SELECT DISTINCT cliente FROM dvrs WHERE cliente != '' AND cliente IS NOT NULL"
        " AND ativo=1 ORDER BY cliente"
    ).fetchall()]
    total = db.execute("SELECT COUNT(*) FROM dvrs WHERE ativo=1").fetchone()[0]
    cfg              = obter_config()
    stream_habilitado = str(cfg.get("stream_habilitado", "0")) == "1"
    return render_template(
        "dashboard.html",
        zonas=zonas, bairros=bairros, clientes=clientes, total=total,
        is_monitor=current_user.is_monitor,
        stream_habilitado=stream_habilitado,
    )


@bp.route("/relacao-offline")
@login_required
def relacao_offline():
    db    = get_db()
    zonas = [r[0] for r in db.execute(
        "SELECT DISTINCT zona FROM dvrs WHERE zona != '' AND ativo=1 ORDER BY zona"
    ).fetchall()]
    return render_template("relacao_offline.html", zonas=zonas,
                           so_leitura=current_user.is_monitor)


@bp.route("/logs-aprendizado")
@login_required
def logs_aprendizado():
    db      = get_db()
    pagina  = max(1, int(request.args.get("page", 1) or 1))
    offset  = (pagina - 1) * ITENS_POR_PAGINA
    total   = db.execute("SELECT COUNT(*) FROM dvr_aprendizado_log").fetchone()[0] or 0
    rows    = db.execute(
        "SELECT * FROM dvr_aprendizado_log ORDER BY criado_em DESC LIMIT ? OFFSET ?",
        (ITENS_POR_PAGINA, offset),
    ).fetchall()
    total_paginas = max(1, (total + ITENS_POR_PAGINA - 1) // ITENS_POR_PAGINA)
    return render_template(
        "logs_aprendizado.html", logs=rows, pagina=pagina,total_paginas=total_paginas, total_registros=total,
        inicio_registros=(0 if total == 0 else offset + 1),
        fim_registros=min(offset + ITENS_POR_PAGINA, total),
    )
