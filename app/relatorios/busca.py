# -*- coding: utf-8 -*-
"""
relatorios/busca.py -- /relatorios/busca

Varios clientes, zonas e situacoes de uma vez (Etapa 8 da auditoria, 10/12/2026).
O servidor manda 1 linha por DVR; a pagina filtra e desenha as abas (Comparativo,
Por zona, Mapa de calor, Lista). O Excel (/relatorios/exportar/busca) usa as
mesmas funcoes daqui: dados_busca -> selecao_inicial -> filtrar.

Regra de camera (igual a Cameras e Gravacao / Equipamentos): so conta camera de DVR
fora de STATUS_OFFLINE com diagnostico de ate BUSCA_MAX_IDADE_DIAS; o resto e
"offline" ou "sem leitura". "ERRO DE HD" conta como online.
"""
from datetime import datetime, timedelta
from flask import render_template, request
from flask_login import login_required

from ..monitor import STATUS_OFFLINE
from ..utils import texto_limpo
from .comum import bp, _conn, _rota_segura

BUSCA_MAX_IDADE_DIAS = 7
SEM_CLIENTE = "(sem cliente)"
SITUACOES = ("online", "offline", "semleitura")
ABAS = ("comparativo", "zona", "mapa", "lista")


def _situacao(status, verificado_em, ativas, limite):
    if status in STATUS_OFFLINE:
        return "offline"
    if not verificado_em or verificado_em < limite or ativas is None:
        return "semleitura"
    return "online"


def dados_busca(con, now):
    """1 linha por DVR ativo: codigo, local, zona, cliente, status, sit, a (com sinal), s (sem sinal)."""
    limite = (now - timedelta(days=BUSCA_MAX_IDADE_DIAS)).strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for r in con.execute("""
        SELECT d.codigo, d.nome_local, d.zona, d.cliente,
               COALESCE(m.status, '')        AS status,
               ds.canais_ativos, ds.cameras_sem_sinal,
               COALESCE(ds.verificado_em, '') AS verificado_em
        FROM dvrs d
        LEFT JOIN dvr_monitor m             ON m.dvr_id  = d.id
        LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        WHERE d.ativo = 1
        ORDER BY d.codigo
    """).fetchall():
        sit = _situacao(r["status"], r["verificado_em"], r["canais_ativos"], limite)
        conta = sit == "online"
        rows.append({
            "codigo": r["codigo"] or "",
            "local": r["nome_local"] or "",
            "zona": r["zona"] or "",
            "cliente": (r["cliente"] or "").strip() or SEM_CLIENTE,
            "status": r["status"],
            "sit": sit,
            "a": int(r["canais_ativos"] or 0) if conta else 0,
            "s": int(r["cameras_sem_sinal"] or 0) if conta else 0,
            "verificado": r["verificado_em"][:16],
        })
    return rows


def _pct(a, s):
    return round(a / (a + s) * 100, 1) if (a + s) else None


def agregar(rows):
    t = {"n": len(rows), "on": 0, "off": 0, "sl": 0, "a": 0, "s": 0}
    for r in rows:
        t[{"online": "on", "offline": "off"}.get(r["sit"], "sl")] += 1
        t["a"] += r["a"]
        t["s"] += r["s"]
    t["pct"] = _pct(t["a"], t["s"])
    return t


def filtrar(rows, sel):
    """Lista vazia = sem filtro naquele campo."""
    cl, zo, si = set(sel.get("clientes") or ()), set(sel.get("zonas") or ()), set(sel.get("sits") or ())
    tx = (sel.get("texto") or "").strip().upper()
    return [r for r in rows
            if (not cl or r["cliente"] in cl) and (not zo or r["zona"] in zo)
            and (not si or r["sit"] in si)
            and (not tx or tx in r["codigo"].upper() or tx in r["local"].upper())]


def selecao_inicial(args, rows):
    """Selecao a partir da URL: ?cliente=A&cliente=B&zona=..&sit=..&texto=..&aba=..
    Mantem os links antigos ?q=..&tipo=auto|cliente|codigo."""
    clientes = sorted({r["cliente"] for r in rows})
    zonas = sorted({r["zona"] for r in rows if r["zona"]})
    sel = {
        "clientes": sorted(set(args.getlist("cliente")) & set(clientes)),
        "zonas": sorted(set(args.getlist("zona")) & set(zonas)),
        "sits": [s for s in SITUACOES if s in args.getlist("sit")],
        "texto": texto_limpo(args.get("texto", ""))[:60],
        "aba": args.get("aba") if args.get("aba") in ABAS else "comparativo",
    }
    q = texto_limpo(args.get("q", "")).strip()[:60]
    if not q:
        return sel
    tipo = args.get("tipo", "auto")
    qu = q.upper()
    if tipo != "codigo":
        exato = [c for c in clientes if c.upper() == qu]
        parcial = [c for c in clientes if qu in c.upper()]
        zona = [z for z in zonas if z.upper() == qu]
        if exato or (tipo == "cliente" and parcial):
            sel["clientes"] = exato or parcial
            return sel
        if tipo == "auto" and zona:
            sel["zonas"] = zona
            return sel
        if tipo == "auto" and parcial:
            sel["clientes"] = parcial
            return sel
    sel["texto"], sel["aba"] = q, "lista"
    return sel


@bp.route("/busca")
@login_required
@_rota_segura
def busca():
    con = _conn()
    now = datetime.now()
    try:
        rows = dados_busca(con, now)
    finally:
        con.close()
    return render_template("relatorios/busca.html",
        rows=rows,
        sel=selecao_inicial(request.args, rows),
        clientes=sorted({r["cliente"] for r in rows}),
        zonas=sorted({r["zona"] for r in rows if r["zona"]}),
        max_idade=BUSCA_MAX_IDADE_DIAS,
        now=now.strftime("%d/%m/%Y %H:%M"),
    )
