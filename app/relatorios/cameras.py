# -*- coding: utf-8 -*-
"""
relatorios/cameras.py -- /relatorios/cameras_gravacao (+ redirects /cameras e /interferencia)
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
# /relatorios/cameras_gravacao  (unifica cameras + interferencia)
# ---------------------------------------------------------------------------

@bp.route("/cameras")
@bp.route("/interferencia")
@login_required
def _cameras_interferencia_redirect():
    from flask import redirect, url_for
    return redirect(url_for("relatorios.cameras_gravacao"), code=301)


# ---------------------------------------------------------------------------
# Disponibilidade de gravacoes (dias retidos no HD)
# Coletado pela thread dvr-retencao-auto (diaria, 12h) — ver app/retencao_auto.py
# ---------------------------------------------------------------------------

# Meta contratual: 30 dias. A barra por zona usa isso como 100% — nao o maximo
# observado, senao a pior zona pareceria boa num parque todo ruim.
RETENCAO_META_DIAS = 30
# Medicao mais velha que isto fica fora das medias/percentuais (continua na tabela)
GRAV_KPI_MAX_IDADE_DIAS = 7
# Tendencia: queda menor que isto e a oscilacao normal da sobrescrita (169 de 338
# "quedas" em 10/12 eram de 1-3 dias)
GRAV_TREND_QUEDA_MIN = 5

GRAV_CLASSES = ("CONFORME", "REGULAR", "ALERTA", "CRITICO",
                "EM_FORMACAO", "SEM_DADOS", "N/A")

# Ordem do ranking "menor retencao": quem precisa de atendimento primeiro.
# EM_FORMACAO fica atras de CONFORME de proposito — HD trocado com 3 dias nao
# e problema, e ordenar so por dias jogaria os criticos reais fora da vista.
GRAV_SEVERIDADE = {
    "CRITICO": 0, "ALERTA": 1, "REGULAR": 2, "CONFORME": 3, "EM_FORMACAO": 4,
}

GRAV_BADGE = {
    "CONFORME":    ("gb-conforme", "Conforme"),
    "REGULAR":     ("gb-regular",  "Regular"),
    "ALERTA":      ("gb-alerta",   "Alerta"),
    "CRITICO":     ("gb-critico",  "Crítico"),
    "EM_FORMACAO": ("gb-formacao", "Em formação"),
    "SEM_DADOS":   ("gb-semdados", "Sem dados"),
    "N/A":         ("gb-semdados", "N/A"),
}


def _dados_gravacao(con, now):
    """
    Monta os blocos da secao "Disponibilidade de Gravacoes".

    Le apenas dvr_diagnostico_struct e dvr_retencao_hist — nenhuma consulta a
    DVR acontece aqui. Equipamento sem medicao concluida (gravacao_classe
    vazia) fica fora de tudo: nao inventa dado que a rodada nao produziu.
    """
    rows = con.execute("""
        SELECT d.codigo, d.nome_local, d.zona,
               COALESCE(ds.dias_gravacao,         -1)  AS dias,
               COALESCE(ds.dias_gravacao_min,     -1)  AS dias_min,
               COALESCE(ds.dias_gravacao_efetivo, -1)  AS dias_efetivo,
               COALESCE(ds.gravacao_classe,       '')  AS classe,
               COALESCE(ds.gravacao_projetado,     0)  AS projetado,
               COALESCE(ds.gravacao_aprox,         0)  AS aprox,
               COALESCE(ds.gravacao_desde,        '')  AS desde,
               COALESCE(ds.gravacao_motivo,       '')  AS motivo,
               COALESCE(ds.gravacao_verificado_em,'')  AS verificado_em,
               COALESCE(ds.hd_capacidade_gb,     0.0)  AS hd_gb,
               COALESCE(ds.hd_uso_pct,           0.0)  AS hd_uso,
               COALESCE(ds.canais_desconfig,      '')  AS canais_desconfig,
               COALESCE(m.status,                 '')  AS status
        FROM dvrs d
        JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        LEFT JOIN dvr_monitor m        ON m.dvr_id  = d.id
        WHERE d.ativo = 1
          AND COALESCE(ds.gravacao_classe, '') != ''
    """).fetchall()

    grav_rows, kpis = [], {c: 0 for c in GRAV_CLASSES}
    for r in rows:
        row = dict(r)
        classe = row["classe"]
        kpis[classe] = kpis.get(classe, 0) + 1
        cls_css, rotulo = GRAV_BADGE.get(classe, ("gb-semdados", classe))
        row["classe_css"] = cls_css
        row["classe_lbl"] = rotulo
        row["medido"]     = row["dias"] >= 0
        # Piso da janela: mostra "90+" em vez de um numero exato que nao e exato.
        row["dias_txt"]   = (f"{row['dias']}+" if (row["medido"] and row["aprox"])
                             else (str(row["dias"]) if row["medido"] else "—"))
        row["hd_uso"]     = round(float(row["hd_uso"] or 0), 1)
        grav_rows.append(row)

    # N/A (speed dome) nao e problema nem conquista: fora dos rankings.
    medidos = [r for r in grav_rows if r["medido"] and r["classe"] != "N/A"]

    # Ranking: severidade primeiro, depois menor retencao, depois pior canal.
    rank_grav = sorted(medidos, key=lambda r: (
        GRAV_SEVERIDADE.get(r["classe"], 9), r["dias"], r["dias_min"]))

    # Media/percentuais/zonas so com medicao recente: DVR offline ha semanas
    # (89 em 10/12, o mais velho de 01/09) nao representa a rede hoje. Na
    # tabela e no ranking ele continua, com a data da medicao.
    corte = (now - timedelta(days=GRAV_KPI_MAX_IDADE_DIAS)).strftime("%Y-%m-%d %H:%M:%S")
    medidos = [r for r in medidos if (r["verificado_em"] or "") >= corte]

    # Media e mediana da rede
    valores = sorted(r["dias"] for r in medidos)
    n = len(valores)
    media   = round(sum(valores) / n, 1) if n else 0
    mediana = (valores[n // 2] if n % 2 else
               (valores[n // 2 - 1] + valores[n // 2]) / 2) if n else 0
    abaixo30 = sum(1 for r in medidos if r["dias"] <= 30)
    abaixo10 = sum(1 for r in medidos if r["dias"] <= 10)

    resumo = {
        "medidos":     n,
        "media":       media,
        "mediana":     round(float(mediana), 1) if n else 0,
        "pct_ok":      round((n - abaixo30) / n * 100, 1) if n else 0,
        "pct_ab30":    round(abaixo30 / n * 100, 1) if n else 0,
        "pct_ab10":    round(abaixo10 / n * 100, 1) if n else 0,
    }

    # Por zona: media de dias + contagem de criticos/alerta
    zonas = {}
    for r in medidos:
        z = (r["zona"] or "").strip() or "—"
        d = zonas.setdefault(z, {"zona": z, "soma": 0, "n": 0,
                                 "criticos": 0, "alerta": 0})
        d["soma"] += r["dias"]; d["n"] += 1
        if r["classe"] == "CRITICO": d["criticos"] += 1
        elif r["classe"] == "ALERTA": d["alerta"] += 1
    grav_zonas = []
    for d in zonas.values():
        d["media"] = round(d["soma"] / d["n"], 1) if d["n"] else 0
        # Barra: 30 dias = 100% (a meta contratual, nao o maximo observado)
        d["pct"] = min(100, round(d["media"] / RETENCAO_META_DIAS * 100, 1))
        grav_zonas.append(d)
    grav_zonas.sort(key=lambda d: d["media"])

    # Tendencia: compara com a medicao mais antiga dos ultimos 35 dias.
    # Exige 7 dias de distancia — comparar com a de ontem seria ruido.
    limite   = (now - timedelta(days=35)).strftime("%Y-%m-%d")
    max_dia  = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    grav_trend = []
    try:
        trend_rows = con.execute("""
            SELECT d.codigo, d.nome_local, d.zona,
                   h.dias_gravacao AS antes, h.dia AS dia_antes,
                   ds.dias_gravacao AS agora,
                   COALESCE(ds.gravacao_classe, '') AS classe,
                   -- HD trocado depois da medicao de referencia: queda esperada
                   (COALESCE(ds.hd_evento, '') = 'trocado'
                    OR COALESCE(re.ultima_hd_troca_em, '') >= h.dia) AS hd_trocado
            FROM (
                SELECT dvr_id, MIN(dia) AS dia_ini
                FROM dvr_retencao_hist
                WHERE dia >= ? AND dia <= ? AND dias_gravacao >= 0
                GROUP BY dvr_id
            ) b
            JOIN dvr_retencao_hist h
                 ON h.dvr_id = b.dvr_id AND h.dia = b.dia_ini
            JOIN dvrs d                     ON d.id      = b.dvr_id
            JOIN dvr_diagnostico_struct ds   ON ds.dvr_id = b.dvr_id
            LEFT JOIN dvr_ranking_eventos re ON re.dvr_id = b.dvr_id
            WHERE d.ativo = 1
              AND ds.dias_gravacao >= 0
              AND COALESCE(ds.gravacao_classe, '') NOT IN ('', 'N/A', 'SEM_DADOS')
        """, (limite, max_dia)).fetchall()
    except Exception as e:
        logger.warning("Cameras: tendencia de gravacao ilegivel (%s: %s)", type(e).__name__, e)
        trend_rows = []

    for r in trend_rows:
        row = dict(r)
        row["variacao"] = int(row["agora"]) - int(row["antes"])
        if row["variacao"] > -GRAV_TREND_QUEDA_MIN:
            continue                      # so quedas reais interessam
        row["hd_trocado"] = bool(row["hd_trocado"])
        cls_css, rotulo = GRAV_BADGE.get(row["classe"], ("gb-semdados", row["classe"]))
        row["classe_css"] = cls_css
        row["classe_lbl"] = rotulo
        grav_trend.append(row)
    grav_trend.sort(key=lambda r: r["variacao"])

    return {
        "grav_rows":   grav_rows,
        "rank_grav":   rank_grav,
        "grav_zonas":  grav_zonas,
        "grav_trend":  grav_trend,
        "grav_kpis":   kpis,
        "grav_resumo": resumo,
    }


# ---------------------------------------------------------------------------
# Cameras preto e branco (camera presa no IR) -- rodada diaria app/pb_auto.py
# ---------------------------------------------------------------------------

def _dados_pb(con, now):
    """Uma linha por DVR com canal P/B recente. dias = ha quantos dias o canal
    P/B mais antigo do DVR esta assim (pb_desde). Canais de ambiente interno
    (pb_auto.sql_ignorado) vao para pb_int_rows, fora da contagem."""
    from ..pb_auto import PB_HORA, sql_ignorado, sql_recente, na_janela
    try:
        rows = con.execute("""
            SELECT p.dvr_id, d.codigo, d.nome_local, d.zona, p.canal, p.barra,
                   p.pb_desde, p.verificado_em, p.ext_nota, p.ambiente_manual,
                   %s AS ignorado
            FROM dvr_canal_pb p JOIN dvrs d ON d.id = p.dvr_id
            WHERE d.ativo = 1 AND p.classe = 'pb'
              AND %s
            ORDER BY d.codigo, p.canal
        """ % (sql_ignorado(prefixo="p."), sql_recente("p."))).fetchall()
        ultima = con.execute("SELECT MAX(verificado_em) FROM dvr_canal_pb").fetchone()[0]
    except Exception as e:                       # tabela ainda nao criada
        logger.warning("relatorios: dvr_canal_pb indisponivel: %s", e)
        rows, ultima = [], None
    por = {}
    hoje = now.date()
    for r in rows:
        d = por.setdefault((int(r["ignorado"]), r["dvr_id"]), {
            "interno": bool(r["ignorado"]),
            "dvr_id": r["dvr_id"], "codigo": r["codigo"], "nome_local": r["nome_local"] or "",
            "zona": r["zona"] or "", "canais": [], "barra": False,
            "pb_desde": r["pb_desde"] or r["verificado_em"], "verificado_em": r["verificado_em"]})
        d["canais"].append({"canal": r["canal"], "barra": bool(r["barra"]),
                            "nota": r["ext_nota"], "manual": r["ambiente_manual"] or "",
                            "desde": (r["pb_desde"] or r["verificado_em"] or "")[:10]})
        d["barra"] = d["barra"] or bool(r["barra"])
        d["pb_desde"] = min(d["pb_desde"], r["pb_desde"] or r["verificado_em"])
        d["verificado_em"] = max(d["verificado_em"], r["verificado_em"])
    lista, internos = [], []
    for d in por.values():
        try:
            d["dias"] = (hoje - datetime.strptime(d["pb_desde"][:10], "%Y-%m-%d").date()).days
        except (TypeError, ValueError):
            d["dias"] = 0
        (internos if d["interno"] else lista).append(d)
    lista.sort(key=lambda d: (-d["dias"], -len(d["canais"]), d["codigo"]))
    internos.sort(key=lambda d: d["codigo"])
    return {"pb_rows": lista,
            "pb_int_rows": internos,
            "pb_int_canais": sum(len(d["canais"]) for d in internos),
            "pb_canais": sum(len(d["canais"]) for d in lista),
            "pb_barra": sum(1 for d in lista if d["barra"]),
            "pb_novos": sum(1 for d in lista if d["dias"] == 0),
            "pb_velhos": sum(1 for d in lista if d["dias"] >= 3),
            "pb_ultima": (ultima or "")[:16], "pb_hora": PB_HORA, "pb_na_janela": na_janela()}


@bp.route("/cameras_pb")
@login_required
@_rota_segura
def cameras_pb():
    """Pagina exclusiva das cameras P/B: um card por canal, para revisar e
    marcar interno/externo (o card do cameras_gravacao continua o resumo)."""
    from ambiente_pb import CORTE_INTERNO
    now = datetime.now()
    con = _conn()
    try:
        pb = _dados_pb(con, now)
    finally:
        con.close()
    canais = []
    for r in pb["pb_rows"] + pb["pb_int_rows"]:
        for c in r["canais"]:
            canais.append({"dvr": r["dvr_id"], "canal": c["canal"], "codigo": r["codigo"],
                           "local": r["nome_local"], "zona": r["zona"], "barra": c["barra"],
                           "nota": c["nota"], "manual": c["manual"],
                           "desde": c["desde"]})
    return render_template("relatorios/cameras_pb.html", canais=canais, corte=CORTE_INTERNO,
                           pb_ultima=pb["pb_ultima"], pb_hora=pb["pb_hora"],
                           pb_na_janela=pb["pb_na_janela"], pb_canais=pb["pb_canais"],
                           now=now.strftime("%d/%m/%Y %H:%M"))


@bp.route("/pb_img/<int:dvr_id>/<int:canal>")
@login_required
def pb_img(dvr_id, canal):
    """Miniatura do canal P/B gravada pela rodada (instance/pb_amostras/atual)."""
    import os
    from ..pb_auto import PASTA_ATUAL
    arq = os.path.join(PASTA_ATUAL, "%d_ch%d.jpg" % (dvr_id, canal))
    if not os.path.isfile(arq):
        abort(404)
    resp = send_file(arq, mimetype="image/jpeg", max_age=0)
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp


@bp.route("/pb_ambiente/<int:dvr_id>/<int:canal>", methods=["POST"])
@csrf.exempt
@login_required
def pb_ambiente(dvr_id, canal):
    """Correcao manual do ambiente de um canal P/B. JSON {"ambiente":
    "interno" | "externo" | "auto"}. Vale nas proximas rodadas."""
    from flask import jsonify
    from ..pb_auto import definir_ambiente
    if not request.is_json:
        return jsonify({"ok": False, "error": "json esperado"}), 400
    valor = texto_limpo((request.get_json(silent=True) or {}).get("ambiente"))
    if valor not in ("interno", "externo", "auto"):
        return jsonify({"ok": False, "error": "ambiente invalido"}), 400
    db = get_db()
    if not definir_ambiente(db, dvr_id, canal, None if valor == "auto" else valor):
        return jsonify({"ok": False, "error": "canal nao encontrado"}), 404
    db.commit()
    logger.info("P/B: %s marcou dvr_id=%d canal %d como %s",
                getattr(current_user, "username", "?"), dvr_id, canal, valor)
    return jsonify({"ok": True})


@bp.route("/pb_rechecar", methods=["POST"])
@csrf.exempt
@login_required
def pb_rechecar():
    """Recaptura so os canais P/B do relatorio (depois da correcao em campo),
    sem esperar a rodada diaria. No modo worker vira comando do Hermes-Worker."""
    from flask import jsonify
    from .. import worker_estado as we
    from ..pb_auto import na_janela, rechecar_pb, PB_JANELA
    if not na_janela():
        return jsonify({"ok": False, "error": "so entre %dh e %dh (a noite o IR e normal)" % PB_JANELA})
    if we.estado("pb").get("em_andamento"):
        return jsonify({"ok": False, "error": "ja ha uma varredura P/B em andamento"})
    quem = getattr(current_user, "username", "?")
    if we.modo() == "worker":
        if not we.worker_vivo()[0]:
            return jsonify({"ok": False, "error": "Hermes-Worker parado"})
        we.enfileirar("pb_rechecar", quem)
    else:
        rechecar_pb()
    logger.info("P/B: %s pediu a recheckagem so dos P/B", quem)
    return jsonify({"ok": True})


@bp.route("/pb_status")
@login_required
def pb_status():
    """Estado da varredura P/B (o botao acompanha o progresso)."""
    from flask import jsonify
    from .. import worker_estado as we
    d = we.estado("pb")
    return jsonify({k: d.get(k) for k in ("em_andamento", "progresso", "total", "tipo",
                                           "ultima_rodada", "ultimo_erro")})


# ---------------------------------------------------------------------------
# Prioridade de atendimento / cameras inoperantes / zonas (Etapa 6 da auditoria)
# ---------------------------------------------------------------------------

# DVR sem leitura confiavel agora: fica fora da lista e dos indicadores
# (mesma regra de Equipamentos). Diagnostico mais velho que isto tambem.
from .equipamentos import STATUS_SEM_LEITURA_HD  # noqa: E402
PRIORIDADE_MAX_IDADE_DIAS = 7

_FILTRO_LEITURA = """
    d.ativo = 1
    AND COALESCE(m.status, '') NOT IN ({status})
    AND ds.verificado_em >= ?
