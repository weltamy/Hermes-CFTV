# -*- coding: utf-8 -*-
"""
wsgi.py -- Ponto de entrada para servidores de producao.

Windows (Waitress):
    pip install waitress
    python wsgi.py

Linux/macOS (Gunicorn):
    gunicorn -w 2 -b 0.0.0.0:5000 --timeout 120 wsgi:app
"""
import sys
from app import create_app

app = create_app()

if __name__ == "__main__":
    try:
        from waitress import serve
        print("[Hermes] Iniciando com Waitress em 0.0.0.0:5000 ...")
        # threads: /stream/start segura a thread ate ~10 s por URL enquanto o
        # ffmpeg sobe (Intelbras tenta 3 URLs) e o mosaico dispara um start por
        # canal ao mesmo tempo. Com 4 threads, um mosaico de 16 canais congelava
        # o painel inteiro (dashboard, .ts de todos os players).
        serve(app, host="0.0.0.0", port=5000, threads=24,
              channel_timeout=120, connection_limit=200)
    except ImportError:
        print("[Hermes] Waitress nao instalado. Usando servidor de desenvolvimento Flask.")
        print("         Para producao instale: pip install waitress")
        app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)
