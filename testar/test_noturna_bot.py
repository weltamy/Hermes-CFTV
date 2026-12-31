# -*- coding: utf-8 -*-
"""Bot: "Verificar imagem noturna" (so consulta, todos), botoes do print ao vivo e retirada do
banco de imagens noturnas (23/12/2026).
Passa pelos handlers reais com DVR, ffmpeg, painel e Telegram simulados -- sem rede.
Rodar da raiz:  python testar/test_noturna_bot.py"""
import asyncio, logging, logging.handlers, os, shutil, socket, sys, tempfile
from datetime import time
from types import SimpleNamespace as NS

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
os.environ["BOT_TOKEN"] = "123456:TESTE_NOTURNA"


class _Sock(socket.socket):            # nao disputar a porta do bot em producao
    def bind(self, *a): pass
    def listen(self, *a): pass


class _Nulo(logging.NullHandler):      # nao escrever no logs/bot.log
    def __init__(self, *a, **k): super().__init__()


_sock_real, _log_real = socket.socket, logging.handlers.RotatingFileHandler
socket.socket, logging.handlers.RotatingFileHandler = _Sock, _Nulo
from PIL import Image
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
from bot_core import comandos as C, consulta as CO, handlers as H, main as M, noturna as N, print_vivo as P
from bot_core.menus import montar_menu_principal
socket.socket, logging.handlers.RotatingFileHandler = _sock_real, _log_real

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:62s} {info}")
    if not cond: falhas.append(nome)


ADMIN, OPERADOR, COMUM, ESTRANHO = 1, 2, 3, 99
IP = "10.0.0.1"
DVR = {"codigo_original": "64 - A", "ip": IP, "tipo_stream": "hikvision", "canais": 1}
XML_CANAIS = ("<L><VideoInputChannel><id>1</id><name>ENTRADA</name></VideoInputChannel></L>")
XML_BUSCA = ("<R><numOfMatches>1</numOfMatches><searchMatchItem><timeSpan>"
             "<startTime>2026-12-22T23:00:00Z</startTime></timeSpan></searchMatchItem></R>")
urls, salvos = [], []


DVR_RPC2 = {**DVR, "tipo_stream": "intelbras"}
ARQUIVO = {"StartTime": "2026-12-22 23:04:09", "EndTime": "2026-12-22 23:05:00", "FilePath": "/x.dav"}
RESPOSTAS_RPC2 = {
    "global.login": {"result": True, "session": "s", "params": {"random": "r", "realm": "x"}},
    "configManager.getConfig": {"result": True, "params": {"table": [{"Name": "ENTRADA"}]}},
    "mediaFileFind.factory.create": {"result": 7},
    "mediaFileFind.findNextFile": {"result": True, "params": {"found": 1, "infos": [ARQUIVO]}},
}
rtsp, recusar = [], []


def _http(url, **k):
    urls.append(url)
    if "/RPC2" in url:
        corpo = k["json"]
        resp = RESPOSTAS_RPC2.get(corpo["method"], {"result": True})
        if (corpo["method"].startswith("mediaFileFind.") and "factory" not in corpo["method"]
                and corpo.get("object") != 7):
            resp = {"result": False}     # DVR real recusa sem o objeto do factory.create
        return NS(status_code=200, json=lambda: resp)
    texto = XML_CANAIS if url.endswith("/channels") else XML_BUSCA
    return NS(status_code=200, text=texto, headers={"WWW-Authenticate": "Digest"}, json=lambda: {})


def _ffmpeg(cmd, **k):
    rtsp.append(cmd[cmd.index("-i") + 1])
    for trecho, erro in recusar:
        if trecho in rtsp[-1]:
            return NS(returncode=1, stderr=erro)
    Image.new("RGB", (640, 360), (90, 90, 90)).save(cmd[-1])
    return NS(returncode=0, stderr="")


async def _sem_recarga(context): pass
async def _parado(msg): await asyncio.sleep(60)
def _salvar(*a):
    salvos.append(a)
    return {"status": "ok"}


N.requests = NS(get=_http, post=_http)
N.subprocess = NS(run=_ffmpeg, PIPE=-1, TimeoutExpired=TimeoutError)
N.dvr_online = lambda *a: True
N.montar_fila_senhas = lambda *a: ["x"]
N.animacao_processando = _parado
H.recarregar_config = C.recarregar_config = _sem_recarga
H.salvar_imagem_no_painel = _salvar


class Msg:
    def __init__(self, texto=""): self.text, self.textos, self.fotos = texto, [], []
    async def reply_text(self, texto, **k):
        self.textos.append(texto)
        return self
    async def reply_photo(self, photo, caption="", reply_markup=None, **k):
        self.fotos.append((caption, reply_markup))
        return self
    async def delete(self): pass


