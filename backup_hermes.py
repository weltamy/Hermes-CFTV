# -*- coding: utf-8 -*-
"""
backup_hermes.py

Backup automático do projeto Hermes para o Google Drive.

Modos:
  --modo completo     Banco + código + imagens FULL (se ainda não feito este mês)
  --modo incremental  Banco + código + imagens INCR (só novas desde último backup)
  (sem argumento)     Apenas banco + código (comportamento legado)

Agendamento recomendado (Task Scheduler):
  07h00 + boot  →  --modo completo
  16h30 diário  →  --modo incremental
"""

import os
import re
import sys
import json
import sqlite3
import zipfile
import shutil
import subprocess
import tempfile
import logging
import argparse
from datetime import datetime, date

# ── Configuração ──────────────────────────────────────────────────────────────
PROJECT_DIR    = os.environ.get("HERMES_DIR") or os.path.dirname(os.path.abspath(__file__))
DB_PATH        = os.path.join(PROJECT_DIR, "instance", "dvrs.db")
JSON_PATH      = os.path.join(PROJECT_DIR, "saida_bot.json")
IMAGE_BANK_DIR = os.path.join(PROJECT_DIR, "storage", "image_bank")
# Fora do backup de imagens (FULL e INCR): noturnas sao so registro, em storage/imagens_noturnas (23/12/2026)
CATEGORIA_SEM_BACKUP = "imagem_noturna"
STATE_FILE     = os.path.join(PROJECT_DIR, "backup_hermes_state.json")

_HOME = os.path.expanduser("~")
DRIVE_PATHS = [p for p in os.environ.get("HERMES_BACKUP_DIRS", "").split(";") if p] + [
    os.path.join(_HOME, "Documents", "Backup_DB_Hermes"),
    os.path.join(_HOME, "GoogleDrive", "Backups", "Hermes"),
    r"G:\My Drive\Backups\Hermes",
    r"G:\Meu Drive\Backups\Hermes",
]

MANTER_DIAS_CODIGO  = 30   # ZIPs de banco + código
MANTER_DIAS_INCR    = 30   # ZIPs de imagens incrementais
MANTER_DIAS_FULL    = 90   # ZIPs de imagens FULL

LOG_FILE = os.path.join(PROJECT_DIR, "backup_hermes.log")

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("backup_hermes")


