# -*- coding: utf-8 -*-
"""Regras de unidade configuraveis: separador do codigo (bot), rotulos dos campos
e agrupamento da falha coletiva. Banco TEMPORARIO."""
import os, sqlite3, sys, tempfile
TMP = tempfile.mkdtemp(prefix="hermes_regras_")
os.environ["HERMES_DB_PATH"] = os.path.join(TMP, "dvrs.db")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())
import hermes_config as H

falhas = 0


def ok(cond, msg):
    global falhas
    print(("  OK   " if cond else "  FALHA ") + msg)
    if not cond:
        falhas += 1


def usar(conteudo):
    f = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
    f.write(conteudo)
    f.close()
    os.environ["HERMES_CONFIG"] = f.name
    H.carregar(recarregar=True)


# 1. Separador do codigo no bot
from bot_core.busca import extrair_base_codigo
usar("")
ok(extrair_base_codigo("4202 - b") == "4202", "padrao ' - ': '4202 - B' -> '4202'")
usar('[unidades]\nseparador_sufixo = "/"\n')
ok(extrair_base_codigo("SP01/2") == "SP01", "separador '/': 'SP01/2' -> 'SP01'")
ok(extrair_base_codigo("4202 - B") == "4202 - B", "sem o separador configurado, codigo inteiro")
usar('[unidades]\nseparador_sufixo = ""\n')
ok(extrair_base_codigo("4202 - B") == "4202 - B", "separador vazio: sem sufixo")

# 2. Rotulos
usar('[unidades.rotulos]\nzona = "Regiao"\nzonas = "Regioes"\n')
r = H.rotulos()
ok(r["zona"] == "Regiao" and r["bairro"] == "Bairro", "rotulo trocado, os outros ficam no padrao")
from app.relatorios import exportar as E
ok(E._rotulo("Por Zona") == "Por Regiao", "planilha: 'Por Zona' -> 'Por Regiao'")
ok(E._rotulo("Zonas afetadas") == "Regioes afetadas", "planilha: plural")

# 3. Falha coletiva: agrupamento e nome da rede
from flask import Flask
from app.database import init_db, conectar
with Flask(__name__).app_context():
    init_db()
con = conectar()
for i in range(1, 7):
    con.execute("INSERT INTO dvrs (id, codigo, ip, canais, tipo_stream, zona, cliente) "
                "VALUES (?, ?, ?, 4, 'hikvision', ?, ?)",
                (i, "T%d" % i, "192.0.2.%d" % i, "NORTE" if i <= 3 else "SUL", "C1"))
    con.execute("INSERT INTO dvr_monitor (dvr_id, codigo, status) VALUES (?, ?, ?)",
                (i, "T%d" % i, "OFFLINE" if i <= 3 else "ONLINE"))
con.commit()
con.close()

from app import monitor as M


def eventos():
    c = sqlite3.connect(os.environ["HERMES_DB_PATH"])
    rows = c.execute("SELECT tipo, grupo FROM dvr_falha_grupo WHERE ativo = 1 ORDER BY tipo, grupo").fetchall()
    c.close()
    return rows


usar('[unidades]\nagrupar_falha_por = ["zona"]\nnome_rede = "Rede Teste"\n')
M._detectar_falhas_grupo()
ev = eventos()
ok(("ZONA", "NORTE") in ev, "zona NORTE (3 de 3 offline) abre evento")
ok(("GERAL", "Rede Teste") in ev, "rede inteira (50%) usa unidades.nome_rede")
ok(not any(t == "CLIENTE" for t, _ in ev), "cliente fora de agrupar_falha_por: sem evento")

print("\n%s" % ("TUDO OK" if not falhas else "%d FALHA(S)" % falhas))
sys.exit(1 if falhas else 0)
