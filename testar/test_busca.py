# -*- coding: utf-8 -*-
"""Relatorios > Busca: varios clientes, situacao e totais (Etapa 8 da auditoria).
Banco SQLite em memoria, sem rede. Rodar da raiz: python testar/test_busca.py"""
import os, sys, sqlite3
from datetime import datetime
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())
from werkzeug.datastructures import MultiDict

from app.relatorios.busca import dados_busca, selecao_inicial, filtrar, agregar

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:62s} {info}")
    if not cond: falhas.append(nome)

AGORA = datetime(2026, 12, 10, 12, 0, 0)
REC, VELHO = "2026-12-10 10:00:00", "2026-11-01 10:00:00"

con = sqlite3.connect(":memory:")
con.row_factory = sqlite3.Row
con.executescript("""
CREATE TABLE dvrs (id INTEGER PRIMARY KEY, codigo TEXT, nome_local TEXT, zona TEXT, cliente TEXT, ativo INTEGER);
CREATE TABLE dvr_monitor (dvr_id INTEGER, status TEXT);
CREATE TABLE dvr_diagnostico_struct (dvr_id INTEGER, canais_ativos INTEGER, cameras_sem_sinal INTEGER, verificado_em TEXT);
""")
# id, codigo, zona, cliente, ativo, status, ativas, sem_sinal, verificado
L = [
    (1, "101 - A", "LESTE", "CLIENTE-B", 1, "ONLINE",     3, 1, REC),
    (2, "101 - B", "LESTE", "CLIENTE-B", 1, "ERRO DE HD", 4, 0, REC),     # conta como online
    (3, "200",     "SUL",   "CLIENTE-B", 1, "OFFLINE",    4, 0, REC),     # cameras nao contam
    (4, "300",     "SUL",   "CLIENTE-A", 1, "ONLINE",     2, 2, VELHO),   # sem leitura
    (5, "1125 - BASE RONDA", "NORTE", "", 1, "ONLINE", 2, 0, REC),    # sem cliente
    (6, "400",     "SUL",   "CLIENTE-A", 0, "ONLINE",     4, 0, REC),     # inativo
    (7, "500",     "SUL",   "CLIENTE-A", 1, "ONLINE",  None, None, None), # sem diagnostico
]
for i, cod, z, cl, at, st, a, s, v in L:
    con.execute("INSERT INTO dvrs VALUES (?,?,?,?,?,?)", (i, cod, "Local " + cod, z, cl, at))
    con.execute("INSERT INTO dvr_monitor VALUES (?,?)", (i, st))
    if v:
        con.execute("INSERT INTO dvr_diagnostico_struct VALUES (?,?,?,?)", (i, a, s, v))

rows = dados_busca(con, AGORA)
por = {r["codigo"]: r for r in rows}

print("\n== situacao e cameras ==")
ok("400" not in por, "DVR inativo fora")
ok(por["101 - B"]["sit"] == "online", "ERRO DE HD conta como online")
ok(por["200"]["sit"] == "offline" and por["200"]["a"] == 0, "offline: cameras nao contam", str(por["200"]))
ok(por["300"]["sit"] == "semleitura" and por["300"]["s"] == 0, "diagnostico > 7 d: sem leitura")
ok(por["500"]["sit"] == "semleitura", "sem diagnostico: sem leitura")
ok(por["1125 - BASE RONDA"]["cliente"] == "(sem cliente)", "cliente vazio vira (sem cliente)")

print("\n== varios clientes e totais ==")
f = filtrar(rows, {"clientes": ["CLIENTE-B", "CLIENTE-A"], "zonas": [], "sits": [], "texto": ""})
ok(sorted(r["codigo"] for r in f) == ["101 - A", "101 - B", "200", "300", "500"], "CLIENTE-B + CLIENTE-A", str([r["codigo"] for r in f]))
t = agregar(f)
ok((t["n"], t["on"], t["off"], t["sl"]) == (5, 2, 1, 2), "5 DVRs: 2 online, 1 offline, 2 sem leitura", str(t))
ok((t["a"], t["s"], t["pct"]) == (7, 1, 87.5), "7 com sinal, 1 sem sinal = 87.5%", str(t))
f2 = filtrar(rows, {"clientes": ["CLIENTE-B"], "zonas": ["SUL"], "sits": ["offline"], "texto": ""})
ok([r["codigo"] for r in f2] == ["200"], "cliente + zona + situacao")
ok([r["codigo"] for r in filtrar(rows, {"clientes": [], "zonas": [], "sits": [], "texto": "101"})] == ["101 - A", "101 - B"],
   "texto filtra codigo/local; lista vazia = todos")

print("\n== selecao vinda da URL (busca automatica) ==")
S = lambda **kw: selecao_inicial(MultiDict(kw), rows)
ok(S(q="CLIENTE-B")["clientes"] == ["CLIENTE-B"], "auto: CLIENTE-B acha o cliente (antes ia para codigo)")
ok(S(q="cliente-b", tipo="auto")["clientes"] == ["CLIENTE-B"], "auto: maiuscula/minuscula")
ok(S(q="SUL")["zonas"] == ["SUL"], "auto: zona")
s101 = S(q="101", tipo="codigo")
ok(s101["texto"] == "101" and s101["aba"] == "lista", "codigo: vai para a lista filtrada")
ok(selecao_inicial(MultiDict([("cliente", "CLIENTE-B"), ("cliente", "CLIENTE-A")]), rows)["clientes"] == ["CLIENTE-A", "CLIENTE-B"],
   "?cliente=A&cliente=B")
ok(selecao_inicial(MultiDict([("cliente", "X<script>")]), rows)["clientes"] == [], "cliente inexistente ignorado")

print("\n== Excel da selecao ==")
from app.relatorios.exportar import OPENPYXL_OK
if OPENPYXL_OK:
    from app.relatorios.exportar import gerar_busca
    import openpyxl
    wb = openpyxl.load_workbook(gerar_busca(f, "10/12/2026 12:00"))
    ok(wb.sheetnames == ["Por cliente", "DVRs"], "abas Por cliente e DVRs", str(wb.sheetnames))
    ok(wb["DVRs"].max_row >= 6, "5 DVRs na aba DVRs")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
