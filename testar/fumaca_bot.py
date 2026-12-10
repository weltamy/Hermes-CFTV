# -*- coding: utf-8 -*-
r"""
testar/fumaca_bot.py -- teste de fumaca do bot do Telegram SEM rede e sem efeito colateral.

Carrega bot_core, roda main() ate registrar os handlers (sem polling, sem disputar a porta
47891 com o bot em producao, sem escrever no logs/bot.log, sem rede) e grava um JSON com:
handlers registrados, error handler, post_init e a impressao digital (bytecode + constantes)
de cada funcao/constante de nivel de modulo.

  python testar/fumaca_bot.py %TEMP%\antes.json     (antes da mudanca)
  python testar/fumaca_bot.py %TEMP%\depois.json    (depois)
  python testar/fumaca_bot.py --comparar %TEMP%\antes.json %TEMP%\depois.json

Usado na divisao do bot.py em bot_core/ (27/11/2026): 6 handlers iguais, 92 funcoes/constantes,
bytecode igual exceto _configurar_logging_bot (caminho da raiz, mudado de proposito).
"""
import os, sys, json, hashlib, types, socket, logging, logging.handlers
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ); os.chdir(RAIZ)
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
if sys.argv[1] == "--comparar":
    a = json.load(open(sys.argv[2], encoding="utf-8")); b = json.load(open(sys.argv[3], encoding="utf-8"))
    print("handlers iguais:", a["handlers"] == b["handlers"], "| erro:", a["erro_handlers"] == b["erro_handlers"], "| post_init:", a["post_init"] == b["post_init"])
    fa, fb = a["funcoes"], b["funcoes"]
    print("so antes:", sorted(set(fa) - set(fb)), "| so depois:", sorted(set(fb) - set(fa)))
    print("bytecode diferente:", sorted(k for k in fa if k in fb and fa[k] != fb[k]) or "nenhum")
    sys.exit(0)
os.environ["BOT_TOKEN"] = "123456:TESTE_FUMACA"
# 1) nao disputar a porta 47891 com o bot em producao
class _Sock(socket.socket):
    def bind(self, *a): pass
    def listen(self, *a): pass
socket.socket = _Sock
# 2) nao escrever no logs/bot.log de producao
class _Nulo(logging.NullHandler):
    def __init__(self, *a, **k): super().__init__()
logging.handlers.RotatingFileHandler = _Nulo
# 3) sem rede: config do painel e polling do Telegram
import requests
def _sem_rede(*a, **k): raise requests.ConnectionError("fumaca: sem rede")
requests.get = requests.post = _sem_rede
requests.Session.request = lambda self, *a, **k: _sem_rede()
from telegram.ext import Application
APP = {}
def _polling(self, *a, **k): APP["app"] = self
Application.run_polling = _polling

import importlib
if os.path.isdir("bot_core"):
    import bot_core.main as M; mods = [m for n, m in sorted(sys.modules.items()) if n.startswith("bot_core")]
else:
    M = importlib.import_module("bot"); mods = [M]
try:
    M.main()
except RuntimeError as e:
    # sem painel e sem saida_bot.json legivel: carrega a config de contingencia
    print("main:", e)
app = APP.get("app")
def _desc(h):
    cb = getattr(h, "callback", None)
    return {"tipo": type(h).__name__, "callback": getattr(cb, "__qualname__", str(cb)),
            "comandos": sorted(getattr(h, "commands", []) or []),
            "filtro": str(getattr(h, "filters", ""))}
res = {"handlers": [_desc(h) for g in sorted(app.handlers) for h in app.handlers[g]] if app else None,
       "erro_handlers": sorted(getattr(cb, "__qualname__", "?") for cb in (app.error_handlers if app else {})),
       "post_init": getattr(getattr(app, "post_init", None), "__qualname__", None) if app else None}
def _dig(co):
    partes = [co.co_code.hex(), repr(co.co_names), repr(co.co_varnames)]
    for c in co.co_consts:
        partes.append(_dig(c) if isinstance(c, types.CodeType) else repr(c))
    return hashlib.sha1("|".join(partes).encode()).hexdigest()
fun = {}
for m in mods:
    for nome, v in vars(m).items():
        if isinstance(v, types.FunctionType) and v.__module__ == m.__name__:
            fun[nome] = _dig(v.__code__)
        elif isinstance(v, (str, int, float, tuple, frozenset)) and nome.isupper():
            fun["CONST " + nome] = repr(v)
res["funcoes"] = fun
json.dump(res, open(sys.argv[1], "w", encoding="utf-8"), indent=1, ensure_ascii=False)
print("handlers:", len(res["handlers"] or []), "| funcoes/constantes:", len(fun), "| erro:", res["erro_handlers"], "| post_init:", res["post_init"])
