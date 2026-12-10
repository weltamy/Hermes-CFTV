# -*- coding: utf-8 -*-
"""ISAPI (Hikvision / JFL): esquema de autenticacao anunciado pelo DVR e
teste da fila de senhas. (Fase 3b: so a autenticacao; as leituras ISAPI
continuam no dvr_tools por enquanto.)"""
from .config import REQ_TIMEOUT
from .http import _http, requests, HTTPBasicAuth, HTTPDigestAuth
from .util import _mascara


# Esquema anunciado pelo DVR no WWW-Authenticate, por (ip, porta).
# Antes: Basic e Digest para cada senha. Em firmware so-Digest, o Basic falha
# SEMPRE (ate com a senha certa) e conta para o bloqueio por tentativas; e o
# Basic manda a senha em claro na rede.
_AUTH_ESQUEMA = {}


def _esquema_auth(ip, porta, url):
    chave = (ip, int(porta))
    if chave in _AUTH_ESQUEMA:
        return _AUTH_ESQUEMA[chave]
    try:
        r = _http.get(url, timeout=REQ_TIMEOUT)
    except requests.exceptions.Timeout:
        return "timeout"
    except Exception:
        return None
    www = r.headers.get("WWW-Authenticate", "").lower()
    esquema = "digest" if "digest" in www else ("basic" if "basic" in www else None)
    if esquema:
        _AUTH_ESQUEMA[chave] = esquema
    return esquema


def _get_auth_objects(usuario, senha, esquema=None):
    if esquema == "digest":
        return [("Digest", HTTPDigestAuth(usuario, senha))]
    if esquema == "basic":
        return [("Basic", HTTPBasicAuth(usuario, senha))]
    # desconhecido: Digest primeiro (padrao Hikvision/JFL)
    return [
        ("Digest", HTTPDigestAuth(usuario, senha)),
        ("Basic",  HTTPBasicAuth(usuario, senha)),
    ]


def _autenticar_url(ip, porta, url, usuario, senhas, verbose=True):
    esquema = _esquema_auth(ip, porta, url)
    if esquema == "timeout":
        if verbose: print(f"  timeout ao sondar autenticacao")
        return None, "timeout"
    for senha in senhas:
        if verbose:
            print(f"\n  Testando usuario='{usuario}'  senha='{_mascara(senha)}'")
        for metodo, auth_obj in _get_auth_objects(usuario, senha, esquema):
            try:
                resp = _http.get(url, auth=auth_obj, timeout=REQ_TIMEOUT)
                if verbose:
                    print(f"  [{metodo:<6}] {resp.status_code}", end="")
                if resp.status_code == 200:
                    if verbose: print(f"  OK  Autenticado via {metodo}")
                    return auth_obj, senha
                if resp.status_code == 401:
                    if verbose: print(f"  → 401 rejeitado")
                    continue
                if resp.status_code in (400, 403):
                    if verbose: print(f"  → {resp.status_code}")
                    continue
                if resp.status_code == 404:
                    if verbose: print(f"  → 404 endpoint nao existe")
                    return None, "404"
                if verbose: print(f"  → HTTP {resp.status_code}")
            except requests.exceptions.Timeout:
                if verbose: print(f"  [{metodo:<6}] timeout")
                return None, "timeout"
            except Exception:
                pass
    if verbose:
        print(f"\n  FALHA — nenhuma senha autenticou.")
    # esquema em cache pode estar velho (equipamento trocado): ressonda na proxima
    _AUTH_ESQUEMA.pop((ip, int(porta)), None)
    return None, None
