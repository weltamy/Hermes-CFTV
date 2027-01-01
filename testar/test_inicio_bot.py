# -*- coding: utf-8 -*-
"""Bot sobe mesmo com o Telegram fora do ar no inicio (23/12/2026: caia no 1o timeout).
Roda o main() real com a camada HTTP do Telegram simulada -- sem rede.  python testar/test_inicio_bot.py"""
import asyncio, json, logging, logging.handlers, os, socket, sys, threading

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
os.environ["BOT_TOKEN"] = "123456:TESTE_INICIO"
LIMITE_S = 40


class _Sock(socket.socket):            # nao disputar a porta do bot em producao
    def bind(self, *a): pass
    def listen(self, *a): pass


class _Nulo(logging.NullHandler):      # nao escrever no logs/bot.log
    def __init__(self, *a, **k): super().__init__()


_real = socket.socket, logging.handlers.RotatingFileHandler
socket.socket, logging.handlers.RotatingFileHandler = _Sock, _Nulo
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
from bot_core import main as M
socket.socket, logging.handlers.RotatingFileHandler = _real
from telegram.error import InvalidToken, NetworkError, TimedOut
from telegram.ext import Application
from telegram.request import HTTPXRequest

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:66s} {info if not cond else ''}")
    if not cond: falhas.append(nome)


EU = {"id": 1, "is_bot": True, "first_name": "Bot", "username": "bot_teste"}
M.carregar_config = lambda: {}


def subir(erros: dict) -> tuple[list, Exception | None]:
    """Roda o main(); erros = {metodo: [excecoes das primeiras chamadas]}. Para no 1o getUpdates util."""
    fila = {k: list(v) for k, v in erros.items()}
    chamadas, app, parar = [], [], []

    async def _http(self, url, method, *a, **k):
        nome = url.rsplit("/", 1)[1]
        chamadas.append(nome)
        if fila.get(nome):
            raise fila[nome].pop(0)
        if nome == "getUpdates":
            await asyncio.sleep(0.05)              # long polling
            if app[0].running and not parar:       # deixa o start() terminar antes de parar
                parar.append(asyncio.get_running_loop().call_later(0.3, app[0].stop_running))
        return 200, json.dumps({"ok": True, "result": {"getMe": EU, "getUpdates": []}.get(nome, True)}).encode()

    init = Application.initialize
    async def _init(self):
        app[:] = [self]
        await init(self)
    real, HTTPXRequest.do_request, Application.initialize = HTTPXRequest.do_request, _http, _init
    try:
        M.main()
        return chamadas, None
    except Exception as e:
        return chamadas, e
    finally:
        HTTPXRequest.do_request, Application.initialize = real, init


def _travou():
    print("FALHAS: passou do limite de tempo"); os._exit(1)


vigia = threading.Timer(LIMITE_S, _travou); vigia.daemon = True; vigia.start()


def caso(erros):
    asyncio.set_event_loop(asyncio.new_event_loop())      # o run_polling fecha o loop anterior
    return subir(erros)


c, e = caso({})
ok(e is None and "getUpdates" in c, "Telegram no ar: sobe normal", repr(e))
c, e = caso({"getMe": [TimedOut(), TimedOut(), NetworkError("sem rota")]})
ok(e is None and c.count("getMe") >= 4 and "getUpdates" in c, "Telegram fora ao iniciar: insiste ate conectar", f"{e!r} {c}")
c, e = caso({"setMyCommands": [TimedOut()], "setChatMenuButton": [TimedOut()]})
ok(e is None and "getUpdates" in c, "falha ao enviar a lista de comandos: sobe assim mesmo", f"{e!r} {c}")
c, e = caso({"deleteWebhook": [TimedOut(), TimedOut()]})
ok(e is None and "getUpdates" in c, "falha logo antes de receber mensagens: insiste", f"{e!r} {c}")
c, e = caso({"getMe": [InvalidToken("x")] * 5})
ok(isinstance(e, InvalidToken) and c.count("getMe") == 1, "token invalido: para na hora, sem insistir", f"{e!r} {c}")

vigia.cancel()
print("\nFALHAS:" if falhas else "\nTUDO OK", ", ".join(falhas))
sys.exit(1 if falhas else 0)
