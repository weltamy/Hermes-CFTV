# -*- coding: utf-8 -*-
"""deploy/vm/dados.py: pacote de dados do Windows para a VM Linux (dados ficticios)."""
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "vm"))
import dados

IMAGENS = [r"print_antigo\101\foto.jpg",                                  # caixa diferente do disco
           r"C:\hermes\storage\image_bank\print_antigo\101\Foto.JPG",     # absoluto do Windows
           r"print_antigo\101\sumiu.jpg"]


def gravar(raiz, nome, texto):
    caminho = os.path.join(raiz, *nome.split("/"))
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(texto)


def ler(raiz, nome):
    with open(os.path.join(raiz, *nome.split("/")), encoding="utf-8") as f:
        return f.read()


def origem(raiz):
    gravar(raiz, ".env", "FLASK_SECRET_KEY=abc\nBOT_TOKEN=1:producao\nHERMES_THREADS=painel\n"
                         "FFMPEG_BIN=C:\\ffmpeg.exe\nHERMES_DB_PATH=C:\\x.db\n")
    gravar(raiz, "hermes.toml", "")
    gravar(raiz, "storage/image_bank/print_antigo/101/Foto.JPG", "jpg")
    gravar(raiz, "instance/placas/a.txt", "x")
    con = sqlite3.connect(os.path.join(raiz, "instance", "dvrs.db"))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE image_bank (id INTEGER PRIMARY KEY, caminho_arquivo TEXT)")
    con.executemany("INSERT INTO image_bank(caminho_arquivo) VALUES (?)", [(c,) for c in IMAGENS])
    con.commit()
    return con     # fica aberto: o Hermes continua rodando durante a copia


def caminhos(raiz):
    con = sqlite3.connect(os.path.join(raiz, "instance", "dvrs.db"))
    try:
        return [c for (c,) in con.execute("SELECT caminho_arquivo FROM image_bank ORDER BY id")]
    finally:
        con.close()


def main():
    with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as tela:
        win, vm = os.path.join(tmp, "win"), os.path.join(tmp, "vm")
        os.makedirs(vm)
        pacote = os.path.join(tmp, "dados.tar")
        con = origem(win)

        dados.criar(win, pacote)
        assert "placas" in tela.getvalue()
        dados.restaurar(vm, pacote, "teste")
        env = dados.ler_env(os.path.join(vm, ".env"))
        assert env["FLASK_SECRET_KEY"] == "abc" and env["HERMES_THREADS"] == "worker"
        assert env["BOT_TOKEN"] == "" and "HERMES_DB_PATH" not in env and "C:" not in env["FFMPEG_BIN"]
        assert not os.path.exists(os.path.join(vm, "instance", "placas"))
        certo = "print_antigo/101/Foto.JPG"
        assert caminhos(vm)[1:] == [certo, "print_antigo/101/sumiu.jpg"]
        assert caminhos(vm)[0].lower() == certo.lower()
        assert caminhos(win) == IMAGENS, "a origem nao pode mudar"

        # Token proprio da VM sobrevive a um novo deploy de teste; em producao vale o da origem.
        dados.ajustar_env(os.path.join(vm, ".env"), {"BOT_TOKEN": "2:teste"})
        dados.restaurar(vm, pacote, "teste")
        assert dados.ler_env(os.path.join(vm, ".env"))["BOT_TOKEN"] == "2:teste"
        assert os.path.isfile(os.path.join(vm, "instance", "dvrs.db.anterior"))
        dados.restaurar(vm, pacote, "producao")
        assert dados.ler_env(os.path.join(vm, ".env"))["BOT_TOKEN"] == "1:producao"

        # ZIP do backup: so os dados; o codigo que vem junto nao entra.
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
        zip_path, vm2 = os.path.join(tmp, "b.zip"), os.path.join(tmp, "vm2")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(os.path.join(win, "instance", "dvrs.db"), "dvrs.db")
            zf.writestr("wsgi.py", "x")
            zf.writestr("hermes.toml", "a = 1")
            zf.writestr("app/topologia/croquis/local.json", "{}")
        gravar(tmp, "config/.env", "FLASK_SECRET_KEY=zip\n")
        gravar(tmp, "config/hermes.toml", "a = 2")
        os.makedirs(vm2)
        dados.criar(zip_path, pacote, os.path.join(tmp, "config"))
        dados.restaurar(vm2, pacote, "teste")
        assert dados.ler_env(os.path.join(vm2, ".env"))["FLASK_SECRET_KEY"] == "zip"
        assert ler(vm2, "hermes.toml") == "a = 2"
        assert ler(vm2, "app/topologia/croquis/local.json") == "{}"
        assert not os.path.exists(os.path.join(vm2, "wsgi.py"))
        assert len(caminhos(vm2)) == 3
    print("OK test_deploy_dados")


if __name__ == "__main__":
    main()
