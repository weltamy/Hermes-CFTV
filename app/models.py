# -*- coding: utf-8 -*-
"""
models.py

Modelo de usuario do painel + load_user callback para Flask-Login.
Importa login_manager de extensions para evitar circular.
"""
import hashlib
import logging

try:
    import bcrypt as _bcrypt
    _BCRYPT_OK = True
except ImportError:
    _BCRYPT_OK = False

from flask_login import UserMixin
from .extensions import login_manager
from .database import get_db

logger = logging.getLogger("hermes")

NIVEL_MONITOR    = 0
NIVEL_OPERADOR   = 1
NIVEL_ADMIN      = 2
NIVEL_SUPERADMIN = 3


def _hash_senha(senha: str) -> str:
    if _BCRYPT_OK:
        return _bcrypt.hashpw(senha.encode(), _bcrypt.gensalt(rounds=12)).decode()
    return hashlib.sha256(senha.encode()).hexdigest()


def _verificar_senha(senha: str, hash_salvo: str) -> bool:
    if not hash_salvo:
        return False
    if _BCRYPT_OK and hash_salvo.startswith(("$2b$", "$2a$")):
        try:
            return _bcrypt.checkpw(senha.encode(), hash_salvo.encode())
        except Exception:
            return False
    return hashlib.sha256(senha.encode()).hexdigest() == hash_salvo


class PainelUser(UserMixin):
    def __init__(self, id_, username, nivel):
        self.id       = id_
        self.username = username
        self.nivel    = int(nivel)

    @property
    def is_admin(self):
        return self.nivel >= NIVEL_ADMIN

    @property
    def is_superadmin(self):
        return self.nivel == NIVEL_SUPERADMIN

    @property
    def is_operador(self):
        return self.nivel == NIVEL_OPERADOR

    @property
    def is_monitor(self):
        return self.nivel == NIVEL_MONITOR


@login_manager.user_loader
def load_user(user_id):
    db  = get_db()
    row = db.execute(
        "SELECT id, username, nivel FROM painel_users WHERE id = ? AND ativo = 1",
        (int(user_id),),
    ).fetchone()
    if row is None:
        return None
    return PainelUser(row["id"], row["username"], row["nivel"])
