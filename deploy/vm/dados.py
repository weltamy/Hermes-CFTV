# -*- coding: utf-8 -*-
"""dados.py -- leva os dados de uma instalacao do Hermes para outra maquina.

    python deploy/vm/dados.py criar     --origem C:\\hermes --saida dados.tar
    python deploy/vm/dados.py criar     --origem hermes_backup_AAAAMMDD_HHMM.zip --config pasta --saida dados.tar
    python deploy/vm/dados.py restaurar --raiz /opt/hermes --pacote dados.tar --modo teste

Roda no Windows e no Linux, so com a biblioteca padrao. O deploy_vm.ps1 e o
implantar.sh chamam este script; use direto so para copias manuais.

criar: le, nunca altera a origem, que pode ser a pasta do Hermes ou um ZIP do
backup_hermes.py. Os bancos saem pela API de backup do SQLite, entao o Hermes
pode continuar rodando. O ZIP nao tem .env, credentials.json nem imagens: ponha
os dois primeiros (e o hermes.toml, se quiser trocar) numa pasta e use --config.
O pacote TEM SENHAS: guarde e apague com cuidado.

restaurar: grava os dados e adapta ao Linux (caminhos das imagens no banco,
FFMPEG_BIN, rotinas no worker). Em modo teste o BOT_TOKEN da origem nao entra:
dois bots com o mesmo token derrubam um ao outro.
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import zipfile

ARQUIVOS = (".env", "credentials.json", "hermes.toml", "agente_exclusoes.json")
CROQUIS = "app/topologia/croquis"
PASTAS = ("storage", "configs", CROQUIS)
# De instance/ so vai o que esta aqui. O resto e listado na tela e fica de fora
# (use --incluir NOME para levar).
INSTANCE = ("dvrs.db", "consumo.db", "pb_limiares.json", "pb_amostras", "modelos", "config_dvrs",
            "correcoes", "agente_lote")
SQLITE_AUX = ("-wal", "-shm", "-journal")


# ── criar ────────────────────────────────────────────────────────────────────
def _copiar_banco(origem, destino):
    src = sqlite3.connect(origem, timeout=30)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
        # O arquivo copiado nao leva o -wal: volta ao modo comum; o painel religa o WAL.
        dst.execute("PRAGMA journal_mode=DELETE")
        ok = dst.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        src.close()
        dst.close()
    if ok != "ok":
        raise RuntimeError(f"{origem}: copia do banco com erro ({ok})")


def _anexar(tar, caminho, nome, tmp):
    """Arquivo ou pasta; bancos SQLite passam pela API de backup."""
    if os.path.isdir(caminho):
        for item in sorted(os.listdir(caminho)):
            _anexar(tar, os.path.join(caminho, item), f"{nome}/{item}", tmp)
        return
    if nome.endswith(tuple(".db" + s for s in SQLITE_AUX)):
        return
    if nome.endswith(".db"):
        copia = os.path.join(tmp, "copia.db")
        if os.path.exists(copia):
            os.remove(copia)
        _copiar_banco(caminho, copia)
        caminho = copia
    tar.add(caminho, arcname=nome, recursive=False)


def _abrir_zip(zip_path, tmp):
    """ZIP do backup_hermes.py -> pasta com o mesmo formato da instalacao (so os dados)."""
    raiz = os.path.join(tmp, "zip")
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            nome = info.filename.replace("\\", "/")
            if nome == "dvrs.db":
                destino = "instance/dvrs.db"
            elif nome in ARQUIVOS or (nome.startswith(CROQUIS + "/") and nome.count("/") == 3
                                      and nome.endswith(".json") and ".." not in nome):
                destino = nome
            else:
                continue
            caminho = os.path.join(raiz, *destino.split("/"))
            os.makedirs(os.path.dirname(caminho), exist_ok=True)
            with zf.open(info) as src, open(caminho, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return raiz


def criar(origem, saida, config=None, incluir=()):
    fora = []
    with tempfile.TemporaryDirectory(prefix="hermes_dados_") as tmp:
        raiz = _abrir_zip(origem, tmp) if os.path.isfile(origem) else origem
        if not os.path.isfile(os.path.join(raiz, "instance", "dvrs.db")):
            raise SystemExit(f"ERRO: nao achei o banco dvrs.db em {origem}")
        with tarfile.open(saida, "w") as tar:
            for nome in ARQUIVOS + PASTAS:
                caminho = os.path.join(raiz, *nome.split("/"))
                if config and nome in ARQUIVOS and os.path.isfile(os.path.join(config, nome)):
                    caminho = os.path.join(config, nome)
                if os.path.exists(caminho):
                    _anexar(tar, caminho, nome, tmp)
                    print(f"  + {nome}")
                elif nome in (".env", "credentials.json", "hermes.toml", "storage"):
                    print(f"  ! sem {nome}")
            for item in sorted(os.listdir(os.path.join(raiz, "instance"))):
                if item in INSTANCE or item in incluir:
                    _anexar(tar, os.path.join(raiz, "instance", item), f"instance/{item}", tmp)
                    print(f"  + instance/{item}")
                elif not item.endswith(SQLITE_AUX):
                    fora.append(item)
    if fora:
        print("  Ficou de fora de instance/: " + ", ".join(fora))
    print(f"  Pacote: {os.path.getsize(saida) / 1024 / 1024:.1f} MB")


# ── restaurar ────────────────────────────────────────────────────────────────
def ler_env(caminho):
    valores = {}
    if os.path.isfile(caminho):
        with open(caminho, encoding="utf-8-sig") as f:
            for linha in f:
                chave, sep, valor = linha.partition("=")
                if sep and not chave.lstrip().startswith("#"):
                    valores[chave.strip()] = valor.strip().strip("\"'")
    return valores


def ajustar_env(caminho, mudancas):
    """Troca ou acrescenta chaves; None apaga. Mantem o resto do arquivo."""
    with open(caminho, encoding="utf-8-sig") as f:
        linhas = f.read().splitlines()
    falta = dict(mudancas)
    novo = []
    for linha in linhas:
        chave = linha.partition("=")[0].strip()
        if "=" in linha and chave in mudancas:
            if chave in falta:
                valor = falta.pop(chave)
                if valor is not None:
                    novo.append(f"{chave}={valor}")
            continue
        novo.append(linha)
    novo += [f"{c}={v}" for c, v in falta.items() if v is not None]
    with open(caminho, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(novo) + "\n")
    os.chmod(caminho, 0o600)


def _achar_sem_caixa(base, rel):
    """O Windows ignora maiusculas/minusculas; acha o nome real no Linux."""
    atual, certo = base, []
    for parte in rel.split("/"):
        try:
            nomes = os.listdir(atual)
        except OSError:
            return None
        nome = parte if parte in nomes else next((n for n in nomes if n.lower() == parte.lower()), None)
        if nome is None:
            return None
        certo.append(nome)
        atual = os.path.join(atual, nome)
    return "/".join(certo)


def converter_imagens(banco, base_imagens):
    """image_bank.caminho_arquivo do Windows -> relativo com "/". -> (mudou, sem arquivo)"""
    con = sqlite3.connect(banco)
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='image_bank'").fetchone():
            return 0, 0
        mudou = faltam = 0
        for id_, caminho in con.execute("SELECT id, caminho_arquivo FROM image_bank").fetchall():
            rel = (caminho or "").strip().replace("\\", "/")
            if not rel:
                continue
            partes = rel.split("/")
            baixo = [p.lower() for p in partes]
            if "image_bank" in baixo:
                rel = "/".join(partes[baixo.index("image_bank") + 1:])
            real = _achar_sem_caixa(base_imagens, rel)
            if real is None:
                faltam += 1
            novo = real or rel
            if novo != caminho:
                con.execute("UPDATE image_bank SET caminho_arquivo=? WHERE id=?", (novo, id_))
                mudou += 1
        con.commit()
        return mudou, faltam
    finally:
        con.close()


def restaurar(raiz, pacote, modo):
    env = os.path.join(raiz, ".env")
    token_local = ler_env(env).get("BOT_TOKEN", "")
    banco = os.path.join(raiz, "instance", "dvrs.db")
    if os.path.isfile(banco):
        # Copia do banco atual, para desfazer. Um -wal antigo nao pode sobrar ao
        # lado do banco novo: o SQLite tentaria aplica-lo.
        _copiar_banco(banco, banco + ".anterior")
        os.remove(banco)
        for s in SQLITE_AUX:
            if os.path.exists(banco + s):
                os.remove(banco + s)
    with tarfile.open(pacote) as tar:
        tar.extractall(raiz, filter="data")
        veio_env = ".env" in tar.getnames()

    if veio_env:
        token_origem = ler_env(env).get("BOT_TOKEN", "")
        mudancas = {
            "HERMES_THREADS": "worker",
            "FFMPEG_BIN": shutil.which("ffmpeg") or "/usr/bin/ffmpeg",
            "HERMES_DB_PATH": None,      # caminhos do Windows
            "HERMES_CONFIG": None,
            "PANEL_BASE_URL": None,
        }
        if modo == "teste":
            mudancas["BOT_TOKEN"] = token_local if token_local != token_origem else ""
        ajustar_env(env, mudancas)
    mudou, faltam = converter_imagens(banco, os.path.join(raiz, "storage", "image_bank"))
    print(f"  Imagens: {mudou} caminhos convertidos, {faltam} sem arquivo")


def main():
    p = argparse.ArgumentParser(description="Leva os dados do Hermes para outra maquina.")
    sub = p.add_subparsers(dest="acao", required=True)
    c = sub.add_parser("criar")
    c.add_argument("--origem", required=True, help="pasta do Hermes ou ZIP do backup")
    c.add_argument("--saida", required=True)
    c.add_argument("--config", help="pasta com .env, credentials.json e/ou hermes.toml")
    c.add_argument("--incluir", action="append", default=[], help="item extra de instance/")
    r = sub.add_parser("restaurar")
    r.add_argument("--raiz", required=True)
    r.add_argument("--pacote", required=True)
    r.add_argument("--modo", choices=("teste", "producao"), default="teste")
    a = p.parse_args()
    if a.acao == "criar":
        criar(os.path.abspath(a.origem), a.saida, a.config, a.incluir)
    else:
        restaurar(os.path.abspath(a.raiz), a.pacote, a.modo)


if __name__ == "__main__":
    sys.exit(main())
