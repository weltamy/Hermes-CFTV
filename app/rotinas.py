# -*- coding: utf-8 -*-
"""
app/rotinas.py -- registro unico das rotinas de fundo.

O painel (HERMES_THREADS=painel) e o worker.py sobem as rotinas daqui, em vez
de cada um manter sua lista. Cada rotina pode ser desligada no hermes.toml:

    [rotinas.pb]
    ativo = false

Rotina ligada a um modulo (ex.: consumo) tambem respeita modulos.<nome>.
"""
import importlib
import logging

import hermes_config as _hc

logger = logging.getLogger("hermes")

# nome, modulo, funcoes de partida, chave de modulo (opcional), sobe no painel?
ROTINAS = (
    ("monitor",     "app.monitor",       ("iniciar_thread_monitor", "iniciar_watchdog"), None,      True),
    ("diagnostico", "app.diagnostico",   ("iniciar_thread_diagnostico",),                None,      True),
    ("serial",      "app.serial_auto",   ("iniciar_thread_serial",),                     None,      True),
    ("retencao",    "app.retencao_auto", ("iniciar_thread_retencao",),                   None,      True),
    ("pb",          "app.pb_auto",       ("iniciar_thread_pb",),                         None,      True),
    # consumo mede os servicos Windows: so faz sentido no processo worker
    ("consumo",     "app.consumo",       ("iniciar_thread_consumo",),                    "consumo", False),
    ("armazenamento", "app.armazenamento", ("iniciar_thread_armazenamento",),        "consumo", False),
)


def rotina_ativa(nome, modulo=None):
    if modulo and not _hc.ativo("modulos." + modulo):
        return False
    return _hc.ativo("rotinas.%s.ativo" % nome)


def iniciar(onde):
    """onde: "painel" ou "worker". Devolve os nomes das rotinas iniciadas."""
    iniciadas = []
    for nome, caminho, funcoes, modulo, no_painel in ROTINAS:
        if onde == "painel" and not no_painel:
            continue
        if not rotina_ativa(nome, modulo):
            logger.info("Rotinas: %s desligada no hermes.toml", nome)
            continue
        mod = importlib.import_module(caminho)
        for f in funcoes:
            getattr(mod, f)()
        iniciadas.append(nome)
    return iniciadas
