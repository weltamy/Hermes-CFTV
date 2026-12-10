# -*- coding: utf-8 -*-
"""
wsgi.py -- Ponto de entrada para servidores de producao.

Qualquer SO (Waitress):
    python wsgi.py          # host, porta e threads: [servidor] no hermes.toml

Servico: configurar_nssm_hermes.ps1 (Windows) ou deploy/systemd/ (Linux).
"""
import sys
import hermes_config as _hc
from app import create_app

app = create_app()

HOST    = str(_hc.cfg("servidor.host", "0.0.0.0"))
PORTA   = int(_hc.cfg("servidor.porta", 5000))
THREADS = int(_hc.cfg("servidor.threads", 24))

if __name__ == "__main__":
    try:
        from waitress import serve
        print(f"[Hermes] Iniciando com Waitress em {HOST}:{PORTA} ...")
        # threads: /stream/start segura a thread ate ~10 s por URL enquanto o
        # ffmpeg sobe (Intelbras tenta 3 URLs) e o mosaico dispara um start por
        # canal ao mesmo tempo. Com 4 threads, um mosaico de 16 canais congelava
        # o painel inteiro (dashboard, .ts de todos os players).
        serve(app, host=HOST, port=PORTA, threads=THREADS,
              channel_timeout=120, connection_limit=200)
    except ImportError:
        print("[Hermes] Waitress nao instalado. Usando servidor de desenvolvimento Flask.")
        print("         Para producao instale: pip install waitress")
        app.run(host=HOST, port=PORTA, debug=False, use_reloader=False)
