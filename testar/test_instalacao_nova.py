# -*- coding: utf-8 -*-
"""Instalacao nova (banco vazio): toda pagina GET sem parametro abre, sem erro 500.
Rodar da raiz: python testar/test_instalacao_nova.py"""
import os
import shutil
import sys
import tempfile

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
TMP = tempfile.mkdtemp(prefix="hermes_novo_")
os.environ.update(HERMES_DB_PATH=os.path.join(TMP, "novo.db"), HERMES_CONSUMO_DB=os.path.join(TMP, "consumo.db"),
                  HERMES_THREADS="worker", FLASK_SECRET_KEY="x", PANEL_API_TOKEN="x")
import bcrypt  # noqa: E402
from app import create_app  # noqa: E402
from app.database import conectar  # noqa: E402

FORA = ("logout", "/stream", "/static")


def main() -> int:
    app = create_app()
    app.config.update(WTF_CSRF_ENABLED=False)
    con = conectar()
    con.execute("INSERT OR REPLACE INTO painel_users(username, senha_hash, nivel) VALUES('t', ?, 3)",
                (bcrypt.hashpw(b"t", bcrypt.gensalt(4)).decode(),))
    con.commit()
    con.close()
    c = app.test_client()
    assert c.post("/login", data={"username": "t", "senha": "t"}).status_code == 302, "login"
    rotas = sorted({str(r) for r in app.url_map.iter_rules() if "GET" in r.methods and not r.arguments
                    and not any(f in str(r) for f in FORA)})
    ruins = [(r, s) for r in rotas if (s := c.get(r).status_code) >= 500]
    print(len(rotas), "paginas;", "erro 500:", ruins or "nenhum")
    return 1 if ruins else 0


if __name__ == "__main__":
    try:
        codigo = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(codigo)
