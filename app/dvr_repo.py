# -*- coding: utf-8 -*-
"""
dvr_repo.py -- fonte dos dados de DVR para o dvr_tools DENTRO do painel.

Antes o dvr_tools (monitor, diagnostico, retencao, serial) lia o
saida_bot.json, que so e regravado em edicao/bot/serial: dado defasado e
senhas em claro no disco como fonte de verdade. Agora le o banco, no MESMO
formato do JSON (utils.montar_payload_json), com senhas decifradas so em
memoria.

Cache: reconstroi no maximo a cada REPO_TTL s (consulta + Fernet de tudo leva
~0,1 s) ou na hora apos invalidar() -- chamado por utils.exportar_json, que
roda depois de toda edicao/aprendizado. Fora do painel (CLI) o dvr_tools
continua no JSON: nada aqui e importado por ele.

O saida_bot.json continua sendo exportado: o bot.py ainda le o arquivo.
"""
import logging
import sqlite3
import threading
import time

logger = logging.getLogger("hermes")

REPO_TTL = 60           # segundos: teto de defasagem para escritas sem invalidar()

_lock   = threading.Lock()
_estado = {"dados": None, "em": 0.0, "versao": 0, "sujo": True}


def invalidar():
    with _lock:
        _estado["sujo"] = True


def _montar():
    from .database import conectar
    from .utils import montar_payload_json
    con = conectar(timeout=10)
    con.row_factory = sqlite3.Row
    try:
        payload, _rep = montar_payload_json(con)
    finally:
        con.close()
    return payload


def fonte_config():
    """Para dvr_tools.definir_fonte_config: devolve (chave, config). A chave
    muda a cada reconstrucao, e o dvr_tools reindexa so quando ela muda."""
    with _lock:
        d = _estado
        if (d["dados"] is not None and not d["sujo"]
                and time.monotonic() - d["em"] < REPO_TTL):
            return ("db", d["versao"]), d["dados"]
        # reconstrucao sob o lock: varias threads pedindo juntas -> 1 consulta
        t0 = time.monotonic()
        dados = _montar()
        d.update(dados=dados, em=time.monotonic(), versao=d["versao"] + 1, sujo=False)
        ms = (d["em"] - t0) * 1000
        if ms > 500:
            logger.warning("dvr_repo: reconstrucao lenta (%.0f ms, %d DVRs)",
                           ms, len(dados.get("dvrs", {})))
        return ("db", d["versao"]), dados
