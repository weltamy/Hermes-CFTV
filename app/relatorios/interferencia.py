# -*- coding: utf-8 -*-
"""
relatorios/interferencia.py -- /relatorios/interferencia_legado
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
# /relatorios/interferencia  (mantido apenas para redirect — ver acima)
# ---------------------------------------------------------------------------

@bp.route("/interferencia_legado")
@login_required
@_rota_segura
def interferencia():
    pd  = _pd()
    con = _conn()
    now = datetime.now()

    # Referencia: dias esperados de gravacao por padrao de HD/canais
    # Bitrate padrao: ~180 GB/canal/mes para 1080PLite P30
    # 4ch  / 1TB  -> ~185 dias
    # 8ch  / 2TB  -> ~185 dias
    # 16ch / 2TB  -> ~92 dias
    DIAS_REF = {4: 180, 8: 180, 16: 90}

    rows_int = []
    if pd:
        df = _df_from_sql("""
            SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.canais,
                   ds.cameras_sem_sinal, ds.canais_total, ds.canais_ativos,
                   ds.gravando_3dias, ds.canais_desconfig, ds.canais_intermitentes,
                   ds.hd_capacidade_gb, ds.hd_uso_pct, ds.verificado_em,
                   m.status
            FROM dvrs d
            JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
            JOIN dvr_monitor m ON m.dvr_id = d.id
            WHERE d.ativo=1
        """, con)

        if df is not None and not df.empty:
            def dias_ref(canais):
                c = int(canais or 0)
                if c <= 4:  return DIAS_REF[4]
                if c <= 8:  return DIAS_REF[8]
                return DIAS_REF[16]

            df["dias_ref"] = df["canais"].apply(dias_ref)

            # Canais com problemas de gravacao
            df["canais_desconfig_n"] = df["canais_desconfig"].apply(
                lambda x: len(str(x).split(",")) if x and str(x).strip() else 0
            )
            df["canais_interm_n"] = df["canais_intermitentes"].apply(
                lambda x: len(str(x).split(",")) if x and str(x).strip() else 0
            )

            # Flag de interferencia: tem cameras sem sinal OU canais desconfigrados
            df["tem_interferencia"] = (
                (df["cameras_sem_sinal"] > 0) |
                (df["canais_desconfig_n"] > 0) |
                (df["canais_interm_n"] > 0)
            )

            # Score: soma ponderada dos problemas
            df["score_int"] = (
                df["cameras_sem_sinal"] * 3 +
                df["canais_desconfig_n"] * 2 +
                df["canais_interm_n"] * 1
            )

            df_flag = df[df["tem_interferencia"]].sort_values("score_int", ascending=False)
            for col in ["codigo","nome_local","zona","bairro","status",
                        "canais_desconfig","canais_intermitentes","verificado_em"]:
                if col in df_flag.columns:
                    df_flag = df_flag.copy()
                    df_flag[col] = df_flag[col].where(df_flag[col].notna(),"").astype(str).replace("nan","")
            for col in ["cameras_sem_sinal","canais_desconfig_n","canais_interm_n","score_int","canais"]:
                if col in df_flag.columns:
                    df_flag[col] = df_flag[col].fillna(0).astype(int)
            rows_int = df_flag.to_dict("records")

    # Resumo geral
    total_com_prob = len(rows_int)
    total_dvrs = con.execute(
        "SELECT COUNT(*) FROM dvrs d JOIN dvr_diagnostico_struct ds ON ds.dvr_id=d.id WHERE d.ativo=1"
    ).fetchone()[0]

    con.close()
    return render_template("relatorios/interferencia.html",
        rows_int=rows_int, total_com_prob=total_com_prob,
        total_dvrs=total_dvrs,
        now=now.strftime("%d/%m/%Y %H:%M"),
    )
