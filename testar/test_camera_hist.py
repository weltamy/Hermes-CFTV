# -*- coding: utf-8 -*-
"""Cameras inoperantes (dvr_camera_hist) e gravacao (Relatorios > Cameras e Gravacao,
Etapa 2 da auditoria). Banco TEMPORARIO. Rodar da raiz: python testar/test_camera_hist.py"""
import os, sqlite3, sys, tempfile
from datetime import datetime, timedelta
TMP = tempfile.mkdtemp(prefix="hermes_cam_")
os.environ["HERMES_DB_PATH"] = os.path.join(TMP, "dvrs.db")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())

from flask import Flask
from app.database import conectar, DB_PATH, init_db
from app import diagnostico as D

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:62s} {info}")
    if not cond: falhas.append(nome)

ok(DB_PATH.startswith(TMP), "banco do teste e temporario", DB_PATH)
with Flask(__name__).app_context():
    init_db()

T0 = datetime(2026, 12, 1, 8, 0, 0)
FMT = "%Y-%m-%d %H:%M:%S"
def hora(h): return (T0 + timedelta(hours=h)).strftime(FMT)

def ciclo(dvr_id, h, lista, ativos=None, total=8, com_lista=True):
    r = {"cameras_sem_sinal": len(lista), "erro_coleta": "",
         "canais_ativos": (total - len(lista)) if ativos is None else ativos,
         "_secoes_ok": {"cameras"}}
    if com_lista:
        r["canais_sem_sinal_lista"] = sorted(lista)
    con = conectar(); con.row_factory = sqlite3.Row
    D._atualizar_camera_hist(con, dvr_id, f"T{dvr_id}", r, hora(h))
    con.commit(); con.close()

def abertos(dvr_id):
    con = conectar()
    r = con.execute("SELECT canal, dt_inicio FROM dvr_camera_hist WHERE dvr_id=? AND dt_fim IS NULL "
                    "ORDER BY canal", (dvr_id,)).fetchall()
    con.close()
    return r

def total(dvr_id):
    con = conectar()
    n = con.execute("SELECT COUNT(*) FROM dvr_camera_hist WHERE dvr_id=?", (dvr_id,)).fetchone()[0]
    con.close()
    return n

print("\n== por canal ==")
ciclo(1, 0, [3, 5])
ok([c for c, _ in abertos(1)] == [3, 5], "abre 1 registro por canal, com o numero", abertos(1))
ciclo(1, 2, [5])
ok([c for c, _ in abertos(1)] == [5], "cam 3 voltou: fecha so a 3 (antes ficava aberta)", abertos(1))
ciclo(1, 4, [2])
ok([c for c, _ in abertos(1)] == [2], "cam 5 voltou e cam 2 caiu (mesma contagem): troca registrada", abertos(1))

print("\n== camera que oscila ==")
ciclo(1, 6, [])
n_antes = total(1)
ciclo(1, 8, [2])
ok(total(1) == n_antes and abertos(1) == [(2, hora(4))],
   "cai de novo < 6 h depois: reabre o mesmo episodio", (total(1), abertos(1)))
ciclo(1, 10, []); ciclo(1, 20, [2])
ok(total(1) == n_antes + 1, "cai de novo > 6 h depois: episodio novo", total(1))

print("\n== todas as cameras sem sinal (canais_ativos=0) ==")
ciclo(2, 0, [1, 2, 3, 4], total=4)
ok([c for c, _ in abertos(2)] == [1, 2, 3, 4], "registra mesmo com 0 cameras com sinal (antes congelava)", abertos(2))
ciclo(2, 2, [], ativos=0, total=4)
ok(len(abertos(2)) == 4, "leitura vazia (0 ativas, 0 sem sinal) nao fecha nada", abertos(2))
ciclo(2, 4, [], total=4)
ok(abertos(2) == [], "todas voltaram: fecha", abertos(2))

print("\n== migracao dos registros antigos canal=0 ==")
con = conectar()
for h in (-48, -24, -24):
    con.execute("INSERT INTO dvr_camera_hist (dvr_id, codigo, canal, dt_inicio, status_atend) "
                "VALUES (3, 'T3', 0, ?, 'pendente')", (hora(h),))
con.commit(); con.close()
ciclo(3, 0, [7])
ab = abertos(3)
ok(ab == [(7, hora(-48))], "canal=0 vira canal real e mantem o inicio mais antigo", ab)
con = conectar()
sobra = con.execute("SELECT COUNT(*) FROM dvr_camera_hist WHERE dvr_id=3 AND canal=0 AND dt_fim IS NULL").fetchone()[0]
con.close()
ok(sobra == 0, "canal=0 que sobrou (camera ja voltou) e fechado", sobra)

print("\n== ONVIF (sem lista de canais): contagem ==")
ciclo(4, 0, [1, 2, 3], com_lista=False)
ok(len(abertos(4)) == 3, "abre pela contagem")
ciclo(4, 2, [1], com_lista=False)
ok(len(abertos(4)) == 1, "contagem caiu de 3 para 1: fecha 2 (antes ficavam abertos)", len(abertos(4)))

print("\n== gravacao: tendencia e KPIs (_dados_gravacao) ==")
from app.relatorios import cameras as C
agora = datetime.now()
def dia(n): return (agora - timedelta(days=n)).strftime("%Y-%m-%d")
def ts(n): return (agora - timedelta(days=n)).strftime(FMT)
con = conectar()
for i, (antes, hoje, ver, ev) in enumerate([
        (60, 58, ts(0), ""),        # 10: caiu 2 dias = ruido
        (60, 40, ts(0), ""),        # 11: caiu 20 = queda real
        (80, 5,  ts(0), "trocado"), # 12: HD trocado
        (60, 60, ts(20), ""),       # 13: medicao velha
], start=10):
    con.execute("INSERT INTO dvrs (id, codigo, ip, canais, tipo_stream, nome_local, zona) "
                "VALUES (?, ?, '10.0.0.1', 4, 'main', 'x', 'Z')", (i, f"D{i}"))
    con.execute("INSERT INTO dvr_diagnostico_struct (dvr_id, codigo, dias_gravacao, dias_gravacao_min, "
                "gravacao_classe, gravacao_verificado_em, hd_evento) VALUES (?, ?, ?, ?, 'CONFORME', ?, ?)",
                (i, f"D{i}", hoje, hoje, ver, ev))
    con.execute("INSERT INTO dvr_retencao_hist (dvr_id, codigo, dia, dias_gravacao) VALUES (?, ?, ?, ?)",
                (i, f"D{i}", dia(20), antes))
con.commit()
con.row_factory = sqlite3.Row
g = C._dados_gravacao(con, agora)
con.close()
trend = {r["codigo"]: r for r in g["grav_trend"]}
ok("D10" not in trend, "queda de 2 dias nao entra na tendencia (ruido)", list(trend))
ok("D11" in trend, "queda de 20 dias entra")
ok("D12" in trend and trend["D12"].get("hd_trocado"), "HD trocado entra marcado", trend.get("D12"))
ok(g["grav_resumo"]["medidos"] == 3, "KPI ignora medicao com mais de 7 dias", g["grav_resumo"]["medidos"])
ok(any(r["codigo"] == "D13" for r in g["grav_rows"]), "medicao velha continua na tabela")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
