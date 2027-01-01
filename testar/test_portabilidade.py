# -*- coding: utf-8 -*-
"""Banco vindo do Windows lido no Linux, ffmpeg pelo PATH, trava entre processos, modelo do cadastro.
Rodar da raiz: python testar/test_portabilidade.py"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
import backup_hermes as B  # noqa: E402
import hermes_config  # noqa: E402
from app import stream, utils as U  # noqa: E402
from dvr_core.serial import modelo_valido  # noqa: E402
from dvr_core.trava import travar  # noqa: E402

TMP = tempfile.mkdtemp(prefix="hermes_port_")


def test_caminho_gravado_no_windows():
    U.IMAGE_BANK_DIR = B.IMAGE_BANK_DIR = os.path.join(TMP, "image_bank")
    certo = os.path.join(U.IMAGE_BANK_DIR, "print", "64 - A", "p.jpg")
    os.makedirs(os.path.dirname(certo))
    open(certo, "w").close()
    linha = {"nome_arquivo": "p.jpg", "categoria": "print", "codigo": "64 - A"}
    for gravado in (r"print\64 - A\p.jpg", "print/64 - A/p.jpg", r"D:\velho\storage\image_bank\print\64 - A\p.jpg", certo):
        assert U.resolver_caminho_imagem({**linha, "caminho_arquivo": gravado}) == certo, gravado
    assert B._caminho_imagem({"caminho_arquivo": r"print\64 - A\p.jpg"}) == certo


def test_ffmpeg_pelo_path_ou_caminho():
    nome = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    arq = os.path.join(TMP, nome)
    open(arq, "w").close()
    os.chmod(arq, os.stat(arq).st_mode | stat.S_IXUSR)
    guardado = {k: os.environ.get(k) for k in ("PATH", "FFMPEG_BIN")}
    try:
        os.environ["PATH"] = TMP
        for valor in ("", "ffmpeg", arq):
            os.environ["FFMPEG_BIN"] = valor
            assert os.path.normcase(stream._achar_ffmpeg()) == os.path.normcase(arq), valor
        os.environ["FFMPEG_BIN"] = os.path.join(TMP, "nao-existe")
        assert stream._achar_ffmpeg() is None
    finally:
        for k, v in guardado.items():
            os.environ.pop(k, None) if v is None else os.environ.update({k: v})


def test_trava_entre_processos():
    arq = os.path.join(TMP, "x", "a.lock")
    outro = [sys.executable, "-c", f"import sys; sys.path.insert(0, {RAIZ!r}); from dvr_core.trava import travar; "
                                   f"sys.exit(0 if travar({arq!r}) else 7)"]
    trava = travar(arq)
    assert trava and subprocess.run(outro).returncode == 7
    trava.close()
    assert subprocess.run(outro).returncode == 0


def test_config_relativa_vale_de_outra_pasta():
    guardado, pasta = os.environ.get("HERMES_CONFIG"), os.getcwd()
    try:
        os.environ["HERMES_CONFIG"] = "testar/hermes.teste.toml"
        os.chdir(TMP)
        assert os.path.isfile(hermes_config.caminho_arquivo())
    finally:
        os.chdir(pasta)
        os.environ.pop("HERMES_CONFIG", None) if guardado is None else os.environ.update(HERMES_CONFIG=guardado)


def test_codigo_nao_e_modelo():
    assert modelo_valido("iMHDX3108") and not any(modelo_valido(v) for v in ("31", "1234", "NVR", "", None))


def test_backup_leva_o_codigo_e_o_estado_do_agente():
    import zipfile
    raiz = os.path.join(TMP, "proj")
    levar = ("worker.py", "app/logs/__init__.py", "app/logs/routes.py", "instance/agente_lote/estado.json", "instance/correcoes/1/a.json")
    fora = ("logs/x.txt", ".claude/worktrees/a/b.py", "instance/solto.json", "instance/config_dvrs/1/c.json")
    for rel in (*levar, *fora):
        os.makedirs(os.path.dirname(os.path.join(raiz, rel)), exist_ok=True)
        open(os.path.join(raiz, rel), "w").close()
    B.PROJECT_DIR = raiz
    db = os.path.join(TMP, "db")
    open(db, "w").close()
    destino = os.path.join(TMP, "b.zip")
    B.criar_zip_codigo(destino, db)
    with zipfile.ZipFile(destino) as z:
        nomes = {n.replace("\\", "/") for n in z.namelist()}
    assert all(any(n.endswith(r) for n in nomes) for r in levar), nomes
    assert not any(n.endswith(r) for n in nomes for r in fora), nomes


if __name__ == "__main__":
    try:
        for nome, f in list(globals().items()):
            if nome.startswith("test_"):
                f()
                print("ok", nome)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