class Query:
    def __init__(self, data, msg): self.data, self.message, self.alertas = data, msg, []
    async def answer(self, texto="", **k): self.alertas.append(texto)
    async def edit_message_text(self, *a, **k): pass
    async def edit_message_caption(self, *a, **k): pass
    async def edit_message_reply_markup(self, *a, **k): pass


def contexto(dvrs=None):
    acesso = {"admin_user_ids": {ADMIN}, "operador_user_ids": {OPERADOR},
              "allowed_user_ids": {ADMIN, OPERADOR, COMUM}, "weekdays_only": False,
              "start_time": time.min, "end_time": time.max, "timezone": "America/Manaus"}
    return NS(user_data={}, args=[], bot=None,
              bot_data={"dvrs": dvrs or {"64 - A": DVR}, "access_control": acesso})


def texto(uid, ctx, t):
    m = Msg(t)
    asyncio.run(H.receber_texto(NS(message=m, effective_user=NS(id=uid, first_name="Fulano", username="")), ctx))
    return m


def botao(uid, ctx, data):
    m = Msg(); q = Query(data, m)
    asyncio.run(H.escolher_opcao(NS(callback_query=q, message=None,
                                    effective_user=NS(id=uid, first_name="Fulano", username="")), ctx))
    return m, q


def comando(func, uid, ctx, args=()):
    m = Msg(); ctx.args = list(args)
    asyncio.run(func(NS(message=m, effective_user=NS(id=uid, first_name="Fulano", username="")), ctx))
    return m


def rotulos(markup): return [b.text for linha in markup.inline_keyboard for b in linha]


def confere_consulta(nome, m, ctx):
    ok(len(m.fotos) == 1, f"{nome}: recebe a imagem", str(m.textos))
    if not m.fotos: return
    legenda, teclado = m.fotos[0]
    ok(legenda.startswith("🌙 Imagem noturna — 64 - A\n") and legenda.endswith("Frames: 1/1") and teclado is None,
       f"{nome}: legenda de consulta, sem botao de salvar")
    ok(not any("preview" in k for k in ctx.user_data), f"{nome}: nao deixa previa pendente de gravacao")
    ok(not salvos, f"{nome}: nada enviado ao painel")


