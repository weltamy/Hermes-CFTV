# -*- coding: utf-8 -*-
"""Imagens noturnas so para registro (23/12/2026): pasta propria (storage/imagens_noturnas) e fora do
backup FULL e INCR. Tudo em pasta temporaria, banco em memoria.  python testar/test_acervo_imagens.py"""
import base64, io, json, logging, os, shutil, sqlite3, sys, tempfile, zipfile

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
os.environ["PANEL_API_TOKEN"] = "tok-teste"
_fh, logging.FileHandler = logging.FileHandler, lambda *a, **k: logging.NullHandler()   # nao escrever no log do backup
import backup_hermes as B
logging.FileHandler = _fh
from flask import Flask
from PIL import Image
from app import utils as U
from app.api import routes as API
from app.midia import routes as MR

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:66s} {info if not cond else ''}")
    if not cond: falhas.append(nome)


def jpg() -> bytes:
    b = io.BytesIO(); Image.new("RGB", (32, 18)).save(b, "JPEG"); return b.getvalue()


tmp = tempfile.mkdtemp(prefix="acervo_")
ACERVO, NOTURNAS = os.path.join(tmp, "image_bank"), os.path.join(tmp, "imagens_noturnas")
def grava(*p):
    os.makedirs(os.path.dirname(os.path.join(*p)), exist_ok=True)
    with open(os.path.join(*p), "wb") as f: f.write(jpg())


