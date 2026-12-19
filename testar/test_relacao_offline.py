# -*- coding: utf-8 -*-
"""Relacao offline e falha de grupo (Relatorios > Disponibilidade, Etapa 1 da auditoria).
Banco TEMPORARIO. Rodar da raiz: python testar/test_relacao_offline.py"""
import os, sqlite3, sys, tempfile
from datetime import datetime, timedelta
TMP = tempfile.mkdtemp(prefix="hermes_rel_")
os.environ["HERMES_DB_PATH"] = os.path.join(TMP, "dvrs.db")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())

from flask import Flask
from app.database import conectar, DB_PATH, init_db
from app import monitor as M

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:62s} {info}")
    if not cond: falhas.append(nome)

ok(DB_PATH.startswith(TMP), "banco do teste e temporario", DB_PATH)
with Flask(__name__).app_context():
    init_db()
con = conectar()
con.execute("INSERT INTO dvrs (id, codigo, ip, canais, tipo_stream, nome_local) "
            "VALUES (1, 'T1', '10.0.0.1', 4, 'main', 'Escola')")
con.commit(); con.close()

FMT = "%Y-%m-%d %H:%M:%S"
def ciclo(status, offline_desde=""):
    M._salvar_resultado_monitor({
        "dvr_id": 1, "codigo": "T1", "status": status, "detalhe_hd": "",
        "detalhe_datetime": "", "detalhe_grav": "", "senha_ok": "",
        "verificado_em": datetime.now().strftime(FMT),
        "offline_desde": offline_desde, "hd_erro_desde": "",
    })

def relacao():
    con = conectar(); con.row_factory = sqlite3.Row
    r = con.execute("SELECT * FROM dvr_offline_relacao WHERE dvr_id=1").fetchone()
    con.close()
    return r

def set_monitor_offline_desde(v):
    con = conectar()
    con.execute("UPDATE dvr_monitor SET offline_desde=? WHERE dvr_id=1", (v,))
    con.commit(); con.close()

print("\n== episodio 1 ==")
ep1 = (datetime.now() - timedelta(days=60)).strftime(FMT)
ciclo("ONLINE"); set_monitor_offline_desde("")
ciclo("OFFLINE"); set_monitor_offline_desde(ep1); ciclo("OFFLINE")
r = relacao()
ok(r is not None and r["fechado"] == 0 and r["offline_desde"] == ep1, "abre com a data do episodio", r and r["offline_desde"])
con = conectar()
con.execute("UPDATE dvr_offline_relacao SET observacao='SEM ENERGIA', tipo_falha='energia', "
            "falha_grupo_id=7 WHERE dvr_id=1")
con.commit(); con.close()
ciclo("ONLINE")
ok(relacao()["fechado"] == 2, "DVR voltou: relacao fechada")

print("\n== episodio 2 (mesmo DVR cai de novo) ==")
ep2 = (datetime.now() - timedelta(hours=30)).strftime(FMT)
ciclo("OFFLINE"); set_monitor_offline_desde(ep2); ciclo("OFFLINE")
r = relacao()
ok(r["fechado"] == 0, "reabre")
ok(r["offline_desde"] == ep2, "data do episodio NOVO (nao a de 60 dias atras)", r["offline_desde"])
ok((r["observacao"] or "") == "", "observacao do episodio antigo limpa", r["observacao"])
ok((r["tipo_falha"] or "") == "" and r["falha_grupo_id"] is None,
   "tipo_falha / falha_grupo do episodio antigo limpos", (r["tipo_falha"], r["falha_grupo_id"]))

print("\n== mesmo episodio: data editada a mao e preservada ==")
manual = (datetime.now() - timedelta(days=3)).strftime(FMT)
con = conectar()
con.execute("UPDATE dvr_offline_relacao SET offline_desde=?, observacao='poste caiu' WHERE dvr_id=1", (manual,))
con.commit(); con.close()
ciclo("OFFLINE")
r = relacao()
ok(r["offline_desde"] == manual and r["observacao"] == "poste caiu",
   "episodio em curso mantem edicao manual", (r["offline_desde"], r["observacao"]))

print("\n== falha de grupo: abre em 40%, so fecha abaixo de 30% ==")
acao = getattr(M, "_acao_falha_grupo", None)
ok(acao is not None, "existe _acao_falha_grupo")
if acao:
    ok(acao(0.40, ativo=False) == "abrir", "40% sem evento: abre")
    ok(acao(0.35, ativo=False) is None, "35% sem evento: nada")
    ok(acao(0.35, ativo=True) == "manter", "35% com evento: mantem (antes fechava)")
    ok(acao(0.30, ativo=True) == "manter", "30% com evento: mantem")
    ok(acao(0.29, ativo=True) == "fechar", "29% com evento: fecha")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
