# -*- coding: utf-8 -*-
"""Utilitarios sem estado: mascara de senha, ping TCP, XML sem namespace,
canal ignorado (SEM CAMERA / NA) e formatacao."""
import re
import socket

from .config import HTTP_CONECTA, SEP


def _mascara(s):
    # 3 primeiros caracteres para identificar QUAL senha da fila funcionou, e
    # asteriscos em quantidade fixa (antes o numero de * revelava o tamanho).
    if not s: return "(vazia)"
    return s[:3] + "*****"


def _ping(ip, porta, timeout=None):
    if timeout is None:
        timeout = HTTP_CONECTA
    try:
        with socket.create_connection((ip, int(porta)), timeout=timeout):
            return True, "ok"
    except socket.timeout:         return False, f"timeout ({timeout}s)"
    except ConnectionRefusedError: return False, "conexao recusada"
    except OSError as e:           return False, f"sem rota ({e})"


def _titulo(txt):
    print(f"\n{SEP}\n  {txt}\n{SEP}")



def _xml_val(elem, tag):
    for c in elem:
        local = c.tag.split("}")[-1] if "}" in c.tag else c.tag
        if local.lower() == tag.lower():
            return (c.text or "").strip()
    return ""


def _xml_iter(root, tag):
    for e in root.iter():
        local = e.tag.split("}")[-1] if "}" in e.tag else e.tag
        if local.lower() == tag.lower():
            yield e


# Palavra inteira (\b): "SEM CAM" nao casa "SEM CAMINHO". "NA" so quando e o
# nome inteiro — por substring ignorava CANAL 01, PISCINA, GARAGEM INTERNA,
# e como palavra ignoraria "CAM NA PORTARIA".
_RE_SEM_CAMERA = re.compile(
    r"\b(SEM\s*C[AÂ]M(ERA|ARA)?|NO\s*CAM(ERA)?|VAZIO|EMPTY|NONE)\b|S/CAM|N/A"
)


def _canal_ignorado(nome: str) -> bool:
    n = (nome or "").upper().strip()
    return bool(n) and (n in ("NA", "-") or bool(_RE_SEM_CAMERA.search(n)))


def _formatar_diff(seg: float) -> str:
    seg = int(abs(seg))
    if seg < 60:   return f"{seg}s"
    if seg < 3600: return f"{seg // 60}min {seg % 60}s"
    h = seg // 3600; m = (seg % 3600) // 60
    return f"{h}h {m}min"
