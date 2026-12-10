# -*- coding: utf-8 -*-
"""
worker.py -- Hermes-Worker (Fase 4): roda as rotinas de fundo FORA do painel.

  monitor (15 min) + watchdog, diagnostico (2 h), serial (24 h), retencao (12:00),
  pb (10:00, canais preto e branco -- app/pb_auto.py),
  consumo (30 s, app/consumo.py -> instance/consumo.db)

Com HERMES_THREADS=worker no .env o painel deixa de iniciar essas threads; o
estado vai para a tabela worker_status (heartbeat a cada 5 s) e os pedidos
"rodar agora" / "forcar diagnostico" chegam pela worker_comandos.

Uso:   python worker.py            (servico NSSM: configurar_nssm_worker.ps1)
Log:   logs/worker.log (rotativo, 10 MB x 5)
Volta ao modo antigo: HERMES_THREADS=painel no .env, parar o Hermes-Worker e
reiniciar o Hermes-Painel.
"""
import logging
import os
import signal
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler

RAIZ = os.path.dirname(os.path.abspath(__file__))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(RAIZ, ".env"))
except ImportError:
    pass

PORTA_TRAVA = 47892            # instancia unica (o bot usa 47891)


def _logging():
    os.makedirs(os.path.join(RAIZ, "logs"), exist_ok=True)
    log = logging.getLogger("hermes")
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    fh = RotatingFileHandler(os.path.join(RAIZ, "logs", "worker.log"), maxBytes=10 * 1024 * 1024,
                             backupCount=5, encoding="utf-8", delay=True)
    fh.setFormatter(fmt)
    log.handlers[:] = [fh]
    # Terminal: tambem na tela. Como servico, o NSSM grava o stderr em worker_stderr.log
    # e cada linha saia duplicada (worker.log + worker_stderr.log).
    if sys.stderr is not None and sys.stderr.isatty():
        sh = logging.StreamHandler(); sh.setFormatter(fmt)
        log.handlers.append(sh)
    log.propagate = False
    return log


def _instancia_unica():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", PORTA_TRAVA))
        s.listen(1)
        return s
    except OSError:
        return None


def _esperar_banco(log, db_path):
    """O painel cria/migra o banco (init_db). O worker so espera ele existir."""
    while True:
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
            try:
                ok = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dvr_monitor'").fetchone()
            finally:
                con.close()
            if ok:
                return
        except sqlite3.Error:
            pass
        log.warning("Worker: banco sem a tabela dvr_monitor -- suba o Hermes-Painel 1x. Tentando em 30 s.")
        time.sleep(30)


def main():
    log = _logging()
    from app import worker_estado as WE
    from app.database import DB_PATH, conectar

    if WE.modo() != "worker":
        log.error("Worker: HERMES_THREADS no .env nao e 'worker' (o painel esta rodando as rotinas). "
                  "Nada a fazer -- saindo para nao duplicar monitor/diagnostico.")
        return 2
    trava = _instancia_unica()
    if trava is None:
        log.error("Worker: ja existe um Hermes-Worker rodando (porta %d ocupada). Saindo.", PORTA_TRAVA)
        return 3
    if not os.environ.get("FLASK_SECRET_KEY"):
        log.error("Worker: FLASK_SECRET_KEY ausente (.env) -- sem ela as senhas dos DVRs nao decifram.")
        return 4

    _esperar_banco(log, DB_PATH)
    con = conectar()
    try:
        WE.garantir_tabelas(con); con.commit()
    finally:
        con.close()

    iniciado = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log.info("Worker: iniciado (pid %d) -- rotinas: monitor, watchdog, diagnostico, serial, retencao, pb", os.getpid())

    from app.monitor import iniciar_thread_monitor, iniciar_watchdog
    from app.diagnostico import iniciar_thread_diagnostico
    from app.serial_auto import iniciar_thread_serial
    from app.retencao_auto import iniciar_thread_retencao
    iniciar_thread_monitor(); iniciar_watchdog()
    iniciar_thread_diagnostico()
    iniciar_thread_serial()
    iniciar_thread_retencao()
    from app.pb_auto import iniciar_thread_pb        # canais P/B (camera presa no IR), 10h
    iniciar_thread_pb()
    from app.consumo import iniciar_thread_consumo   # CPU/memoria dos servicos (pagina /logs/consumo)
    iniciar_thread_consumo()

    parar = threading.Event()
    def _sair(*_a):
        log.info("Worker: sinal de parada recebido")
        parar.set()
    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None),
                getattr(signal, "SIGBREAK", None)):
        if sig is not None:
            try:
                signal.signal(sig, _sair)
            except (ValueError, OSError):
                pass
    try:
        WE.loop_worker(iniciado, parar)     # estado + heartbeat + comandos, a cada 5 s
    except KeyboardInterrupt:
        pass
    log.info("Worker: encerrado (as threads de fundo sao daemon e param junto)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
