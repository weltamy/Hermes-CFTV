# -*- coding: utf-8 -*-
"""conferir_cadastro: corrige o cadastro pelo DVR e registra cada campo em dvr_aprendizado_log como "agente".
Rodar da raiz, sem rede: python testar/test_conferir_cadastro.py"""
import os
import sqlite3
import sys
import tempfile

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [_RAIZ, os.path.join(_RAIZ, "ferramentas")]
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import checar_config as cc  # noqa: E402

VIVO = {"modelo": "DS-1", "firmware": "V4.83", "build_fw": "build 2", "serial": "S2"}


def _banco(pasta, diag=True):
    caminho = os.path.join(pasta, "t.db")
    con = sqlite3.connect(caminho)
    con.executescript("""
        CREATE TABLE dvrs (id INTEGER PRIMARY KEY, codigo TEXT, modelo TEXT, modelo_detectado TEXT);
        CREATE TABLE dvr_diagnostico_struct (dvr_id INTEGER, firmware TEXT, build_fw TEXT, serial TEXT);
        CREATE TABLE dvr_aprendizado_log (id INTEGER PRIMARY KEY, dvr_id INTEGER, codigo TEXT, campo_alterado TEXT,
            valor_anterior TEXT, valor_novo TEXT, origem TEXT, observacao TEXT, criado_em TEXT DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO dvrs VALUES (7, '10 - A', 'DS-0', 'DS-1');""")
    if diag:
        con.execute("INSERT INTO dvr_diagnostico_struct VALUES (7, 'V4.30', 'build 2', 'S1')")
    con.commit()
    con.close()
    return caminho


def _rodar(diag=True, vezes=1):
    cc.equipamento_ao_vivo = lambda _pasta: dict(VIVO)
    with tempfile.TemporaryDirectory() as pasta:
        banco = _banco(pasta, diag)
        for _ in range(vezes):
            cc.conferir_cadastro("10 - A", pasta, banco)
        con = sqlite3.connect(banco)
        try:
            return con.execute("SELECT dvr_id, codigo, campo_alterado, valor_anterior, valor_novo, origem "
                               "FROM dvr_aprendizado_log ORDER BY id").fetchall()
        finally:
            con.close()


def test_registra_cada_campo_como_agente():
    assert _rodar() == [(7, "10 - A", "modelo", "DS-0", "DS-1", "agente"),
                        (7, "10 - A", "firmware", "V4.30", "V4.83", "agente"),
                        (7, "10 - A", "serial", "S1", "S2", "agente")]


def test_sem_mudanca_nao_repete_registro():
    assert len(_rodar(vezes=2)) == 3


def test_aviso_sem_linha_de_diagnostico_nao_vira_registro():
    assert [r[2] for r in _rodar(diag=False)] == ["modelo"]


if __name__ == "__main__":
    for nome, teste in list(globals().items()):
        if nome.startswith("test_"):
            teste()
            print("ok", nome)