# ── State file ────────────────────────────────────────────────────────────────
def ler_state():
    if os.path.isfile(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def salvar_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


# ── Google Drive ──────────────────────────────────────────────────────────────
def detectar_pasta_drive():
    for caminho in DRIVE_PATHS:
        pasta_pai = os.path.dirname(caminho)
        if os.path.isdir(pasta_pai):
            os.makedirs(caminho, exist_ok=True)
            return caminho
    fallback = os.path.join(PROJECT_DIR, "backups_locais")
    os.makedirs(fallback, exist_ok=True)
    logger.warning(
        "Google Drive não encontrado. Backup salvo localmente em: %s", fallback
    )
    return fallback


# ── Backup seguro do SQLite ───────────────────────────────────────────────────
def backup_sqlite(dest_tmp):
    if not os.path.isfile(DB_PATH):
        raise FileNotFoundError(f"Banco não encontrado: {DB_PATH}")
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(dest_tmp)
    src.backup(dst)
    src.close()
    dst.close()
    logger.info("SQLite backup ok: %s", dest_tmp)


# ── ZIP de banco + código ─────────────────────────────────────────────────────
EXTENSOES = {".py", ".html", ".json", ".cfg", ".ini", ".env", ".txt", ".bat", ".ps1",
             ".css", ".js", ".md", ".toml"}
IGNORAR   = {"__pycache__", ".git", "venv", "env", ".venv", "node_modules",
             "instance", "backups_locais", "storage", "_to_delete", "logs", "worktrees"}
# De instance/ entra so o que nao da para refazer: copias dos DVRs de antes das correcoes
# (sem senhas) e o estado do agente.
INSTANCE_INCLUIR = ("correcoes", "agente_lote")
# static/ entra inteira (CSS/JS do layout, logos, hls.js) - sem ela o painel
# restaurado sobe sem estilo. Fica em static/ so o que o painel serve (~1,5 MB).
SEMPRE_INCLUIR = ("static",)


# Arquivos que nunca vao para o backup (senhas em claro): por nome, em qualquer
# pasta (bot_v2 tem o seu saida_bot.json), e qualquer .json/.env/.ini/.cfg cujo
# conteudo tenha chave de senha/segredo (credentials.json do lote, service account...).
BACKUP_NUNCA = {"saida_bot.json", "credentials.json", ".env"}
_RE_SEGREDO = re.compile(
    r'["\']?(senha[a-z_]*|password|passwd|private_key|client_secret|bot_token|'
    r'flask_secret_key|panel_api_token|global_passwords)["\']?\s*[:=]', re.I)


def _tem_segredo(nome, caminho):
    if nome.lower() in BACKUP_NUNCA or nome.lower().startswith(".env"):
        return True
    if os.path.splitext(nome)[1].lower() not in (".json", ".env", ".ini", ".cfg"):
        return False
    try:
        with open(caminho, encoding="utf-8", errors="ignore") as f:
            return bool(_RE_SEGREDO.search(f.read(2_000_000)))
    except OSError:
        return False


def criar_zip_codigo(zip_path, db_tmp):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.write(db_tmp, "dvrs.db")
        # saida_bot.json NAO vai mais para o Drive: tem todas as senhas dos DVRs em
        # claro e e regerado do banco no start do painel. As senhas no dvrs.db vao
        # cifradas — para restaurar e preciso a FLASK_SECRET_KEY do .env, que deve
        # ficar guardada FORA do backup (cofre de senhas).
        for root, dirs, files in os.walk(PROJECT_DIR):
            dirs[:] = [d for d in dirs if d not in IGNORAR
                       or os.path.isfile(os.path.join(root, d, "__init__.py"))]   # app/logs e codigo
            if root == PROJECT_DIR and os.path.isdir(os.path.join(root, "instance")):
                dirs.append("instance")
            elif root == os.path.join(PROJECT_DIR, "instance"):
                dirs[:] = [d for d in dirs if d in INSTANCE_INCLUIR]
                files = []
            for file in files:
                ext = os.path.splitext(file)[1].lower()
                full = os.path.join(root, file)
                rel  = os.path.relpath(full, PROJECT_DIR)
                if ext not in EXTENSOES and not rel.split(os.sep)[0] in SEMPRE_INCLUIR:
                    continue
                if _tem_segredo(file, full):
                    logger.info("Backup: %s fora do ZIP (contem senha/segredo)",
                                os.path.relpath(full, PROJECT_DIR))
                    continue
                zf.write(full, rel)
        _anexar_bundle_git(zf)
    tamanho = os.path.getsize(zip_path) // 1024
    logger.info("ZIP código/banco: %s (%d KB)", os.path.basename(zip_path), tamanho)


def _anexar_bundle_git(zf):
    """Historico do git num unico arquivo (hermes-git.bundle) dentro do ZIP.
    Restaurar: git clone hermes-git.bundle cftv_app  (os segredos ficam fora do git)."""
    if not os.path.isdir(os.path.join(PROJECT_DIR, ".git")):
        return
    git = shutil.which("git")
    if not git:
        logger.warning("Backup: git nao encontrado no PATH - historico (bundle) fora do ZIP")
        return
    fd, tmp = tempfile.mkstemp(suffix=".bundle")
    os.close(fd)
    try:
        r = subprocess.run([git, "-C", PROJECT_DIR, "bundle", "create", tmp, "--all"],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            logger.warning("Backup: git bundle falhou (%s) - historico fora do ZIP",
                           (r.stderr or "").strip()[:300])
            return
        zf.write(tmp, "hermes-git.bundle")
        logger.info("Backup: historico git incluido (%d KB)", os.path.getsize(tmp) // 1024)
    except Exception as e:
        logger.warning("Backup: git bundle falhou (%s) - historico fora do ZIP", e)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# ── Helpers de imagem ─────────────────────────────────────────────────────────
def _conn_db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _caminho_imagem(row):
    """Resolve caminho absoluto a partir de caminho_arquivo relativo ao IMAGE_BANK_DIR."""
    cam = (row["caminho_arquivo"] or "").strip()
    if not cam:
        return None
    if os.path.isabs(cam):
        return cam
    return os.path.join(IMAGE_BANK_DIR, *cam.replace("\\", "/").split("/"))   # banco pode vir do Windows


# ── ZIP FULL de imagens ───────────────────────────────────────────────────────
def backup_imagens_full(pasta_drive, stamp):
    con = _conn_db()
    rows = con.execute(
        "SELECT id, codigo, categoria, caminho_arquivo, nome_arquivo, criado_em "
        "FROM image_bank WHERE ativo=1 AND categoria <> ? ORDER BY criado_em",
        (CATEGORIA_SEM_BACKUP,),
    ).fetchall()
    con.close()

    if not rows:
        logger.info("Banco de imagens vazio — FULL ignorado.")
        return None

    zip_path = os.path.join(pasta_drive, f"hermes_imagens_FULL_{stamp}.zip")
    manifest = []
    incluidos = 0

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for row in rows:
            cam = _caminho_imagem(row)
            if not cam or not os.path.isfile(cam):
                logger.warning("Arquivo não encontrado, pulando id=%d: %s",
                               row["id"], row["caminho_arquivo"])
                continue
            arc = os.path.join("images", row["categoria"],
                               row["codigo"], row["nome_arquivo"])
            zf.write(cam, arc)
            manifest.append({
                "id": row["id"], "codigo": row["codigo"],
                "categoria": row["categoria"], "arquivo": arc,
                "criado_em": row["criado_em"],
            })
            incluidos += 1

        zf.writestr("manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2))

    tamanho = os.path.getsize(zip_path) // 1024
    logger.info("ZIP imagens FULL: %s (%d KB, %d arquivos)",
                os.path.basename(zip_path), tamanho, incluidos)
    return zip_path


# ── ZIP INCREMENTAL de imagens ────────────────────────────────────────────────
def backup_imagens_incr(pasta_drive, stamp, since_ts):
    con = _conn_db()
    rows = con.execute(
        "SELECT id, codigo, categoria, caminho_arquivo, nome_arquivo, criado_em "
        "FROM image_bank WHERE ativo=1 AND categoria <> ? AND criado_em > ? ORDER BY criado_em",
        (CATEGORIA_SEM_BACKUP, since_ts),
    ).fetchall()
    con.close()

    if not rows:
        logger.info("Nenhuma imagem nova desde %s — INCR ignorado.", since_ts)
        return None

    zip_path = os.path.join(pasta_drive, f"hermes_imagens_INCR_{stamp}.zip")
    manifest = []
    incluidos = 0

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for row in rows:
            cam = _caminho_imagem(row)
            if not cam or not os.path.isfile(cam):
                logger.warning("Arquivo não encontrado, pulando id=%d: %s",
                               row["id"], row["caminho_arquivo"])
                continue
            arc = os.path.join("images", row["categoria"],
                               row["codigo"], row["nome_arquivo"])
            zf.write(cam, arc)
            manifest.append({
                "id": row["id"], "codigo": row["codigo"],
                "categoria": row["categoria"], "arquivo": arc,
                "criado_em": row["criado_em"],
            })
            incluidos += 1

        zf.writestr("manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2))

    if incluidos == 0:
        os.remove(zip_path)
        logger.info("Nenhum arquivo físico encontrado — ZIP descartado.")
        return None

    tamanho = os.path.getsize(zip_path) // 1024
    logger.info("ZIP imagens INCR: %s (%d KB, %d arquivos)",
                os.path.basename(zip_path), tamanho, incluidos)
    return zip_path


# ── Limpeza de ZIPs antigos ───────────────────────────────────────────────────
def limpar_antigos(pasta, prefixo, manter_dias):
    agora = datetime.now()
    removidos = 0
    for f in os.listdir(pasta):
        if not f.startswith(prefixo) or not f.endswith(".zip"):
            continue
        fp   = os.path.join(pasta, f)
        dias = (agora - datetime.fromtimestamp(os.path.getmtime(fp))).days
        if dias > manter_dias:
            os.remove(fp)
            logger.info("Removido backup antigo (%d dias): %s", dias, f)
            removidos += 1
    return removidos


# ── Verificar se precisa de FULL mensal ──────────────────────────────────────
def precisa_full_mensal(state):
    last = state.get("last_full_image_date")
    if not last:
        return True
    try:
        last_dt = datetime.strptime(last, "%Y-%m-%d").date()
        hoje = date.today()
        return (hoje.year, hoje.month) != (last_dt.year, last_dt.month)
    except Exception:
        return True


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--modo", choices=["completo", "incremental"],
                        default=None,
                        help="completo=banco+código+imagens FULL (mensal); "
                             "incremental=banco+código+imagens INCR")
    args = parser.parse_args()

    logger.info("=" * 60)
    logger.info("Backup Hermes | modo=%s | %s",
                args.modo or "legado",
                datetime.now().strftime("%d/%m/%Y %H:%M:%S"))

    # O completo tem dois gatilhos (07h00 e ao fazer logon): roda uma vez por dia.
    if args.modo == "completo":
        _st = ler_state()
        if _st.get("last_completo_date") == date.today().strftime("%Y-%m-%d"):
            logger.info("Completo ja rodou hoje (%s) -- ignorado.", _st["last_completo_date"])
            logger.info("=" * 60)
            return 0

    pasta_drive = detectar_pasta_drive()
    logger.info("Destino: %s", pasta_drive)

    stamp    = datetime.now().strftime("%Y%m%d_%H%M")
    db_tmp   = os.path.join(pasta_drive, f"_dvrs_tmp_{stamp}.db")
    state    = ler_state()
    agora_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        # ── 1. Banco + código (sempre) ────────────────────────────────────
        backup_sqlite(db_tmp)
        zip_codigo = os.path.join(pasta_drive, f"hermes_backup_{stamp}.zip")
        criar_zip_codigo(zip_codigo, db_tmp)

        # ── 2. Imagens ────────────────────────────────────────────────────
        if args.modo == "completo":
            if precisa_full_mensal(state):
                logger.info("FULL mensal necessário (último: %s).",
                            state.get("last_full_image_date", "nunca"))
                resultado = backup_imagens_full(pasta_drive, stamp)
                if resultado:
                    state["last_full_image_date"]  = date.today().strftime("%Y-%m-%d")
                    state["last_image_backup_ts"]  = agora_ts
                    salvar_state(state)
            else:
                logger.info("FULL já realizado este mês (%s) — ignorado.",
                            state.get("last_full_image_date"))

        elif args.modo == "incremental":
            since = state.get("last_image_backup_ts", "1970-01-01 00:00:00")
            resultado = backup_imagens_incr(pasta_drive, stamp, since)
            if resultado:
                state["last_image_backup_ts"] = agora_ts
                salvar_state(state)

        # ── 3. Limpeza ────────────────────────────────────────────────────
        limpar_antigos(pasta_drive, "hermes_backup_",        MANTER_DIAS_CODIGO)
        limpar_antigos(pasta_drive, "hermes_imagens_FULL_",  MANTER_DIAS_FULL)
        limpar_antigos(pasta_drive, "hermes_imagens_INCR_",  MANTER_DIAS_INCR)

        if args.modo == "completo":
            state = ler_state()   # pode ter sido salvo acima (FULL mensal)
            state["last_completo_date"] = date.today().strftime("%Y-%m-%d")
            salvar_state(state)
        logger.info("Backup concluído com sucesso.")
        logger.info("=" * 60)
        return 0

    except Exception as e:
        logger.error("FALHA no backup: %s", e, exc_info=True)
        return 1
    finally:
        if os.path.isfile(db_tmp):
            os.remove(db_tmp)


if __name__ == "__main__":
    sys.exit(main())
