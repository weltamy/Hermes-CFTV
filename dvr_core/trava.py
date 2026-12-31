# -*- coding: utf-8 -*-
"""
trava.py -- trava exclusiva de arquivo entre processos (Windows e Linux).
O sistema solta a trava sozinho quando o processo termina, mesmo se ele cair.
"""
import os


def travar(caminho: str):
    """Arquivo travado (feche para soltar) ou None se outro processo ja o travou."""
    os.makedirs(os.path.dirname(os.path.abspath(caminho)), exist_ok=True)
    f = open(caminho, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f
