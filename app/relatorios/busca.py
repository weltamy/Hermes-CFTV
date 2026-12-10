# -*- coding: utf-8 -*-
"""
relatorios/busca.py -- /relatorios/busca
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
# /relatorios/busca
# ---------------------------------------------------------------------------

@bp.route("/busca")
@login_required
@_rota_segura
def busca():
    import re as _re
    pd  = _pd()
    con = _conn()
    now = datetime.now()

    q    = texto_limpo(request.args.get("q", ""))
    tipo = texto_limpo(request.args.get("tipo", "auto"))   # auto | cliente | codigo

    resultado_cliente = None
    resultado_codigo  = None
    sugestoes         = []

    # ── Lista de clientes disponíveis ────────────────────────────────────────
    clientes_disponiveis = [
        r[0] for r in con.execute(
            "SELECT DISTINCT cliente FROM dvrs "
            "WHERE ativo=1 AND cliente != '' ORDER BY cliente"
        ).fetchall()
    ]

    # ── Top prefixos de código para sugestões rápidas ────────────────────────
    def _prefixo(codigo):
        """'101-A' -> '101', 'EMEF-045-A' -> 'EMEF-045'"""
        m = _re.match(r'^(.+)-([A-Za-z]{1,2})$', str(codigo).strip())
        return m.group(1).upper() if m else str(codigo).strip().upper()

    # Coleta todos os prefixos com mais de 1 DVR (agrupamentos reais)
    all_codigos = [
        r[0] for r in con.execute(
            "SELECT codigo FROM dvrs WHERE ativo=1 ORDER BY codigo"
        ).fetchall()
    ]
    from collections import Counter as _Counter
    pfx_counts = _Counter(_prefixo(c) for c in all_codigos)
    top_prefixos = [p for p, cnt in pfx_counts.most_common(20) if cnt > 1]

    if q:
        q_up = q.strip().upper()

        # ── Detecção automática ──────────────────────────────────────────────
        if tipo == "auto":
            match_cliente = any(q_up in c.upper() for c in clientes_disponiveis)
            # Código: começa com dígito, ou é prefixo puro sem espaço
            match_codigo  = bool(_re.match(r'^[\dA-Z][\dA-Z\-]*$', q_up))
            if match_cliente and not match_codigo:
                tipo = "cliente"
            elif match_codigo:
                tipo = "codigo"
            else:
                tipo = "cliente"   # fallback

        # ── Busca por cliente ─────────────────────────────────────────────────
        if tipo in ("cliente", "auto"):
            df = _df_from_sql("""
                SELECT d.cliente, d.zona,
                       COUNT(DISTINCT d.id)                                        AS dvrs,
                       COUNT(DISTINCT CASE WHEN m.status='ONLINE' THEN d.id END)  AS dvrs_online,
                       SUM(COALESCE(ds.canais_ativos,0)
                           + COALESCE(ds.cameras_sem_sinal,0))                     AS cameras_fisicas,
                       SUM(COALESCE(ds.canais_ativos,0))                           AS cameras_ativas,
                       SUM(COALESCE(ds.cameras_sem_sinal,0))                       AS cam_sem_sinal,
                       SUM(COALESCE(ds.canais_ignorados,0))                        AS canais_vazios
                FROM dvrs d
                LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
                LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
                WHERE d.ativo=1 AND UPPER(d.cliente) LIKE UPPER(?)
                GROUP BY d.cliente, d.zona
                ORDER BY d.zona
            """, con, (f"%{q}%",))

            if df is not None and not df.empty:
                for col in ["cameras_fisicas","cameras_ativas","cam_sem_sinal","canais_vazios","dvrs","dvrs_online"]:
                    df[col] = df[col].fillna(0).astype(int)

                # Totais gerais
                total_dvrs     = int(df["dvrs"].sum())
                total_cameras  = int(df["cameras_fisicas"].sum())
                cameras_ativas = int(df["cameras_ativas"].sum())
                cam_sem_sinal  = int(df["cam_sem_sinal"].sum())
                canais_vazios  = int(df["canais_vazios"].sum())
                dvrs_online    = int(df["dvrs_online"].sum())

                # Agrupado por zona
                df_zona = df.groupby("zona", as_index=False).agg({
                    "dvrs": "sum", "dvrs_online": "sum",
                    "cameras_fisicas": "sum", "cameras_ativas": "sum",
                    "cam_sem_sinal": "sum",
                })
                df_zona["zona"] = df_zona["zona"].fillna("").astype(str)
                for col in ["dvrs","dvrs_online","cameras_fisicas","cameras_ativas","cam_sem_sinal"]:
                    df_zona[col] = df_zona[col].fillna(0).astype(int)
                df_zona = df_zona.sort_values("cameras_fisicas", ascending=False)

                resultado_cliente = {
                    "query":          q,
                    "total_dvrs":     total_dvrs,
                    "dvrs_online":    dvrs_online,
                    "total_cameras":  total_cameras,
                    "cameras_ativas": cameras_ativas,
                    "cam_sem_sinal":  cam_sem_sinal,
                    "canais_vazios":  canais_vazios,
                    "por_zona":       df_zona.to_dict("records"),
                }
                # Sugestões: outros clientes
                sugestoes = [c for c in clientes_disponiveis if q_up not in c.upper()]

        # ── Busca por código / prefixo ────────────────────────────────────────
        if tipo == "codigo":
            df = _df_from_sql("""
                SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.cliente,
                       COALESCE(m.status,'')                                        AS status,
                       COALESCE(ds.canais_ativos,0)                                 AS cameras_ativas,
                       COALESCE(ds.cameras_sem_sinal,0)                             AS cam_sem_sinal,
                       COALESCE(ds.canais_ignorados,0)                              AS canais_vazios,
                       COALESCE(ds.canais_ativos,0)+COALESCE(ds.cameras_sem_sinal,0) AS cameras_fisicas,
                       COALESCE(ds.verificado_em,'')                                AS verificado_em
                FROM dvrs d
                LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
                LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
                WHERE d.ativo=1 AND UPPER(d.codigo) LIKE UPPER(?)
                ORDER BY d.codigo
            """, con, (f"{q}%",))

            if df is not None and not df.empty:
                df["prefixo"] = df["codigo"].apply(_prefixo)
                for col in ["cameras_fisicas","cameras_ativas","cam_sem_sinal","canais_vazios"]:
                    df[col] = df[col].fillna(0).astype(int)
                for col in ["codigo","nome_local","zona","bairro","cliente","status","verificado_em"]:
                    df[col] = df[col].fillna("").astype(str).replace("nan","")

                total_dvrs     = len(df)
                total_cameras  = int(df["cameras_fisicas"].sum())
                cameras_ativas = int(df["cameras_ativas"].sum())
                cam_sem_sinal  = int(df["cam_sem_sinal"].sum())

                # Agrupa por prefixo
                grupos = []
                for pfx, grp in df.groupby("prefixo", sort=False):
                    grupos.append({
                        "prefixo":         pfx,
                        "dvrs":            grp.to_dict("records"),
                        "total_dvrs":      len(grp),
                        "total_cameras":   int(grp["cameras_fisicas"].sum()),
                        "cameras_ativas":  int(grp["cameras_ativas"].sum()),
                        "cam_sem_sinal":   int(grp["cam_sem_sinal"].sum()),
                    })
                # Ordena grupos por total de câmeras desc
                grupos.sort(key=lambda g: g["total_cameras"], reverse=True)

                resultado_codigo = {
                    "query":          q,
                    "total_dvrs":     total_dvrs,
                    "total_cameras":  total_cameras,
                    "cameras_ativas": cameras_ativas,
                    "cam_sem_sinal":  cam_sem_sinal,
                    "grupos":         grupos,
                }

                # Sugestões: prefixos cujo início numérico é próximo da busca
                base_num = _re.sub(r'[^0-9]', '', q_up)
                vistos = set()
                for pfx in top_prefixos:
                    if pfx == q_up:
                        continue
                    pfx_num = _re.sub(r'[^0-9]', '', pfx)
                    # Mesmo comprimento e mesmos 2 primeiros dígitos → "próximo"
                    if base_num and pfx_num and pfx_num[:2] == base_num[:2] and pfx_num != base_num:
                        vistos.add(pfx)
                    if len(vistos) >= 8:
                        break
                # Se não encontrou vizinhos, sugere top prefixos gerais
                if not vistos:
                    vistos = set(top_prefixos[:8]) - {q_up}
                sugestoes = sorted(vistos)

    con.close()
    return render_template("relatorios/busca.html",
        q=q, tipo=tipo,
        clientes_disponiveis=clientes_disponiveis,
        top_prefixos=top_prefixos,
        resultado_cliente=resultado_cliente,
        resultado_codigo=resultado_codigo,
        sugestoes=sugestoes,
        now=now.strftime("%d/%m/%Y %H:%M"),
    )
