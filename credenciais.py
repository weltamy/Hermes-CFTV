"""
credenciais.py - leitura do credentials.json (segredos da frota de DVRs).

Senha de DVR NUNCA vai escrita no codigo: fica no credentials.json (fora do git).
Modelo de estrutura em credentials.example.json.
"""
import json
import os

CAMINHO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "credentials.json")


def ler():
    """Dict do credentials.json ({} se o arquivo nao existir)."""
    try:
        with open(CAMINHO, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def valor(*chaves, obrigatorio=False):
    """valor("admin", "senha_ativacao") -> str/None. obrigatorio=True levanta RuntimeError se faltar."""
    d = ler()
    for k in chaves:
        d = d.get(k) if isinstance(d, dict) else None
    if obrigatorio and not d:
        raise RuntimeError("credentials.json: falta " + ".".join(chaves))
    return d
