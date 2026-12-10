# -*- coding: utf-8 -*-
"""Estado por operacao de DVR na thread: sessoes RPC2 abertas (logout no
fim), memo da operacao, _com_logout e a trava por DVR entre threads."""
import contextlib
import functools
import threading as _tls_threading

from .http import _fechar_http_thread


# ── Sessoes RPC2 ────────────────────────────────────────────────────────────
# Toda sessao aberta com sucesso e registrada na thread e encerrada com
# global.logout ao fim da funcao publica mais externa (_com_logout) ou pelo
# chamador (diagnostico/retencao chamam _encerrar_sessoes_thread). Sem logout,
# as sessoes so expiravam por tempo e esgotavam o limite do DVR.
_tls_sessoes = _tls_threading.local()


def _registrar_sessao(ip, porta, session_id):
    lst = getattr(_tls_sessoes, "lista", None)
    if lst is None:
        lst = _tls_sessoes.lista = []
    lst.append((ip, porta, session_id))
    del lst[:-50]


def _memo_operacao() -> dict:
    """Cache valido so durante a operacao atual da thread (limpo no encerramento)."""
    memo = getattr(_tls_sessoes, "memo", None)
    if memo is None:
        memo = _tls_sessoes.memo = {}
    return memo


def _encerrar_sessoes_thread():
    """Fim de uma operacao de DVR na thread: global.logout das sessoes RPC2,
    fecha o cliente HTTP (keep-alive) e limpa o cache da operacao."""
    lst = getattr(_tls_sessoes, "lista", None) or []
    _tls_sessoes.lista = []
    _tls_sessoes.memo  = {}
    from .rpc2 import _rpc2_logout      # tardio: rpc2 importa este modulo
    for ip, porta, sid in dict.fromkeys(lst):
        _rpc2_logout(ip, porta, sid)
    _fechar_http_thread()


# ── Trava por DVR entre threads ──────────────────────────────────────────────
# Monitor, diagnostico e retencao consultavam o mesmo DVR ao mesmo tempo; firmware
# com limite de buscas/sessoes respondia com falha ("consulta falhou"). A trava e
# por codigo, reentrante, e com espera maxima: vencida a espera, segue sem ela
# (atrasar demais uma rodada e pior que uma consulta concorrente).
_travas_dvr      = {}
_travas_dvr_lock = _tls_threading.Lock()


@contextlib.contextmanager
def ocupar_dvr(codigo, espera=30):
    chave = str(codigo or "").strip().upper()
    with _travas_dvr_lock:
        trava = _travas_dvr.setdefault(chave, _tls_threading.RLock())
    obtida = trava.acquire(timeout=espera)
    try:
        yield obtida
    finally:
        if obtida:
            trava.release()


def _com_logout(fn):
    @functools.wraps(fn)
    def _envolvida(*args, **kwargs):
        prof = getattr(_tls_sessoes, "prof", 0)
        _tls_sessoes.prof = prof + 1
        try:
            return fn(*args, **kwargs)
        finally:
            _tls_sessoes.prof = prof
            if prof == 0:
                _encerrar_sessoes_thread()
    return _envolvida