""".format(status=",".join("'%s'" % s for s in sorted(STATUS_SEM_LEITURA_HD)))


def _n_lista(x):
    s = str(x or "").strip()
    return len([p for p in s.split(",") if p.strip()]) if s and s != "nan" else 0


def _pct_ok(ativos, sem_sinal):
    """Cameras com sinal / cameras em uso. Canal SEM CAMERA nao entra."""
    em_uso = (ativos or 0) + (sem_sinal or 0)
    return round((ativos or 0) / em_uso * 100, 1) if em_uso else 100.0


def dados_prioridade(con, now):
    """Lista de prioridade, cameras inoperantes, zonas, historico 72h e abertas."""
    limite = (now - timedelta(days=PRIORIDADE_MAX_IDADE_DIAS)).strftime("%Y-%m-%d %H:%M:%S")
    rows_int = []
    for r in con.execute("""
        SELECT d.codigo, d.nome_local, d.zona, d.bairro, d.ip,
               ds.cameras_sem_sinal, ds.canais_total, ds.canais_ativos,
               ds.canais_desconfig, ds.canais_intermitentes,
               ds.verificado_em, m.status
        FROM dvrs d
        JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        JOIN dvr_monitor m ON m.dvr_id = d.id
        WHERE """ + _FILTRO_LEITURA, (limite,)).fetchall():
        row = {k: ("" if r[k] is None else str(r[k])) for k in
               ("codigo", "nome_local", "zona", "bairro", "ip", "status", "canais_desconfig",
                "canais_intermitentes", "verificado_em")}
        for k in ("cameras_sem_sinal", "canais_total", "canais_ativos"):
            row[k] = int(r[k] or 0)
        row["canais_desconfig_n"] = _n_lista(r["canais_desconfig"])
        row["canais_interm_n"] = _n_lista(r["canais_intermitentes"])
        row["score_int"] = (row["cameras_sem_sinal"] * 3 + row["canais_desconfig_n"] * 2
                            + row["canais_interm_n"])
        if row["score_int"] > 0:
            rows_int.append(row)
    rows_int.sort(key=lambda r: r["score_int"], reverse=True)

    rows_cam = sorted((r for r in rows_int if r["cameras_sem_sinal"] > 0),
                      key=lambda r: r["cameras_sem_sinal"], reverse=True)
    for r in rows_cam:
        r["pct_ok"] = _pct_ok(r["canais_ativos"], r["cameras_sem_sinal"])

    # % ok da zona: todos os DVRs com leitura (nao so os com falha);
    # so lista zona que tem camera sem sinal.
    zona_rows = []
    for r in con.execute("""
        SELECT d.zona,
               SUM(COALESCE(ds.canais_ativos, 0))     AS canais_ok,
               SUM(COALESCE(ds.cameras_sem_sinal, 0)) AS total_sem_sinal,
               COUNT(DISTINCT CASE WHEN ds.cameras_sem_sinal > 0 THEN d.id END) AS dvrs_com_falha
        FROM dvr_diagnostico_struct ds
        JOIN dvrs d ON d.id = ds.dvr_id
        JOIN dvr_monitor m ON m.dvr_id = d.id
        WHERE d.zona != '' AND """ + _FILTRO_LEITURA + """
        GROUP BY d.zona
        HAVING total_sem_sinal > 0
        ORDER BY total_sem_sinal DESC
    """, (limite,)).fetchall():
        zona_rows.append({"zona": r["zona"],
                          "canais_ok": int(r["canais_ok"]),
                          "total_canais": int(r["canais_ok"]) + int(r["total_sem_sinal"]),
                          "total_sem_sinal": int(r["total_sem_sinal"]),
                          "dvrs_com_falha": int(r["dvrs_com_falha"]),
                          "pct_ok": _pct_ok(r["canais_ok"], r["total_sem_sinal"])})

    limite_hist = (now - timedelta(hours=72)).strftime("%Y-%m-%d %H:%M:%S")
    historico = [dict(r) for r in con.execute("""
        SELECT ch.codigo, d.nome_local, d.zona,
               ch.canal, ch.dt_inicio, ch.dt_fim,
               ch.duracao_horas, ch.status_atend
        FROM dvr_camera_hist ch
        JOIN dvrs d ON d.id = ch.dvr_id
        WHERE d.ativo = 1 AND ch.dt_fim IS NOT NULL AND ch.dt_fim >= ?
        ORDER BY ch.dt_fim DESC
        LIMIT 100
    """, (limite_hist,)).fetchall()]

    rank_aberto = []
    for r in con.execute("""
        SELECT ch.codigo, d.nome_local, d.zona, ch.canal, ch.dt_inicio
        FROM dvr_camera_hist ch
        JOIN dvrs d ON d.id = ch.dvr_id
        WHERE d.ativo = 1 AND ch.dt_fim IS NULL
        ORDER BY ch.dt_inicio ASC
        LIMIT 50
    """).fetchall():
        row = dict(r)
        try:
            di = datetime.strptime(row["dt_inicio"], "%Y-%m-%d %H:%M:%S")
            row["dias_aberto"] = (now - di).days
            row["horas_aberto"] = round((now - di).total_seconds() / 3600, 1)
        except Exception:
            row["dias_aberto"] = 0
            row["horas_aberto"] = 0
        rank_aberto.append(row)

    return {"rows_int": rows_int, "rows_cam": rows_cam, "zona_rows": zona_rows,
            "historico": historico, "rank_aberto": rank_aberto}


@bp.route("/cameras_gravacao")
@login_required
@_rota_segura
def cameras_gravacao():
    con = _conn()
    now = datetime.now()

    d = dados_prioridade(con, now)
    rows_int, zona_rows = d["rows_int"], d["zona_rows"]
    historico, rank_aberto = d["historico"], d["rank_aberto"]
    rows_cam = d["rows_cam"]

    # ── 6. KPIs ───────────────────────────────────────────────────────────
    kpi_dvrs_sem_sinal      = len(rows_cam)
    kpi_cameras_inop        = sum(r.get("cameras_sem_sinal", 0) for r in rows_cam)
    kpi_grav_comprometida   = sum(
        1 for r in rows_int
        if r.get("canais_desconfig_n", 0) > 0 or r.get("canais_interm_n", 0) > 0
    )
    kpi_zonas_afetadas      = len(zona_rows)
    kpi_ocorrencias_72h     = len(historico)

    # ── 7. Disponibilidade de gravacoes (dias retidos no HD) ─────────────
    grav = _dados_gravacao(con, now)

    # ── 7b. Cameras preto e branco (IR travado) ───────────────────────────
    pb = _dados_pb(con, now)

    # ── 8. Dados para modais de ranking (JS) ─────────────────────────────
    # rank_score  → rows_int já ordenado por score_int
    # rank_cam    → rows_cam já ordenado por cameras_sem_sinal
    # rank_zona   → zona_rows já ordenado por total_sem_sinal
    # rank_aberto → rank_aberto já ordenado por dt_inicio asc
    # rank_grav   → grav["rank_grav"] ordenado por dias asc

    con.close()
    return render_template("relatorios/cameras_gravacao.html",
        rows_int=rows_int,
        rows_cam=rows_cam,
        zona_rows=zona_rows,
        historico=historico,
        rank_aberto=rank_aberto,
        kpi_dvrs_sem_sinal=kpi_dvrs_sem_sinal,
        kpi_cameras_inop=kpi_cameras_inop,
        kpi_grav_comprometida=kpi_grav_comprometida,
        kpi_zonas_afetadas=kpi_zonas_afetadas,
        kpi_ocorrencias_72h=kpi_ocorrencias_72h,
        now=now.strftime("%d/%m/%Y %H:%M"),
        meta_dias=RETENCAO_META_DIAS,
        **grav,
        **pb,
    )
