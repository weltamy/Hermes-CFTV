# -*- coding: utf-8 -*-
"""
crypto.py  --  Criptografia simetrica (Fernet) para senhas de DVRs.
Chave derivada de FLASK_SECRET_KEY via SHA-256.
"""
import hashlib
import base64
import logging
import os
import threading

logger = logging.getLogger("hermes")

_FERNET_CACHE     = None
_FERNET_INIT_DONE = False
_FERNET_LOCK      = threading.Lock()

_FERNET_PREFIX = "gAAAAA"


def _get_fernet():
    """
    Double-checked locking: _FERNET_INIT_DONE so levantado no finally,
    apos _FERNET_CACHE estar pronto. Evita race condition onde threads
    viam TRIED=True mas Cache=None e recebiam o ciphertext como senha.
    """
    global _FERNET_CACHE, _FERNET_INIT_DONE
    if _FERNET_INIT_DONE:
        return _FERNET_CACHE
    with _FERNET_LOCK:
        if _FERNET_INIT_DONE:
            return _FERNET_CACHE
        try:
            from cryptography.fernet import Fernet
            key_str = os.environ.get("FLASK_SECRET_KEY", "")
            if not key_str:
                logger.warning("crypto: FLASK_SECRET_KEY ausente -- senhas NAO serao criptografadas")
            else:
                key_bytes  = hashlib.sha256(key_str.encode()).digest()
                fernet_key = base64.urlsafe_b64encode(key_bytes)
                _FERNET_CACHE = Fernet(fernet_key)
                logger.info("crypto: Fernet inicializado.")
        except Exception as e:
            logger.error("crypto: falha ao inicializar Fernet (%s) -- senhas em plaintext", e)
        finally:
            _FERNET_INIT_DONE = True
    return _FERNET_CACHE


def enc(text: str) -> str:
    if not text:
        return text or ""
    if text.startswith(_FERNET_PREFIX):
        return text
    f = _get_fernet()
    if f is None:
        return text
    try:
        return f.encrypt(text.encode()).decode()
    except Exception as e:
        logger.warning("crypto: falha ao criptografar senha: %s", e)
        return text


def dec(text: str) -> str:
    if not text:
        return text or ""
    if not text.startswith(_FERNET_PREFIX):
        return text
    f = _get_fernet()
    if f is None:
        return text
    try:
        return f.decrypt(text.encode()).decode()
    except Exception as e:
        logger.warning("crypto: falha ao decifrar senha (chave mudou?): %s", e)
        return text


def migrar_senhas_dvr(db_path: str) -> int:
    """
    Migra senhas em plaintext para formato criptografado.
    Idempotente -- tokens ja criptografados sao ignorados.
    """
    import sqlite3
    try:
        con = sqlite3.connect(db_path, timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT id, senha_principal, senhas_fallback, ultima_senha_valida FROM dvrs"
        ).fetchall()

        atualizados = 0
        for row in rows:
            sp  = row["senha_principal"]  or ""
            sf  = row["senhas_fallback"]  or ""
            usv = row["ultima_senha_valida"] or ""

            sp_enc  = enc(sp)
            sf_enc  = enc(sf)
            usv_enc = enc(usv)

            if sp_enc != sp or sf_enc != sf or usv_enc != usv:
                con.execute(
                    "UPDATE dvrs SET senha_principal=?, senhas_fallback=?,"
                    " ultima_senha_valida=? WHERE id=?",
                    (sp_enc, sf_enc, usv_enc, row["id"])
                )
                atualizados += 1

        if atualizados:
            con.commit()
            logger.info("crypto: %d DVR(s) com senhas migradas para Fernet.", atualizados)
        con.close()
        return atualizados
    except Exception as e:
        logger.error("crypto: falha na migracao de senhas: %s", e)
        return 0


# ---------------------------------------------------------------------------
# saida_bot.json com senhas cifradas (2.3b, version 1.7, "senhas_cifradas": true)
# ---------------------------------------------------------------------------
CAMPOS_SENHA_DVR = ("senha_principal", "ultima_senha_valida")


def decifrar_payload_json(payload):
    """Copia do payload do saida_bot.json com as senhas decifradas (global,
    principal, ultima valida e fallbacks). Valor que nao e Fernet passa igual,
    entao serve tambem para arquivo antigo em texto puro."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    gp = payload.get("global_passwords")
    if isinstance(gp, list):
        out["global_passwords"] = [dec(str(x)) for x in gp]
    elif isinstance(gp, str):
        out["global_passwords"] = dec(gp)
    dvrs = {}
    for k, d in (payload.get("dvrs") or {}).items():
        d = dict(d)
        for c in CAMPOS_SENHA_DVR:
            if d.get(c):
                d[c] = dec(str(d[c]))
        if isinstance(d.get("senhas_fallback"), list):
            d["senhas_fallback"] = [dec(str(x)) for x in d["senhas_fallback"]]
        dvrs[k] = d
    out["dvrs"] = dvrs
    out["senhas_cifradas"] = False
    return out
