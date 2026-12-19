# -*- coding: utf-8 -*-
"""
relatorios/disponibilidade.py -- /relatorios/disponibilidade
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


def dados_disponibilidade(con, now):
    """DVRs fora do ar ha mais de 24 h e disponibilidade por zona.
    Usado pela pagina e pelo Excel (/relatorios/exportar/disponibilidade)."""
    pd = _pd()
    # ── DVRs offline > 24h ───────────────────────────────────────────────
    limite_24h = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    rows_offline = con.execute(f"""
        SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.ip,
               m.status,
               COALESCE(m.offline_desde,'') AS offline_desde,
               COALESCE(m.sub_estado,'')    AS sub_estado,
               o.observacao, o.tipo_falha
        FROM dvrs d
        JOIN dvr_monitor m ON m.dvr_id = d.id
        LEFT JOIN dvr_offline_relacao o ON o.dvr_id = d.id AND o.fechado=0
        WHERE d.ativo=1
          AND m.status IN {SQL_STATUS_OFFLINE}
          AND m.offline_desde <= ?
        ORDER BY m.offline_desde ASC
    """, (limite_24h,)).fetchall()
    
    offline_24h = []
    for r in rows_offline:
        od = r["offline_desde"] or ""
        horas = 0.0
        if od:
            try:
                horas = (now - datetime.strptime(od, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
            except Exception:
                pass
        offline_24h.append({
            "codigo":      r["codigo"],
            "nome_local":  r["nome_local"] or "",
            "zona":        r["zona"] or "",
            "bairro":      r["bairro"] or "",
            "ip":          r["ip"],
            "status":      r["status"],
            "offline_desde": od,
            "horas":       round(horas, 1),
            "sub_estado":  r["sub_estado"] or "",
            "observacao":  r["observacao"] or "",
            "tipo_falha":  r["tipo_falha"] or "",
        })
    
    # ── Disponibilidade por zona (pandas) ────────────────────────────────
    zona_rows = []
    if pd:
        df = _df_from_sql(f"""
            SELECT d.zona,
                   COUNT(*) as total,
                   SUM(CASE WHEN m.status='ONLINE' THEN 1 ELSE 0 END) as online,
                   SUM(CASE WHEN m.status IN {SQL_STATUS_OFFLINE}
                       THEN 1 ELSE 0 END) as inacessiveis
            FROM dvrs d
            LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
            WHERE d.ativo=1 AND d.zona != ''
            GROUP BY d.zona ORDER BY d.zona
        """, con)
        if df is not None and not df.empty:
            df["pct"] = (df["online"] / df["total"] * 100).round(1)
            zona_rows = df.to_dict("records")
    return offline_24h, zona_rows


# ---------------------------------------------------------------------------
# /relatorios/disponibilidade
# ---------------------------------------------------------------------------

@bp.route("/disponibilidade")
@login_required
@_rota_segura
def disponibilidade():
    pd  = _pd()
    con = _conn()
    now = datetime.now()

    # ── KPIs gerais ──────────────────────────────────────────────────────
    total    = con.execute("SELECT COUNT(*) FROM dvrs WHERE ativo=1").fetchone()[0]
    # so DVRs ativos (desativados/excluidos deixavam linhas em dvr_monitor)
    _mon = "FROM dvr_monitor m JOIN dvrs d ON d.id = m.dvr_id AND d.ativo = 1"
    online   = con.execute(f"SELECT COUNT(*) {_mon} WHERE m.status='ONLINE'").fetchone()[0]
    # combinados (ERRO DE HD+OFFLINE/+DESCONFIGURADO) contam como fora do ar,
    # nao como "erros" (o DVR nao responde)
    offline  = con.execute(f"SELECT COUNT(*) {_mon} WHERE m.status IN "
                           "('OFFLINE','ERRO DE HD+OFFLINE')").fetchone()[0]
    ping     = con.execute(f"SELECT COUNT(*) {_mon} WHERE m.status='PING ALTO'").fetchone()[0]
    desconf  = con.execute(f"SELECT COUNT(*) {_mon} WHERE m.status IN "
                           "('DESCONFIGURADO','ERRO DE HD+DESCONFIGURADO')").fetchone()[0]
    erros    = con.execute(
        f"SELECT COUNT(*) {_mon} WHERE m.status LIKE 'ERRO%' "
        f"AND m.status NOT IN {SQL_STATUS_OFFLINE}"
    ).fetchone()[0]

    pct_online = _safe_pct(online, total)

    offline_24h, zona_rows = dados_disponibilidade(con, now)

    # ── Falhas de grupo ativas ───────────────────────────────────────────
    falhas_grupo = con.execute("""
        SELECT tipo, grupo, pct_afetado, dvrs_afetados, dvrs_total_grupo,
               dt_inicio, duracao_horas
        FROM dvr_falha_grupo
        WHERE ativo=1
        ORDER BY pct_afetado DESC
    """).fetchall()
    falhas_grupo = [dict(r) for r in falhas_grupo]

    # ── Rankings históricos ───────────────────────────────────────────────
    _RANK_BASE = """
        SELECT d.nome_local, d.codigo, d.zona,
               COALESCE(d.cliente, d.zona, '') AS secretaria,
               r.{col} AS contagem,
               r.{extra}
        FROM dvr_ranking_eventos r
        JOIN dvrs d ON d.id = r.dvr_id
        WHERE r.{col} > 0
        ORDER BY r.{col} DESC
    """

    def _rank(col, extra=None):
        # extra = coluna de data do proprio ranking; offline/desconfig nao tem
        # (antes puxavam ultima_hd_troca_em, a data da troca de HD)
        extra = extra or col
        try:
            rows = con.execute(_RANK_BASE.format(col=col, extra=extra)).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.warning("Disponibilidade: ranking %s ilegivel (%s: %s)", col, type(e).__name__, e)
            return []

    rank_offline      = _rank("offline_count")
    rank_hd           = _rank("hd_troca_count",       extra="ultima_hd_troca_em")
    rank_data_hora    = _rank("data_hora_count",       extra="ultima_data_hora_em")
    rank_desconfig    = _rank("desconfigurado_count")

    rank_totais = {
        "offline":    len(rank_offline),
        "hd":         len(rank_hd),
        "data_hora":  len(rank_data_hora),
        "desconfig":  len(rank_desconfig),
    }

    con.close()
    return render_template("relatorios/disponibilidade.html",
        total=total, online=online, offline=offline, ping=ping,
        desconf=desconf, erros=erros, pct_online=pct_online,
        offline_24h=offline_24h, zona_rows=zona_rows,
        falhas_grupo=falhas_grupo,
        rank_offline=rank_offline, rank_hd=rank_hd,
        rank_data_hora=rank_data_hora, rank_desconfig=rank_desconfig,
        rank_totais=rank_totais,
        now=now.strftime("%d/%m/%Y %H:%M"),
    )
