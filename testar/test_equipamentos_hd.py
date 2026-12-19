# -*- coding: utf-8 -*-
"""Alertas de HD de Relatorios > Equipamentos (Etapa 5 da auditoria).
Funcao pura sobre DataFrame, sem banco. Rodar da raiz: python testar/test_equipamentos_hd.py"""
import os, sys
from datetime import datetime
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())
import pandas as pd

from app.relatorios.equipamentos import marcar_alertas_hd

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:62s} {info}")
    if not cond: falhas.append(nome)

AGORA = datetime(2026, 12, 10, 12, 0, 0)
BASE = dict(canais=8, tipo_equipamento="dvr", hd_capacidade_gb=931.5, hd_status="ok",
            mon_status="ONLINE", canais_ativos=8, cameras_sem_sinal=0, firmware="V4",
            hd_evento="", hd_evento_em="")
def linha(**kw):
    d = dict(BASE); d.update(kw); return d

casos = {
    "8ch_8cam_1tb":   linha(),
    "8ch_4cam_1tb":   linha(canais_ativos=3, cameras_sem_sinal=1),   # 5-8 SEM CAMERA
    "8ch_5cam_1tb":   linha(canais_ativos=5),
    "8ch_sem_leit":   linha(canais_ativos=None, cameras_sem_sinal=None),
    "8ch_8cam_2tb":   linha(hd_capacidade_gb=1863.0),
    "offline":        linha(mon_status="OFFLINE"),
    "reparing":       linha(hd_status="reparing", hd_capacidade_gb=1863.0),
    "speed_dome":     linha(tipo_equipamento="speed_dome", hd_capacidade_gb=0,
                            hd_status="n/d (sem armazenamento)"),
    "troca_velha":    linha(hd_capacidade_gb=1863.0, hd_evento="trocado", hd_evento_em="2026-11-20 10:00:00"),
    "troca_recente":  linha(hd_capacidade_gb=1863.0, hd_evento="trocado", hd_evento_em="2026-12-08 10:00:00"),
}
df = marcar_alertas_hd(pd.DataFrame(list(casos.values()), index=list(casos)), AGORA)
a = df["hd_alerta"]; s = df["hd_subdim"]

print("\n== subdimensionado por cameras em uso ==")
ok(bool(s["8ch_8cam_1tb"]), "8 canais com 8 cameras e 1 TB: subdimensionado")
ok(not s["8ch_4cam_1tb"], "8 canais com 4 cameras (5-8 sem camera) e 1 TB: sai do alerta")
ok(bool(s["8ch_5cam_1tb"]), "8 canais com 5 cameras e 1 TB: continua")
ok(bool(s["8ch_sem_leit"]), "sem leitura de cameras: usa os canais do cadastro")
ok(not s["8ch_8cam_2tb"], "2 TB: ok")
ok(not a["offline"], "DVR offline nao gera alerta")

print("\n== demais alertas ==")
ok(bool(df["hd_erro_fisico"]["reparing"]) and bool(a["reparing"]), "erro fisico (reparing) e alerta")
ok(not a["speed_dome"], "speed dome sem HD nao e alerta")

print("\n== evento de HD (7 dias) ==")
ok(df["hd_evento"]["troca_velha"] == "", "troca de 20 dias atras nao aparece", df["hd_evento"]["troca_velha"])
ok(df["hd_evento"]["troca_recente"] == "trocado", "troca de 2 dias atras aparece")

print("\n== Excel usa a mesma regra ==")
import inspect
from app.relatorios import exportacao
src = inspect.getsource(exportacao)
ok("marcar_alertas_hd" in src and "STATUS_OFFLINE_SET" not in src, "exportacao chama marcar_alertas_hd (sem copia da regra)")

print(f"\n{'TUDO OK' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)
