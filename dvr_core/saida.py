# -*- coding: utf-8 -*-
"""Saida por thread: cada thread pode redirecionar o proprio stdout
(o painel isola os print() do dvr_tools das threads de fundo)."""
import sys
import threading as _tls_threading

# ---------------------------------------------------------------------------
# Thread-local stdout proxy
# Permite que cada thread redirecione seu próprio stdout sem interferir nas
# demais. Usado para isolar o output do testar() das threads de background.
# ---------------------------------------------------------------------------
class _ThreadLocalStdout:
    """sys.stdout proxy que roteia writes para um sink por thread."""
    def __init__(self, real):
        self._real  = real
        self._local = _tls_threading.local()
    def _sink(self):
        return getattr(self._local, "sink", self._real)
    def write(self, s):
        return self._sink().write(s)
    def flush(self):
        return self._sink().flush()
    def fileno(self):
        return self._real.fileno()
    def isatty(self):
        return self._real.isatty() if hasattr(self._real, "isatty") else False

def _install_tls_stdout():
    """Instala o proxy (idempotente)."""
    if not isinstance(sys.stdout, _ThreadLocalStdout):
        sys.stdout = _ThreadLocalStdout(sys.stdout)

def stdout_de_servico():
    """True se um print() desta thread iria para o stdout cru do processo sem
    terminal (servico NSSM -> *_stdout.log, que so cresce). False no terminal,
    com sink da thread (modal Testar, fixtures) ou stdout redirecionado."""
    alvo = sys.stdout
    if isinstance(alvo, _ThreadLocalStdout):
        alvo = alvo._sink()
    if alvo is not sys.__stdout__ or alvo is None:
        return False
    try:
        return not alvo.isatty()
    except Exception:
        return False

def _set_thread_stdout(buf):
    """
    Redireciona o stdout da thread atual para buf.
    Passar None restaura para o stdout real.
    """
    _install_tls_stdout()
    if buf is None:
        if hasattr(sys.stdout._local, "sink"):
            del sys.stdout._local.sink
    else:
        sys.stdout._local.sink = buf
