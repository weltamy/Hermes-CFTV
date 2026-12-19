# -*- coding: utf-8 -*-
"""Prioridade de atendimento / % ok / zonas de Relatorios > Cameras e Gravacao
(Etapa 6 da auditoria). Banco SQLite em memoria, sem rede.
Rodar da raiz: python testar/test_cameras_prioridade.py"""
import os, sys, sqlite3
from datetime import datetime
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())

from app.relatorios.cameras import dados_prioridade

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:62s} {info}")
    if not cond: falhas.append(nome)

AGORA = datetime(2026, 12, 10, 12, 0, 0)
RECENTE = "2026-12-10 10:00:00"
VELHO = "2026-07-01 10:00:00"

con = sqlite3.connect(":memory:")
con.row_factory = sqlite3.Row
con.executescript("""
CREATE TABLE dvrs (id INTEGER PRIMARY KEY, codigo TEXT, nome_local TEXT, zona TEXT, ativo INTEGER, bairro TEXT, ip TEXT);
CREATE TABLE dvr_monitor (dvr_id INTEGER, status TEXT);
CREATE TABLE dvr_diagnostico_struct (dvr_id INTEGER, cameras_sem_sinal INTEGER, canais_total INTEGER,
    canais_ativos INTEGER, canais_desconfig TEXT, canais_intermitentes TEXT, verificado_em TEXT);
CREATE TABLE dvr_camera_hist (id INTEGER PRIMARY KEY, dvr_id INTEGER, codigo TEXT, canal INTEGER,
    dt_inicio TEXT, dt_fim TEXT, duracao_horas REAL, status_atend TEXT);
""")
# id, codigo, zona, ativo, status, sem_sinal, total, ativos, desconfig, verificado
DVRS = [
    (1, "A", "LESTE", 1, "ONLINE",  2, 8, 2, "",  RECENTE),  # 4 em uso (5-8 SEM CAMERA), 2 sem sinal
    (2, "B", "LESTE", 1, "ONLINE",  0, 8, 8, "",  RECENTE),  # zona inteira conta
    (3, "C", "LESTE", 1, "OFFLINE", 3, 8, 5, "",  RECENTE),  # offline: fora
    (4, "D", "LESTE", 1, "ONLINE",  4, 8, 4, "",  VELHO),    # diagnostico velho: fora
    (5, "E", "NORTE", 1, "ONLINE",  0, 8, 8, "",  RECENTE),  # zona sem falha: fora da lista
    (6, "F", "SUL",   0, "ONLINE",  2, 8, 6, "",  RECENTE),  # inativo
    (7, "G", "SUL",   1, "DESCONFIGURADO", 0, 8, 8, "1,2", RECENTE),  # desconfig: fora
]
for i, cod, zona, ativo, st, ss, tot, at, dc, ver in DVRS:
    con.execute("INSERT INTO dvrs (id,codigo,nome_local,zona,ativo) VALUES (?,?,?,?,?)", (i, cod, "Local " + cod, zona, ativo))
    con.execute("INSERT INTO dvr_monitor VALUES (?,?)", (i, st))
    con.execute("INSERT INTO dvr_diagnostico_struct VALUES (?,?,?,?,?,?,?)", (i, ss, tot, at, dc, "", ver))
con.execute("INSERT INTO dvr_camera_hist (dvr_id,codigo,canal,dt_inicio,dt_fim) VALUES (1,'A',3,'2026-12-01 10:00:00',NULL)")
con.execute("INSERT INTO dvr_camera_hist (dvr_id,codigo,canal,dt_inicio,dt_fim) VALUES (6,'F',1,'2026-11-01 10:00:00',NULL)")
con.execute("INSERT INTO dvr_camera_hist (dvr_id,codigo,canal,dt_inicio,dt_fim,duracao_horas) VALUES (1,'A',4,'2026-12-09 10:00:00','2026-12-09 20:00:00',10)")
con.execute("INSERT INTO dvr_camera_hist (dvr_id,codigo,canal,dt_inicio,dt_fim,duracao_horas) VALUES (6,'F',2,'2026-12-09 10:00:00','2026-12-09 20:00:00',10)")

d = dados_prioridade(con, AGORA)
cods = [r["codigo"] for r in d["rows_int"]]

print("\n== lista de prioridade ==")
ok(cods == ["A"], "so DVR online com diagnostico recente e ativo", str(cods))
ok("C" not in cods, "DVR offline fora da lista")
ok("D" not in cods, "diagnostico de julho fora da lista")
ok("G" not in cods, "DVR desconfigurado fora da lista")

print("\n== % ok por DVR ==")
a = d["rows_cam"][0]
ok(a["pct_ok"] == 50.0, "4 cameras em uso, 2 sem sinal = 50% (SEM CAMERA nao conta)", str(a["pct_ok"]))

print("\n== zonas ==")
z = {r["zona"]: r for r in d["zona_rows"]}
ok(list(z) == ["LESTE"], "so zona com falha aparece", str(list(z)))
ok(z["LESTE"]["pct_ok"] == round(10 / 12 * 100, 1), "LESTE: A(2 de 4) + B(8 de 8) = 83.3%", str(z["LESTE"]["pct_ok"]))
ok(z["LESTE"]["dvrs_com_falha"] == 1 and z["LESTE"]["total_sem_sinal"] == 2, "LESTE: 1 DVR, 2 cameras")

print("\n== historico e abertas ==")
ok([r["codigo"] for r in d["rank_aberto"]] == ["A"], "aberta de DVR inativo fora", str([r["codigo"] for r in d["rank_aberto"]]))
ok([r["codigo"] for r in d["historico"]] == ["A"], "72h de DVR inativo fora", str([r["codigo"] for r in d["historico"]]))

print("\n== pagina legada removida ==")
here = os.path.join(os.path.dirname(__file__), "..")
ok(not os.path.exists(os.path.join(here, "app", "relatorios", "interferencia.py")), "interferencia.py removido")
from app.relatorios import exportar
ok(not hasattr(exportar, "gerar_interferencia"), "gerar_interferencia removido")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
