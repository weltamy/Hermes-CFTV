# -*- coding: utf-8 -*-
"""Excel dos relatorios = mesma lista da pagina; datas como data (Etapa 9 da auditoria).
Sem banco e sem rede. Rodar da raiz: python testar/test_exportacao.py"""
import os, sys, inspect
from datetime import datetime
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:62s} {info}")
    if not cond: falhas.append(nome)

from app.relatorios import exportacao, disponibilidade
from app.relatorios.exportar import OPENPYXL_OK
src = inspect.getsource(exportacao)

print("\n== Excel usa a mesma funcao da pagina ==")
ok("dados_prioridade" in src and "cameras_sem_sinal > 0" not in src, "cameras: dados_prioridade (sem query propria)")
ok(hasattr(disponibilidade, "dados_disponibilidade"), "disponibilidade.dados_disponibilidade existe")
ok("dados_disponibilidade" in src and "offline_desde <= ?" not in src, "disponibilidade: Excel sem copia da query")
ok("dados_disponibilidade" in inspect.getsource(disponibilidade.disponibilidade), "pagina usa dados_disponibilidade")

print("\n== template sem uso ==")
raiz = os.path.join(os.path.dirname(__file__), "..")
ok(not os.path.exists(os.path.join(raiz, "templates", "relatorios", "cameras.html")), "cameras.html removido")

if OPENPYXL_OK:
    import openpyxl
    from app.relatorios.exportar import gerar_cameras
    rows = [dict(codigo="101 - A", nome_local="Escola", zona="LESTE", bairro="X", ip="10.0.0.1",
                 status="ONLINE", canais_total=8, canais_ativos=3, cameras_sem_sinal=1, pct_ok=75.0,
                 canais_desconfig="", canais_intermitentes="", verificado_em="2026-12-10 09:00:13")]
    ws = openpyxl.load_workbook(gerar_cameras(rows, "10/12/2026 12:00")).active
    hdr = [c.value for c in ws[1]]
    print("\n== planilha de cameras ==")
    ok("% com sinal" in hdr, "coluna % com sinal", str(hdr))
    ok("Desconfigurados" in hdr and "Desconfigrados" not in hdr, "cabecalho sem erro de digitacao")
    if "% com sinal" in hdr:
        ok(ws.cell(2, hdr.index("% com sinal") + 1).value == 75.0, "% com sinal = 75")
    cel = ws.cell(2, hdr.index("Verificado em") + 1)
    print("\n== datas ==")
    ok(isinstance(cel.value, datetime) and cel.value == datetime(2026, 12, 10, 9, 0, 13), "verificado_em vira data", repr(cel.value))
    ok(cel.number_format == "dd/mm/yyyy hh:mm", "formato dd/mm/aaaa hh:mm", cel.number_format)
    ok(ws.cell(2, 1).value == "101 - A", "texto comum continua texto")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
