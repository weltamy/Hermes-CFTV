# -*- coding: utf-8 -*-
"""Cliente HTTP dos DVRs: uma requests.Session keep-alive por thread.
HTTP_KEEPALIVE so tem efeito alterado AQUI (dvr_core.http.HTTP_KEEPALIVE)."""
import sys
import threading as _tls_threading

try:
    import requests
    from requests.adapters import HTTPAdapter
    from requests.auth import HTTPBasicAuth, HTTPDigestAuth
    from urllib3.util.retry import Retry
except ImportError:
    print("ERRO: pip install requests")
    sys.exit(1)


# ── Cliente HTTP por thread (keep-alive) ─────────────────────────────────────
# Uma requests.Session por thread, fechada ao fim de cada operacao de DVR
# (_encerrar_sessoes_thread). Reaproveita o TCP entre as ~30 requisicoes de um
# DVR e o nonce Digest (menos 401 de ida e volta). Retry so de CONEXAO (nunca
# de leitura: nao duplica POST RPC2 nem dobra timeout de busca).
# HTTP_KEEPALIVE = False volta ao comportamento antigo (uma conexao por request).
HTTP_KEEPALIVE = True


class _HttpThread:
    def _cliente(self):
        if not HTTP_KEEPALIVE:
            return requests
        s = getattr(_tls_http, "sessao", None)
        if s is None:
            s = requests.Session()
            s.mount("http://", HTTPAdapter(
                pool_connections=4, pool_maxsize=4,
                max_retries=Retry(total=1, connect=1, read=0, status=0,
                                  other=0, raise_on_status=False)))
            _tls_http.sessao = s
        return s

    def get(self, *a, **k):  return self._cliente().get(*a, **k)
    def post(self, *a, **k): return self._cliente().post(*a, **k)
    def put(self, *a, **k):  return self._cliente().put(*a, **k)


_tls_http = _tls_threading.local()
_http     = _HttpThread()


def _fechar_http_thread():
    s = getattr(_tls_http, "sessao", None)
    _tls_http.sessao = None
    if s is not None:
        try:
            s.close()
        except Exception:
            pass
