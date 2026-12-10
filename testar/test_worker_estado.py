# -*- coding: utf-8 -*-
"""Fase 4 -- estado e comandos painel <-> Hermes-Worker, num banco TEMPORARIO
(nao toca o instance/dvrs.db). Rodar da raiz: python testar/test_worker_estado.py"""
import json, os, sqlite3, sys, tempfile, time
from datetime import datetime, timedelta
TMP = tempfile.mkdtemp(prefix="hermes_t4_")
os.environ["HERMES_DB_PATH"] = os.path.join(TMP, "dvrs.db")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())

from app import worker_estado as W
from app.database import conectar, DB_PATH

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:58s} {info}")
    if not cond: falhas.append(nome)

ok(DB_PATH.startswith(TMP), "banco do teste e temporario", DB_PATH)
con = conectar(); W.garantir_tabelas(con); W.garantir_tabelas(con); con.commit(); con.close()
ok(True, "garantir_tabelas idempotente")

print("\n== modo ==")
os.environ.pop("HERMES_THREADS", None); ok(W.modo() == "painel", "padrao = painel (nada muda sem configurar)")
os.environ["HERMES_THREADS"] = " Worker "; ok(W.modo() == "worker", "HERMES_THREADS=worker (espaco/maiuscula)")
os.environ["HERMES_THREADS"] = "xyz"; ok(W.modo() == "painel", "valor estranho cai em painel")

print("\n== estado no modo painel (memoria) ==")
os.environ["HERMES_THREADS"] = "painel"
from app import monitor as M
M._monitor_status.update(em_andamento=True, progresso=7, total=10)
e = W.estado("monitor")
ok(e["fonte"] == "painel" and e["em_andamento"] is True and e["progresso"] == 7, "le o _monitor_status em memoria")
ok(set(W.estado(r)["fonte"] for r in W.ROTINAS) == {"painel"}, "as 4 rotinas respondem")

print("\n== publicar (worker) e ler (painel em modo worker) ==")
W.publicar("2026-10-29 15:00:00")
os.environ["HERMES_THREADS"] = "worker"
e = W.estado("monitor")
ok(e["fonte"] == "worker" and e["progresso"] == 7 and e["total"] == 10, "estado vem da tabela worker_status")
vivo, idade, hb = W.worker_vivo()
ok(vivo and idade is not None and idade <= 5 and hb.get("pid") == os.getpid(), "heartbeat recente = worker vivo", f"idade={idade}")
ok(W.estado("diagnostico")["fonte"] == "worker", "diagnostico tambem")
# heartbeat velho -> parado
con = conectar()
velho = (datetime.now() - timedelta(seconds=W.WORKER_MORTO_SEG + 30)).strftime("%Y-%m-%d %H:%M:%S")
con.execute("UPDATE worker_status SET atualizado_em=? WHERE rotina='worker'", (velho,)); con.commit(); con.close()
ok(W.worker_vivo()[0] is False, "heartbeat > 120 s = worker parado")
ok(W.estado("monitor")["thread_alive"] is False, "thread_alive falso com worker parado")

print("\n== comandos ==")
i1 = W.enfileirar("monitor_rodar", "operador1"); i2 = W.enfileirar("monitor_rodar", "outro")
ok(i1 == i2, "mesmo comando pendente nao duplica")
i3 = W.enfileirar("diagnostico_forcar", "operador1")
ok(i3 != i1, "outro tipo entra na fila")
try:
    W.enfileirar("apagar_tudo"); ok(False, "tipo desconhecido recusado")
except ValueError:
    ok(True, "tipo desconhecido recusado")
executados = []
W._executar = lambda tipo: executados.append(tipo) or "iniciado"      # nao dispara rodada de verdade
n = W.processar_comandos()
ok(n == 2 and executados == ["monitor_rodar", "diagnostico_forcar"], "worker executa na ordem de chegada", str(executados))
con = conectar(); con.row_factory = sqlite3.Row
rows = con.execute("SELECT * FROM worker_comandos ORDER BY id").fetchall(); con.close()
ok(all(r["feito_em"] and r["resultado"] == "iniciado" for r in rows), "marca feito_em e resultado")
ok(rows[0]["criado_por"] == "operador1", "guarda quem pediu")
ok(W.processar_comandos() == 0, "nada pendente na 2a passada")
ok(W.enfileirar("monitor_rodar") != i1, "depois de feito, pode pedir de novo")

print("\n" + "=" * 62)
print("  TODOS OS TESTES PASSARAM" if not falhas else f"  {len(falhas)} FALHA(S): {falhas}")
print("=" * 62)
sys.exit(1 if falhas else 0)