pasta = tempfile.mkdtemp(prefix="noturna_"); os.chdir(pasta)
try:
    print("== menu ==")
    for nome, args in (("comum", ()), ("operador", (False, True)), ("admin", (True, False))):
        r = rotulos(montar_menu_principal(*args))
        ok(r == ["Print ao vivo", "Verificar imagem noturna", "Histórico de imagens"]
           + (["Adicionar histórico"] if nome != "comum" else []), f"menu {nome}: nomes e ordem", str(r))

    print("== verificar: todos os niveis, sem gravar ==")
    for nome, uid in (("comum", COMUM), ("operador", OPERADOR), ("admin", ADMIN)):
        ctx = contexto()
        m, _ = botao(uid, ctx, "menu:check_night")
        ok("Digite o código" in "".join(m.textos), f"{nome}: menu pede o codigo", str(m.textos))
        confere_consulta(f"{nome}/texto", texto(uid, ctx, "64 - a"), ctx)
        confere_consulta(f"{nome}/lista", botao(uid, ctx, "sel:64 - A")[0], ctx)
        ctx = contexto()
        confere_consulta(f"{nome}/comando", comando(C.comando_verificar_noturna, uid, ctx, ["64", "-", "A"]), ctx)
        _, q = botao(uid, ctx, "confirm_noc:64 - A")
        ok(not salvos, f"{nome}: confirm_noc forjado apos consulta nao grava", str(q.alertas))

    m = comando(C.comando_verificar_noturna, ESTRANHO, contexto(), ["64 - A"])
    ok(not m.fotos and "não está autorizado" in "".join(m.textos), "sem cadastro no bot: continua barrado")
    m = comando(C.comando_verificar_noturna, COMUM, contexto(), ["999"])
    ok(m.textos == ["❌ Código inválido."], "codigo inexistente")
    ctx = contexto({"64 - A": DVR, "64 - B": {**DVR, "codigo_original": "64 - B"}})
    m = comando(C.comando_verificar_noturna, COMUM, ctx, ["64"])
    ok("Selecione" in "".join(m.textos), "varios DVRs: mostra a lista")
    confere_consulta("lista apos comando", botao(COMUM, ctx, "sel:64 - A")[0], ctx)

    print("== intelbras: gravacao da madrugada ==")
    def intelbras(*recusas):
        rtsp.clear(); recusar[:] = recusas
        m = comando(C.comando_verificar_noturna, COMUM, contexto({"64 - A": DVR_RPC2}), ["64 - A"])
        recusar.clear()
        return m
    m = intelbras()
    ok(len(rtsp) == 1 and "/cam/playback?channel=1&subtype=0&starttime=2026_12_22_23_04_09&endtime=" in rtsp[0],
       "pede a gravacao a partir do 1o arquivo da noite", str(rtsp))
    ok(m.fotos and "ao vivo" not in m.fotos[0][0], "legenda sem aviso de ao vivo")
    m = intelbras(("playback", "404 Not Found"))
    ok(len(rtsp) == 2 and "realmonitor" in rtsp[1] and "ao vivo" in m.fotos[0][0],
       "playback recusado: cai no ao vivo e avisa na legenda")
    m = intelbras(("rtsp", "401 Unauthorized"))
    ok(len(rtsp) == 1 and not m.fotos, "senha recusada: nao repete a mesma senha no ao vivo")
    m = intelbras(("rtsp", "connection refused"))
    ok(len(rtsp) == 1 and not m.fotos, "offline: para na primeira tentativa")

    print("== print ao vivo: historico e noturna no proprio print ==")
    BOTOES = ["Histórico de imagens", "Verificar imagem noturna"]
    async def _canais(dvr, codigo, usuario, senhas, tipos, canais, imagens):
        imagens.append(Image.new("RGB", (640, 360)))
        return "x", "hikvision"
    async def _falha(*a): raise RuntimeError("falhou")
    P.capturar_canais, P.dvr_online, P.montar_fila_senhas = _canais, (lambda *a: True), (lambda *a: ["x"])
    P.animacao_processando = _parado
    pedidos = []
    CO.consultar_imagens_no_painel = lambda cod, cat: pedidos.append((cod, cat)) or [{"id": 1}]
    CO.baixar_imagem_do_painel = lambda i: b"x"
    for nome, uid in (("comum", COMUM), ("operador", OPERADOR), ("admin", ADMIN)):
        ctx = contexto()
        legenda, teclado = texto(uid, ctx, "64 - A").fotos[0]
        ok(rotulos(teclado) == BOTOES, f"{nome}: print vem com os dois botoes", str(rotulos(teclado)))
        dados = [b.callback_data for l in teclado.inline_keyboard for b in l]
        pedidos.clear()
        m, _ = botao(uid, ctx, dados[0])
        ok(pedidos == [("64 - A", "print_antigo")] and len(m.fotos) == 1, f"{nome}: Historico mostra as imagens salvas")
        confere_consulta(f"{nome}/botao do print", botao(uid, ctx, dados[1])[0], ctx)
        ok(ctx.user_data.get("modo_consulta", "live") == "live", f"{nome}: proximo codigo digitado segue print ao vivo")
    m, _ = botao(ESTRANHO, contexto(), "night:64 - A")
    ok(not m.fotos, "sem cadastro no bot: botao do print barrado")

    class MsgBotao(Msg):
        async def reply_text(self, texto, reply_markup=None, **k):
            if reply_markup: self.fotos.append((texto, reply_markup))
            return await super().reply_text(texto)
    def print_vivo():
        m = MsgBotao("64 - A")
        asyncio.run(H.receber_texto(NS(message=m, effective_user=NS(id=COMUM, first_name="F", username="")), contexto()))
        return rotulos(m.fotos[0][1])
    P.capturar_canais = _falha
    ok(print_vivo() == BOTOES, "print falhou: botoes continuam")
    P.dvr_online = lambda *a: False
    ok(print_vivo() == BOTOES[:1], "DVR offline: so o historico (noturna precisa do DVR)")

    print("== banco de imagens noturnas retirado ==")
    for data in ("menu:night", "menu:add_night", "confirm_noc:64 - A", "cancel_noc:64 - A"):
        ctx = contexto()
        m, _ = botao(ADMIN, ctx, data)
        ok("foi retirada" in "".join(m.textos) and not salvos and "modo_consulta" not in ctx.user_data, f"botao antigo {data}: avisa e nao faz nada")
    comandos = []
    async def _set(lista): comandos.extend(c.command for c in lista)
    async def _nada(**k): pass
    asyncio.run(C.set_commands(NS(bot=NS(set_my_commands=_set, set_chat_menu_button=_nada))))
    ok(comandos == ["start", "verificar_imagens_noturnas", "adicionar_historico"], "lista de comandos do Telegram", str(comandos))

    print("== geral ==")
    ok(os.listdir(pasta) == [], "nenhum arquivo deixado no disco", str(os.listdir(pasta)))
    ok(urls and all(u.startswith(f"http://{IP}:8080/") for u in urls), "HTTP da captura so no DVR (nada no painel)")
    ok(M.comando_verificar_noturna is C.comando_verificar_noturna, "comando registrado no main")
finally:
    os.chdir(RAIZ); shutil.rmtree(pasta, ignore_errors=True)

print("\nFALHAS:" if falhas else "\nTUDO OK", ", ".join(falhas))
sys.exit(1 if falhas else 0)
