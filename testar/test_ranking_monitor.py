# -*- coding: utf-8 -*-
"""Rankings do monitor (Relatorios > Disponibilidade): DESCONFIGURADO e data/hora.
Banco TEMPORARIO. Rodar da raiz: python testar/test_ranking_monitor.py"""
import os, sqlite3, sys, tempfile
TMP = tempfile.mkdtemp(prefix="hermes_rk_")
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
for i in (1, 2, 3):
    con.execute("INSERT INTO dvr_diagnostico_struct (dvr_id, codigo) VALUES (?, ?)", (i, f"T{i}"))
con.commit(); con.close()

_min = [0]
def ciclo(dvr_id, status, detalhe_dt="ok (diff=3s)"):
    _min[0] += 15
    h, m = divmod(_min[0], 60)
    M._salvar_resultado_monitor({
        "dvr_id": dvr_id, "codigo": f"T{dvr_id}", "status": status,
        "detalhe_hd": "ok", "detalhe_datetime": detalhe_dt,
        "detalhe_grav": "sem gravacao 3 dias: Cam 1" if "DESCONF" in status else "ok",
        "senha_ok": "x", "verificado_em": f"2026-12-09 {8 + h:02d}:{m:02d}:00",
        "offline_desde": "", "hd_erro_desde": "",
    })

def rank(dvr_id, col):
    con = conectar()
    r = con.execute(f"SELECT {col} FROM dvr_ranking_eventos WHERE dvr_id=?", (dvr_id,)).fetchone()
    con.close()
    return r[0] if r else 0

def vivo_ok_em(dvr_id):
    con = conectar()
    try:
        r = con.execute("SELECT grav_vivo_ok_em FROM dvr_monitor WHERE dvr_id=?", (dvr_id,)).fetchone()
    except sqlite3.OperationalError:
        r = None
    con.close()
    return r[0] if r else None

print("\n== DESCONFIGURADO oscilando (diagnostico velho x checagem ao vivo) ==")
for _ in range(4):
    ciclo(1, "ONLINE"); ciclo(1, "DESCONFIGURADO")
ciclo(1, "ONLINE")
ok(rank(1, "desconfigurado_count") == 0, "1 ciclo desconfig e volta: nao conta (nao confirmado)",
   rank(1, "desconfigurado_count"))
ok(bool(vivo_ok_em(1)), "checagem ao vivo que liberou fica registrada", vivo_ok_em(1))

print("\n== DESCONFIGURADO confirmado ==")
ciclo(2, "ONLINE")
for _ in range(3):
    ciclo(2, "DESCONFIGURADO")
ciclo(2, "ONLINE")
ok(rank(2, "desconfigurado_count") == 1, "desconfig por 3 ciclos e resolvido: conta 1",
   rank(2, "desconfigurado_count"))
ciclo(2, "ONLINE")
ok(rank(2, "desconfigurado_count") == 1, "seguir ONLINE nao soma", rank(2, "desconfigurado_count"))

print("\n== diagnostico da rodada x checagem ao vivo ==")
_diag = getattr(M, "_diag_da_rodada", None)
ok(_diag is not None, "existe _diag_da_rodada")
if _diag:
    d = _diag("2026-12-09 08:00:00", "1", "", "2026-12-09 09:00:00")
    ok(d is None, "diagnostico anterior a liberacao ao vivo: ignorado", d)
    d = _diag("2026-12-09 10:00:00", "1", "", "2026-12-09 09:00:00")
    ok(d == ("2026-12-09 10:00:00", "1", ""), "diagnostico novo depois da liberacao: vale", d)
    d = _diag("2026-12-09 10:00:00", "", "", "")
    ok(d == ("2026-12-09 10:00:00", "", ""), "sem liberacao registrada: vale", d)

print("\n== data/hora: leitura que falhou nao zera o erro ==")
ciclo(3, "ERRO DE DATA/HORA", "diferenca de 33min (limite: 3min)")
ciclo(3, "ONLINE", "")
ciclo(3, "ERRO DE DATA/HORA", "diferenca de 33min (limite: 3min)")
ciclo(3, "ONLINE", "erro ao ler data/hora: Timeout")
ciclo(3, "ERRO DE DATA/HORA", "diferenca de 34min (limite: 3min)")
ok(rank(3, "data_hora_count") == 1, "erro / sem leitura / erro: conta 1", rank(3, "data_hora_count"))
ciclo(3, "ONLINE", "ok (diff=2s)")
ciclo(3, "ERRO DE DATA/HORA", "diferenca de 20min (limite: 3min)")
ok(rank(3, "data_hora_count") == 2, "erro / ok lido / erro: conta 2", rank(3, "data_hora_count"))

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
