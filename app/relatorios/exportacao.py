# -*- coding: utf-8 -*-
"""
relatorios/exportacao.py -- /relatorios/exportar/<tipo> (Excel)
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
                    _sanitize_rows, _esc_html, _rota_segura, SQL_STATUS_OFFLINE)
from .cameras import RETENCAO_META_DIAS, _dados_gravacao  # noqa: F401
from .equipamentos import SQL_EQUIPAMENTOS, marcar_alertas_hd

# ---------------------------------------------------------------------------
# /relatorios/exportar/<tipo>  — download Excel
# ---------------------------------------------------------------------------

@bp.route("/exportar/<tipo>")
@login_required
def exportar(tipo):
    from .exportar import (
        OPENPYXL_OK,
        gerar_disponibilidade, gerar_cameras,
        gerar_equipamentos, gerar_busca,
    )
    if not OPENPYXL_OK:
        abort(503, "openpyxl não disponível no servidor.")

    TIPOS_VALIDOS = {"disponibilidade", "cameras", "equipamentos", "busca"}
    if tipo not in TIPOS_VALIDOS:
        abort(404)

    con  = _conn()
    pd   = _pd()
    now  = datetime.now()
    now_str = now.strftime("%d/%m/%Y %H:%M")

    # ── Disponibilidade ──────────────────────────────────────────────────
    if tipo == "disponibilidade":
        from .disponibilidade import dados_disponibilidade
        offline_24h, zona_rows = dados_disponibilidade(con, now)
        con.close()
        buf = gerar_disponibilidade(offline_24h, zona_rows, now_str)
        nome = f"disponibilidade_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    # ── Câmeras ──────────────────────────────────────────────────────────
    elif tipo == "cameras":
        # mesma lista da pagina (Prioridade / cameras inoperantes, Etapa 6)
        from .cameras import dados_prioridade
        rows_cam = dados_prioridade(con, now)["rows_cam"]
        # Mesmo botao de export leva as abas de disponibilidade de gravacoes.
        grav = _dados_gravacao(con, now)
        con.close()
        buf = gerar_cameras(rows_cam, now_str, grav=grav,
                            meta_dias=RETENCAO_META_DIAS)
        nome = f"cameras_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    # ── Equipamentos ─────────────────────────────────────────────────────
    elif tipo == "equipamentos":
        rows_eq    = []
        alertas_hd = []
        if pd:
            df = _df_from_sql(SQL_EQUIPAMENTOS, con)
            if df is not None and not df.empty:
                df = marcar_alertas_hd(df, now)   # mesma regra da tela
                for col in ["codigo","nome_local","zona","bairro","modelo",
                            "tipo_stream","firmware","serial","hd_status",
                            "verificado_em","mon_status"]:
                    if col in df.columns:
                        df[col] = df[col].where(df[col].notna(),"").astype(str).replace("nan","")
                for col in ["hd_capacidade_gb","hd_livre_gb","hd_uso_pct","canais"]:
                    if col in df.columns:
                        df[col] = df[col].fillna(0)
                df["hd_alerta"] = df["hd_alerta"].fillna(False).astype(bool)
                rows_eq    = _sanitize_rows(df.to_dict("records"))
                alertas_hd = _sanitize_rows(df[df["hd_alerta"] == True].to_dict("records"))
        con.close()
        buf = gerar_equipamentos(rows_eq, alertas_hd, now_str)
        nome = f"equipamentos_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    # ── Busca: mesma selecao da pagina (?cliente=..&zona=..&sit=..&texto=..) ──
    elif tipo == "busca":
        from .busca import dados_busca, selecao_inicial, filtrar
        rows = dados_busca(con, now)
        con.close()
        buf = gerar_busca(filtrar(rows, selecao_inicial(request.args, rows)), now_str)
        nome = f"busca_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    else:
        abort(404)

    buf.seek(0)
    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=nome,
    )
