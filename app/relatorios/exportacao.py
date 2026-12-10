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
                    _sanitize_rows, _esc_html, _rota_segura)
from .cameras import RETENCAO_META_DIAS, _dados_gravacao  # noqa: F401

# ---------------------------------------------------------------------------
# /relatorios/exportar/<tipo>  — download Excel
# ---------------------------------------------------------------------------

@bp.route("/exportar/<tipo>")
@login_required
def exportar(tipo):
    from .exportar import (
        OPENPYXL_OK,
        gerar_disponibilidade, gerar_cameras,
        gerar_manutencao, gerar_equipamentos,
        gerar_interferencia,
    )
    if not OPENPYXL_OK:
        abort(503, "openpyxl não disponível no servidor.")

    TIPOS_VALIDOS = {"disponibilidade", "cameras", "manutencao",
                     "equipamentos", "interferencia"}
    if tipo not in TIPOS_VALIDOS:
        abort(404)

    con  = _conn()
    pd   = _pd()
    now  = datetime.now()
    now_str = now.strftime("%d/%m/%Y %H:%M")

    # ── Disponibilidade ──────────────────────────────────────────────────
    if tipo == "disponibilidade":
        limite_24h = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
        rows_offline = con.execute("""
            SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.ip,
                   m.status,
                   COALESCE(m.offline_desde,'') AS offline_desde,
                   COALESCE(m.sub_estado,'')    AS sub_estado,
                   o.observacao, o.tipo_falha
            FROM dvrs d
            JOIN dvr_monitor m ON m.dvr_id = d.id
            LEFT JOIN dvr_offline_relacao o ON o.dvr_id = d.id AND o.fechado=0
            WHERE d.ativo=1
              AND m.status IN ('OFFLINE','PING ALTO','DESCONFIGURADO')
              AND m.offline_desde <= ?
            ORDER BY m.offline_desde ASC
        """, (limite_24h,)).fetchall()
        offline_24h = []
        for r in rows_offline:
            od = r["offline_desde"] or ""
            horas = 0.0
            if od:
                try:
                    horas = round(
                        (now - datetime.strptime(od, "%Y-%m-%d %H:%M:%S")
                         ).total_seconds() / 3600, 1)
                except Exception:
                    pass
            offline_24h.append({
                "codigo": r["codigo"], "nome_local": r["nome_local"] or "",
                "zona": r["zona"] or "", "bairro": r["bairro"] or "",
                "ip": r["ip"], "status": r["status"],
                "offline_desde": od, "horas": horas,
                "sub_estado": r["sub_estado"] or "",
                "observacao": r["observacao"] or "",
                "tipo_falha": r["tipo_falha"] or "",
            })
        zona_rows = []
        if pd:
            df = _df_from_sql("""
                SELECT d.zona, COUNT(*) as total,
                       SUM(CASE WHEN m.status='ONLINE' THEN 1 ELSE 0 END) as online,
                       SUM(CASE WHEN m.status IN ('OFFLINE','PING ALTO','DESCONFIGURADO')
                           THEN 1 ELSE 0 END) as inacessiveis
                FROM dvrs d LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
                WHERE d.ativo=1 AND d.zona != ''
                GROUP BY d.zona ORDER BY d.zona
            """, con)
            if df is not None and not df.empty:
                df["pct"] = (df["online"] / df["total"] * 100).round(1)
                zona_rows = df.to_dict("records")
        con.close()
        buf = gerar_disponibilidade(offline_24h, zona_rows, now_str)
        nome = f"disponibilidade_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    # ── Câmeras ──────────────────────────────────────────────────────────
    elif tipo == "cameras":
        rows_cam = []
        if pd:
            df = _df_from_sql("""
                SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.ip,
                       ds.canais_total, ds.canais_ativos, ds.cameras_sem_sinal,
                       ds.canais_ignorados, ds.gravando_hoje, ds.gravando_3dias,
                       ds.canais_desconfig, ds.canais_intermitentes,
                       ds.verificado_em, m.status
                FROM dvr_diagnostico_struct ds
                JOIN dvrs d ON d.id = ds.dvr_id
                JOIN dvr_monitor m ON m.dvr_id = d.id
                WHERE d.ativo=1 AND ds.cameras_sem_sinal > 0
                ORDER BY ds.cameras_sem_sinal DESC, d.zona, d.codigo
            """, con)
            if df is not None and not df.empty:
                for col in ["codigo","nome_local","zona","bairro","ip","status",
                            "canais_desconfig","canais_intermitentes","verificado_em"]:
                    if col in df.columns:
                        df[col] = df[col].where(df[col].notna(),"").astype(str).replace("nan","")
                for col in ["canais_total","canais_ativos","cameras_sem_sinal","canais_ignorados"]:
                    if col in df.columns:
                        df[col] = df[col].fillna(0).astype(int)
                rows_cam = df.to_dict("records")
        # Mesmo botao de export leva as abas de disponibilidade de gravacoes.
        grav = _dados_gravacao(con, now)
        con.close()
        buf = gerar_cameras(rows_cam, now_str, grav=grav,
                            meta_dias=RETENCAO_META_DIAS)
        nome = f"cameras_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    # ── Manutenção ───────────────────────────────────────────────────────
    elif tipo == "manutencao":
        rows = []
        sql = """
            SELECT ch.codigo, d.nome_local, d.zona, d.bairro,
                   d.ip, ch.canal, ch.dt_inicio, ch.status_atend,
                   ch.dt_agendamento, ch.observacao
            FROM dvr_camera_hist ch
            JOIN dvrs d ON d.id = ch.dvr_id
            WHERE ch.dt_fim IS NULL
            ORDER BY
                CASE ch.status_atend WHEN 'pendente' THEN 0 WHEN 'programado' THEN 1 ELSE 2 END,
                ch.dt_inicio ASC
        """
        if pd:
            df = _df_from_sql(sql, con)
            if df is not None and not df.empty:
                df["duracao_aberto"] = df["dt_inicio"].apply(
                    lambda d: round(
                        (now - datetime.strptime(d, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1
                    ) if d else 0
                )
                rows = df.to_dict("records")
        else:
            raw = con.execute(sql).fetchall()
            for r in raw:
                rd = dict(r)
                di = rd.get("dt_inicio") or ""
                try:
                    rd["duracao_aberto"] = round(
                        (now - datetime.strptime(di, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1
                    ) if di else 0.0
                except Exception:
                    rd["duracao_aberto"] = 0.0
                rows.append(rd)
        con.close()
        buf = gerar_manutencao(rows, now_str)
        nome = f"manutencao_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    # ── Equipamentos ─────────────────────────────────────────────────────
    elif tipo == "equipamentos":
        rows_eq    = []
        alertas_hd = []
        if pd:
            df = _df_from_sql("""
                SELECT d.codigo, d.nome_local, d.zona, d.bairro,
                       d.canais, d.tipo_stream, d.modelo,
                       COALESCE(d.tipo_equipamento, 'dvr') AS tipo_equipamento,
                       ds.firmware, ds.serial,
                       ds.hd_capacidade_gb, ds.hd_livre_gb,
                       ds.hd_uso_pct, ds.hd_status, ds.verificado_em,
                       COALESCE(m.status, '') AS mon_status
                FROM dvrs d
                LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
                LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
                WHERE d.ativo=1
                ORDER BY d.zona, d.codigo
            """, con)
            if df is not None and not df.empty:
                STATUS_OFFLINE_SET = {
                    "OFFLINE", "PING ALTO", "DESCONFIGURADO",
                    "ERRO DE HD+OFFLINE", "ERRO DE HD+DESCONFIGURADO",
                }
                df["mon_status"] = df["mon_status"].fillna("").astype(str)
                df["dvr_offline"] = df["mon_status"].isin(STATUS_OFFLINE_SET)
                # Speed dome nao tem HD por projeto -- fora dos alertas.
                df["sem_hd_esperado"] = (
                    df["tipo_equipamento"].fillna("dvr").astype(str)
                      .str.lower().eq("speed_dome")
                )
                df["hd_alerta"] = ((
                    df["hd_status"].apply(
                        lambda s: bool(s) and str(s).lower() not in ("ok", "normal", "")
                    ) & ~df["dvr_offline"]
                ) | (
                    (df["hd_capacidade_gb"].fillna(0) == 0) & ~df["dvr_offline"]
                )) & ~df["sem_hd_esperado"]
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

    # ── Interferência / Prioridade ────────────────────────────────────────
    elif tipo == "interferencia":
        rows_int = []
        if pd:
            df = _df_from_sql("""
                SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.canais,
                       ds.cameras_sem_sinal, ds.canais_desconfig,
                       ds.canais_intermitentes, ds.verificado_em, m.status
                FROM dvrs d
                JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
                JOIN dvr_monitor m ON m.dvr_id = d.id
                WHERE d.ativo=1
            """, con)
            if df is not None and not df.empty:
                df["canais_desconfig_n"] = df["canais_desconfig"].apply(
                    lambda x: len(str(x).split(",")) if x and str(x).strip() else 0
                )
                df["canais_interm_n"] = df["canais_intermitentes"].apply(
                    lambda x: len(str(x).split(",")) if x and str(x).strip() else 0
                )
                df["score_int"] = (
                    df["cameras_sem_sinal"].fillna(0) * 3 +
                    df["canais_desconfig_n"] * 2 +
                    df["canais_interm_n"] * 1
                )
                df = df[df["score_int"] > 0].sort_values("score_int", ascending=False)
                for col in ["codigo","nome_local","zona","bairro","status",
                            "canais_desconfig","canais_intermitentes","verificado_em"]:
                    if col in df.columns:
                        df[col] = df[col].where(df[col].notna(),"").astype(str).replace("nan","")
                for col in ["cameras_sem_sinal","canais_desconfig_n","canais_interm_n",
                            "score_int","canais"]:
                    if col in df.columns:
                        df[col] = df[col].fillna(0).astype(int)
                rows_int = df.to_dict("records")
        con.close()
        buf = gerar_interferencia(rows_int, now_str)
        nome = f"interferencia_{now.strftime('%Y%m%d_%H%M')}.xlsx"

    else:
        abort(404)

    buf.seek(0)
    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=nome,
    )
