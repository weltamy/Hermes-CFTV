# -*- coding: utf-8 -*-
"""Ranking "troca de HD" (Relatorios > Disponibilidade): uma troca conta UMA vez,
mesmo com o evento mantido por 7 dias em dvr_diagnostico_struct.
Banco TEMPORARIO. Rodar da raiz: python testar/test_hd_troca_ranking.py"""
import os, sqlite3, sys, tempfile
TMP = tempfile.mkdtemp(prefix="hermes_hd_")
os.environ["HERMES_DB_PATH"] = os.path.join(TMP, "dvrs.db")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())

from app.database import conectar, DB_PATH, init_db
from app import diagnostico as D

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:58s} {info}")
    if not cond: falhas.append(nome)

ok(DB_PATH.startswith(TMP), "banco do teste e temporario", DB_PATH)
from flask import Flask
with Flask(__name__).app_context():
    init_db()


def ciclo(quando, cap, livre):
    r = {
        "dvr_id": 1, "codigo": "T1", "verificado_em": quando,
        "canais_total": 4, "canais_ativos": 0, "canais_ignorados": 0,
        "cameras_sem_sinal": 0, "gravando_hoje": 0, "gravando_3dias": 0,
        "canais_desconfig": 0, "canais_intermitentes": 0,
        "hd_capacidade_gb": cap, "hd_livre_gb": livre, "hd_uso_pct": 0.0,
        "hd_status": "ok", "firmware": "", "build_fw": "", "serial": "",
        "erro_coleta": "", "hd_evento": "", "hd_evento_em": "", "hd_cap_anterior": 0.0,
        "_secoes_ok": {"cameras", "gravacao", "hd"},
    }
    D._salvar_diagnostico(r)


def contagem():
    con = conectar(); con.row_factory = sqlite3.Row
    row = con.execute("SELECT hd_troca_count, ultima_hd_troca_em FROM dvr_ranking_eventos"
                      " WHERE dvr_id=1").fetchone()
    ev = con.execute("SELECT hd_evento, hd_evento_em FROM dvr_diagnostico_struct"
                     " WHERE dvr_id=1").fetchone()
    con.close()
    return (row["hd_troca_count"] if row else 0), (row["ultima_hd_troca_em"] if row else ""), ev


print("\n== uma troca de HD, varios ciclos ==")
ciclo("2026-12-01 08:00:00", 931.5, 0.0)            # base: disco cheio
n, _, _ = contagem(); ok(n == 0, "primeira coleta nao conta troca", n)

ciclo("2026-12-01 10:00:00", 1863.0, 1840.0)        # disco novo maior
n, em, ev = contagem()
ok(ev["hd_evento"] == "trocado", "evento 'trocado' detectado", ev["hd_evento"])
ok(n == 1, "troca conta 1", n)

for h in ("12", "14", "16"):                         # ciclos seguintes, evento mantido
    ciclo(f"2026-12-01 {h}:00:00", 1863.0, 1838.0)
n, em, ev = contagem()
ok(ev["hd_evento"] == "trocado", "evento continua visivel na janela de 7 dias", ev["hd_evento"])
ok(n == 1, "ciclos seguintes NAO somam de novo", n)
ok(em == "2026-12-01 10:00:00", "ultima_hd_troca_em = momento da troca", em)

print("\n== segunda troca, depois da janela ==")
ciclo("2026-12-09 08:00:00", 1863.0, 1700.0)        # evento expira
ciclo("2026-12-09 10:00:00", 3726.0, 3700.0)        # nova troca
n, em, _ = contagem()
ok(n == 2, "nova troca conta de novo", n)

print("\n== capacidade mudou: troca ou HD sumiu? (_detectar_evento_hd) ==")
def evento(cap_ant, cap_now, livre_now, status_ant="ok", status_now="ok", livre_confiavel=True):
    ant = {"hd_status": status_ant, "hd_capacidade_gb": cap_ant, "hd_livre_gb": 0.0,
           "hd_evento": "", "hd_evento_em": ""}
    r = {"verificado_em": "2026-12-09 10:00:00", "hd_status": status_now,
         "hd_capacidade_gb": cap_now, "hd_livre_gb": livre_now}
    if not livre_confiavel:
        r["hd_livre_confiavel"] = False
    return D._detectar_evento_hd(ant, r)[0]

ok(evento(1863, 931.5, 0.0) == "", "2 HDs -> 1 (cheio): HD sumiu, nao troca (469)")
ok(evento(931.5, 1863, 0.0) == "", "HD cheio voltou: nao troca")
ok(evento(1863, 931.5, 900.0) == "trocado", "disco menor e vazio: troca (147 - A)")
ok(evento(931.5, 1863, 1840.0) == "trocado", "disco maior e vazio: troca")
ok(evento(931.5, 1863, 0.0, livre_confiavel=False) == "trocado",
   "INPEX (livre sempre 0): troca so pela capacidade")
ok(evento(1863, 931.5, 0.0, status_ant="erro") == "recuperado",
   "erro -> ok com 1 HD a menos e cheio: recuperado, nao troca")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