try:
    U.IMAGE_BANK_DIR, U.NOTURNAS_DIR = ACERVO, NOTURNAS
    db_arq = os.path.join(tmp, "t.db")
    db = sqlite3.connect(db_arq, check_same_thread=False); db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE dvrs (id INTEGER PRIMARY KEY, codigo TEXT, ip TEXT, ativo INT);
    CREATE TABLE image_bank (id INTEGER PRIMARY KEY, dvr_id INT, codigo TEXT, canal INT DEFAULT 1, categoria TEXT, origem TEXT,
      caminho_arquivo TEXT, nome_arquivo TEXT, principal INT DEFAULT 0, ativo INT DEFAULT 1,
      criado_em TEXT DEFAULT CURRENT_TIMESTAMP, criado_por_user_id INT, observacao TEXT);
    INSERT INTO dvrs VALUES (1,'64 - A','10.0.0.1',1);
    INSERT INTO image_bank (id,dvr_id,codigo,categoria,caminho_arquivo,nome_arquivo) VALUES
      (1,1,'64 - A','print_antigo','print_antigo\\64 - A\\p.jpg','p.jpg'),
      (2,1,'64 - A','imagem_noturna','imagem_noturna\\64 - A\\n.jpg','n.jpg');""")
    db.commit()
    for mod in (U, API, MR): mod.get_db = lambda: db
    def linha(i): return db.execute("SELECT * FROM image_bank WHERE id=?", (i,)).fetchone()

    print("== onde o painel procura ==")
    grava(ACERVO, "print_antigo", "64 - A", "p.jpg")
    grava(ACERVO, "imagem_noturna", "64 - A", "n.jpg")
    ok(U.resolver_caminho_imagem(linha(2)).startswith(ACERVO), "antes da mudanca: noturna aberta na pasta antiga")
    os.rename(os.path.join(ACERVO, "imagem_noturna"), NOTURNAS)
    ok(U.resolver_caminho_imagem(linha(2)) == os.path.join(NOTURNAS, "64 - A", "n.jpg"), "depois: noturna aberta na pasta nova, sem mexer no banco")
    ok(U.resolver_caminho_imagem(linha(1)) == os.path.join(ACERVO, "print_antigo", "64 - A", "p.jpg"), "print continua no lugar")
    for legado in (r"D:\velho\storage\image_bank\imagem_noturna\64 - A\n.jpg", ""):
        r = {"caminho_arquivo": legado, "nome_arquivo": "n.jpg", "categoria": "imagem_noturna", "codigo": "64 - A"}
        ok(os.path.isfile(U.resolver_caminho_imagem(r)), f"registro legado: {legado[:12] or 'sem caminho'}")
    pastas = []
    real, U.os.makedirs = os.makedirs, lambda p, **k: pastas.append(p)
    U.garantir_pastas(); U.os.makedirs = real
    ok(not any("notur" in p for p in pastas), "painel nao recria a pasta antiga ao iniciar", str(pastas))

    app = Flask(__name__); app.config.update(SECRET_KEY="x", LOGIN_DISABLED=True)
    app.register_blueprint(API.bp); app.register_blueprint(MR.bp)
    c = app.test_client(); T = {"X-Panel-Token": "tok-teste"}
    ok(c.get("/imagens/arquivo/2").status_code == 200, "tela Imagens abre a noturna")
    r = c.get("/api/images?codigo=64 - A&categoria=imagem_noturna", headers=T).get_json()
    ok(len(r["imagens"]) == 1 and c.get("/api/images/2/file", headers=T).status_code == 200, "API entrega a noturna", str(r))

    print("== imagem nova ==")
    c.post("/imagens/upload", data={"codigo": "64 - A", "categoria": "imagem_noturna", "arquivo": (io.BytesIO(jpg()), "a.jpg")})
    novo = db.execute("SELECT * FROM image_bank ORDER BY id DESC LIMIT 1").fetchone()
    ok(novo["id"] == 3 and U.resolver_caminho_imagem(novo).startswith(NOTURNAS), "noturna enviada pelo painel vai para a pasta nova")
    for cat, base in (("print_antigo", ACERVO), ("imagem_noturna", NOTURNAS)):
        r = c.post("/api/save-captured-image", headers=T, json={"codigo": "64 - A", "categoria": cat, "nome_arquivo": "b.jpg",
                   "overwrite": True, "imagem_base64": base64.b64encode(jpg()).decode()}).get_json()
        ok(r["ok"] and r["path"].startswith(base) and os.path.isfile(r["path"]), f"API grava {cat} na pasta certa", str(r))
    ok(not os.path.exists(os.path.join(ACERVO, "imagem_noturna")), "pasta antiga nao volta")
    c.post("/imagens/excluir/2")
    ok(not os.path.exists(os.path.join(NOTURNAS, "64 - A", "n.jpg")), "excluir pelo painel remove o arquivo da pasta nova")

    print("== backup ==")
    grava(NOTURNAS, "64 - A", "n.jpg")
    destino = os.path.join(tmp, "bk"); os.makedirs(destino)
    B.DB_PATH, B.IMAGE_BANK_DIR = db_arq, ACERVO
    B._conn_db = lambda: (lambda k: (setattr(k, "row_factory", sqlite3.Row), k)[1])(sqlite3.connect(db_arq))
    def conteudo(z):
        with zipfile.ZipFile(z) as f: return f.namelist(), json.loads(f.read("manifest.json"))
    n_print = db.execute("SELECT COUNT(*) FROM image_bank WHERE categoria='print_antigo' AND ativo=1").fetchone()[0]
    for nome, z in (("FULL", B.backup_imagens_full(destino, "x")), ("INCR", B.backup_imagens_incr(destino, "x", "1970-01-01"))):
        nomes, manifesto = conteudo(z)
        ok(not any("noturna" in n for n in nomes) and {m["categoria"] for m in manifesto} == {"print_antigo"}, f"{nome}: sem noturnas", str(nomes))
        ok(len(manifesto) == n_print, f"{nome}: todos os prints continuam no backup")
    db.execute("DELETE FROM image_bank WHERE categoria='print_antigo'"); db.commit()
    ok(B.backup_imagens_incr(destino, "y", "1970-01-01") is None, "INCR so com noturnas novas: nao gera ZIP")
    db.close()
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\nFALHAS:" if falhas else "\nTUDO OK", ", ".join(falhas))
sys.exit(1 if falhas else 0)
