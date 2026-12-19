# -*- coding: utf-8 -*-
"""Tabela NTP do ajuste de data/hora Intelbras (dvr_core.comandos) -- sem rede.
Rodar da raiz:  python testar/test_ntp_rpc2.py"""
import os, sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from dvr_core.comandos import _tabela_ntp_rpc2
from dvr_core.config import NTP_SERVIDOR, NTP_INTERVALO

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:58s} {info}")
    if not cond: falhas.append(nome)

print("\n== tabela NTP (setConfig) ==")
de_fabrica = {"Address": "time.windows.com", "Enable": False, "Port": 123, "TimeZone": 0,
              "TimeZoneDesc": "London", "UpdatePeriod": 10, "ServerList": [{"Address": "x"}]}
t = _tabela_ntp_rpc2(de_fabrica)
ok(t["TimeZone"] == 24, "fuso UTC+0 vira UTC-4 (indice 24)", t["TimeZone"])
ok(t["TimeZoneDesc"] == "Georgetown", "descricao de UTC+0 vira Georgetown", t["TimeZoneDesc"])
ok((t["Enable"], t["Address"], t["Port"], t["UpdatePeriod"]) == (True, NTP_SERVIDOR, 123, NTP_INTERVALO),
   "servidor/porta/periodo do Hermes")
ok(t["ServerList"] == [{"Address": "x"}], "demais campos do firmware preservados")
ok(de_fabrica["TimeZone"] == 0, "nao altera a tabela lida")

ok(_tabela_ntp_rpc2({"TimeZone": 24, "TimeZoneDesc": "Manaus"})["TimeZoneDesc"] == "Manaus",
   "mantem Manaus se o firmware ja usa")
sem_leitura = _tabela_ntp_rpc2(None)
ok((sem_leitura["TimeZone"], sem_leitura["TimeZoneDesc"]) == (24, "Georgetown"),
   "getConfig falhou: ainda manda o fuso")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S)'}")
sys.exit(1 if falhas else 0)
