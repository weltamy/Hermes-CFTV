# -*- coding: utf-8 -*-
"""Topologia no bot: permissao dada no painel, rota /api/bot/topologia, telas e navegacao.
Banco em memoria, DVR/Telegram simulados -- sem rede.  python testar/test_topologia_bot.py"""
import asyncio, copy, io, json, logging, logging.handlers, os, socket, sqlite3, sys
from datetime import time
from types import SimpleNamespace as NS

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
os.environ.update(BOT_TOKEN="123456:TESTE_TOPO", PANEL_API_TOKEN="tok-teste")


class _Sock(socket.socket):
    def bind(self, *a): pass
    def listen(self, *a): pass


class _Nulo(logging.NullHandler):
    def __init__(self, *a, **k): super().__init__()


_real = socket.socket, logging.handlers.RotatingFileHandler
socket.socket, logging.handlers.RotatingFileHandler = _Sock, _Nulo
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
from bot_core import base, handlers as H, topologia as T, topologia_mapa as TM
from bot_core.config import carregar_access_control
from bot_core.menus import montar_menu_principal
socket.socket, logging.handlers.RotatingFileHandler = _real
from flask import Flask
from PIL import Image
from telegram.error import BadRequest
from app import utils as U
from app.api import routes as API
from app.database import adicionar_coluna_se_necessario
from app.topologia import routes as TR
from app.usuarios import routes as UR

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:66s} {info if not cond else ''}")
    if not cond: falhas.append(nome)


ADMIN, OPERADOR, COMUM, LIBERADO = 1, 2, 3, 4
db = sqlite3.connect(":memory:", check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE access_users (id INTEGER PRIMARY KEY, nome TEXT, telegram_user_id INTEGER UNIQUE, tipo TEXT,
  ativo INTEGER, criado_em TEXT, access_days TEXT, access_start TEXT, access_end TEXT, ultimo_acesso TEXT);
CREATE TABLE config (chave TEXT, valor TEXT);
CREATE TABLE dvrs (id INTEGER PRIMARY KEY, codigo TEXT, ip TEXT, canais INT, canais_detectados INT, modelo TEXT,
  modelo_detectado TEXT, tipo_stream TEXT, ativo INT);
CREATE TABLE dvr_monitor (dvr_id INT, status TEXT, verificado_em TEXT, offline_desde TEXT, detalhe_hd TEXT);
CREATE TABLE dvr_diagnostico_struct (dvr_id INT, verificado_em TEXT, cameras_sem_sinal INT, canais_sem_sinal_json TEXT);
CREATE TABLE image_bank (id INTEGER PRIMARY KEY, codigo TEXT, categoria TEXT, criado_em TEXT, origem TEXT, ativo INT);
""")
for i, tipo in ((ADMIN, "admin"), (OPERADOR, "operador"), (COMUM, "comum"), (LIBERADO, "comum")):
    db.execute("INSERT INTO access_users VALUES (?,?,?,?,1,'','','','','')", (i, f"U{i}", i, tipo))
CROQUI = json.load(open(os.path.join(TR.CROQUIS_DIR, "exemplo.json"), encoding="utf-8"))
for i, d in enumerate(CROQUI["dvrs"], 1):
    db.execute("INSERT INTO dvrs VALUES (?,?,?,4,?,?,'','intelbras',1)",
               (i, d["codigo"], d["ip"], 4, "iMHDX3108"))
    db.execute("INSERT INTO dvr_monitor VALUES (?,?,'2026-12-23 10:32:41','','ok')", (i, "ONLINE"))
    fora = [4] if d["code"] == "1025-A" else []
    db.execute("INSERT INTO dvr_diagnostico_struct VALUES (?,'2026-12-23 10:00:00',?,?)", (i, len(fora), json.dumps(fora)))
adicionar_coluna_se_necessario(db, "access_users", "topologia INTEGER NOT NULL DEFAULT 0")

for mod in (U, UR, TR):
    mod.get_db = lambda: db
UR.exportar_json = lambda: None
TR.status_switches = lambda ips: {ip: {"online": ip != "192.0.2.100", "ms": "", "em": ""} for ip in ips}
app = Flask(__name__)
app.config.update(SECRET_KEY="x", LOGIN_DISABLED=True)
app.register_blueprint(API.bp); app.register_blueprint(TR.bp); app.register_blueprint(UR.bp)
painel = app.test_client()
TOKEN = {"X-Panel-Token": "tok-teste"}


def liberados():
    return carregar_access_control({"access_control": U.obter_access_control_payload(db)})["topologia_user_ids"]


print("== permissao no painel ==")
ok(liberados() == {ADMIN}, "padrao: so o admin tem a Topologia", str(liberados()))
UR.current_user = NS(is_admin=False)
form = {"nome": "U4", "telegram_user_id": "4", "tipo": "comum", "ativo": "1", "topologia": "1"}
painel.post("/usuarios/editar/4", data=form)
ok(liberados() == {ADMIN}, "quem nao e admin do painel nao libera ninguem")
UR.current_user = NS(is_admin=True)
painel.post("/usuarios/editar/4", data=form)
ok(liberados() == {ADMIN, LIBERADO}, "editar com Topologia: Sim libera o usuario", str(liberados()))
painel.post("/usuarios/editar/4", data={k: v for k, v in form.items() if k != "topologia"})
ok(LIBERADO in liberados(), "formulario sem o campo mantem o valor")
painel.post("/usuarios/novo", data={**form, "nome": "Novo", "telegram_user_id": "5"})
ok(5 in liberados(), "cadastro novo com Sim ja entra liberado")
painel.post("/usuarios/editar/5", data={**form, "telegram_user_id": "5", "ativo": "0"})
ok(5 not in liberados(), "usuario inativo perde a Topologia")

print("== rota para o bot ==")
ok(painel.get("/api/bot/topologia").status_code == 401, "sem token: 401")
ok(painel.get("/api/bot/topologia", headers=TOKEN, environ_base={"REMOTE_ADDR": "10.0.0.9"}).status_code == 403,
   "de outra maquina: 403")
DADOS = painel.get("/api/bot/topologia", headers=TOKEN).get_json()
ok(DADOS["ok"] and len(DADOS["itens"]) == 5 and DADOS["dvrs"]["1025-A"]["sem_sinal"] == [4], "croqui e estado")
TR.current_user = NS(is_admin=False)
ok(painel.get("/topologia/exemplo/estado").get_json()["dvrs"] == DADOS["dvrs"], "pagina do painel usa a mesma coleta")

print("== bot ==")
recarga = {"dados": DADOS}
T.consultar_topologia = lambda: recarga["dados"]
T.dvr_online = lambda *a: True
capturas, outros = [], []


def _captura(dvr, canal, cod, usuario, senhas, tipos, filtro=None):
    capturas.append((dvr["codigo_original"], canal, filtro))
    return Image.new("RGB", (1280, 720)), "ok", "x", "intelbras"


T.capturar_canal_com_tipos_e_senhas = _captura
async def _todos(q, c, chave, dvr): outros.append(("todos", chave))
async def _noturna(q, c, chave, dvr): outros.append(("noturna", chave))
async def _sem_recarga(c): pass
T.processar_dvr, T.processar_verificar_noturna, H.recarregar_config = _todos, _noturna, _sem_recarga


class Tela:
    """Mensagem + query do Telegram; guarda a ultima foto/legenda/teclado."""
    def __init__(self, data): self.data, self.message, self.textos, self.novas, self.trocas, self.legendas = data, self, [], [], [], []
    async def answer(self, *a, **k): pass
    async def reply_text(self, t, **k): self.textos.append(t)
    async def reply_photo(self, photo, caption="", reply_markup=None): self.novas.append((photo, caption, reply_markup))
    async def edit_message_media(self, media, reply_markup=None): self.trocas.append((io.BytesIO(media.media.input_file_content), media.caption, reply_markup))
    async def edit_message_caption(self, caption="", reply_markup=None): self.legendas.append((caption, reply_markup))


ACESSO = {"admin_user_ids": {ADMIN}, "operador_user_ids": {OPERADOR}, "allowed_user_ids": {OPERADOR, COMUM, LIBERADO},
          "topologia_user_ids": {ADMIN, LIBERADO}, "weekdays_only": False, "start_time": time.min,
          "end_time": time.max, "timezone": "America/Manaus"}
CADASTRO = {d["codigo"]: {"codigo_original": d["codigo"], "ip": d["ip"], "canais": 8, "tipo_stream": "intelbras"}
            for d in CROQUI["dvrs"]}


def toque(data, uid=LIBERADO, classe=Tela):
    q = classe(data)
    ctx = NS(user_data={}, bot_data={"dvrs": CADASTRO, "access_control": ACESSO, "global_passwords": ["x"]})
    asyncio.run(H.escolher_opcao(NS(callback_query=q, message=None, effective_user=NS(id=uid)), ctx))
    return q


def callbacks(markup): return [b.callback_data for l in markup.inline_keyboard for b in l]
def rotulos(markup): return [b.text for l in markup.inline_keyboard for b in l]


ok("🗺 Topologia" in rotulos(montar_menu_principal(topologia=True)), "menu com a permissao: tem o botao")
ok("🗺 Topologia" not in rotulos(montar_menu_principal(True, True)), "menu sem a permissao: nao tem")
for uid, nome in ((OPERADOR, "operador"), (COMUM, "comum")):
    for data in ("menu:topologia", "topo:mapa", "topo:d:1025-A", "topo:c:1025-A:2", "topo:all:1025-A", "topo:noc:1025-A"):
        q = toque(data, uid)
        ok(q.textos == [T.SEM_PERMISSAO] and not (q.novas or q.trocas or capturas or outros), f"{nome} nao liberado: {data}")

q = toque("menu:topologia")
foto, legenda, teclado = q.novas[0]
ok(Image.open(foto).size == (960, 1280) and "4 online · ⚠️ 1 alerta · 🔴 0 offline" in legenda, "abre o mapa", legenda)
ok("⚠️ 1025-A: sem sinal CH 4 (poste 4)" in legenda, "legenda diz qual camera esta sem sinal", legenda)
ok("⚠️ 1025-A" in rotulos(teclado) and len([c for c in callbacks(teclado) if c.startswith("topo:d:")]) == 5, "um botao por DVR")
q = toque("topo:prob")
ok([c for c in callbacks(q.trocas[0][2]) if ":d:" in c] == ["topo:d:1025-A"], "so com problema: so o 1025-A")
for d in CROQUI["dvrs"]:
    q = toque(f"topo:d:{d['code']}")
    n = sum(c["dvr"] == d["code"] for c in CROQUI["cameras"])
    ok(q.trocas and Image.open(q.trocas[0][0]).width == 1200
       and sum(":c:" in c for c in callbacks(q.trocas[0][2])) == n, f"detalhe {d['code']}: {n} cameras")
q = toque("topo:d:1025-A")
ok("Switch 192.0.2.100 (sem resposta)" in q.trocas[0][1] and "IP 192.0.2.10" in q.trocas[0][1], "IP e switch na legenda")
q = toque("topo:c:1025-A:2")
ok(capturas == [("1025 - A", 2, T.FILTRO_CANAL)] and "CH 2 · poste 2" in q.trocas[0][1], "canal: captura so ele, em 1280x720")
ok({"topo:c:1025-A:1", "topo:c:1025-A:3", "topo:d:1025-A"} <= set(callbacks(q.trocas[0][2])), "canal: vizinhos na ordem dos postes")
toque("topo:all:1025-A"); toque("topo:noc:1025-A")
ok(outros == [("todos", "1025 - A"), ("noturna", "1025 - A")], "print de todos e noturna usam as funcoes do bot")

print("== falhas ==")
T.dvr_online = lambda *a: False
q = toque("topo:c:1025-A:2")
ok("DVR offline" in q.trocas[-1][1] and q.trocas[-1][2] and Image.open(q.trocas[-1][0]).size == (1200, 640),
   "canal com DVR offline: avisa sobre o esquema, sem foto de outro canal")
T.dvr_online = lambda *a: True
T.capturar_canal_com_tipos_e_senhas = lambda *a: (None, "auth_fail", None, None)
ok("Senha recusada" in toque("topo:c:1025-A:2").trocas[-1][1], "senha recusada: avisa")
T.capturar_canal_com_tipos_e_senhas = lambda *a: (None, "timeout", None, None)
ok("Câmera sem sinal" in toque("topo:c:1025-A:4").trocas[-1][1], "canal sem sinal: nao culpa o DVR")
ok("demorou" in toque("topo:c:1025-A:2").trocas[-1][1], "canal normal com timeout: pede para tentar de novo")
recarga["dados"] = None
ok(toque("topo:mapa").textos == [T.PAINEL_FORA] and toque("menu:topologia").textos == [T.PAINEL_FORA], "painel fora do ar: avisa")
recarga["dados"] = DADOS
ok("não está mais no croqui" in toque("topo:d:9999-Z").textos[0], "DVR que saiu do croqui")
ok("não está mais no croqui" in toque("topo:c:1025-A:77").textos[0], "canal que saiu do croqui")


class SemMudanca(Tela):
    async def edit_message_media(self, *a, **k): raise BadRequest("Message is not modified")
class SemEdicao(Tela):
    async def edit_message_media(self, *a, **k): raise BadRequest("Message can't be edited")
ok(not toque("topo:mapa", classe=SemMudanca).novas, "atualizar sem mudanca: silencioso")
ok(len(toque("topo:mapa", classe=SemEdicao).novas) == 1, "mensagem antiga nao editavel: manda outra")

pior = copy.deepcopy(DADOS)
for e in pior["dvrs"].values(): e.update(status="OFFLINE", offline_desde="2026-12-23 09:00:00")
pior["dvrs"]["1024-A"].update(status="DESCONFIGURADO", sem_sinal_qtd=4, sem_sinal=[1, 2, 3, 4])
pior["dvrs"]["1024-B"] = {"encontrado": False}
for tela in (T.montar_tela_mapa(pior), T.montar_tela_mapa(pior, True), *(T.montar_tela_dvr(pior, i) for i in pior["itens"])):
    if len(tela[0]) > 1024 or any(len(c.encode()) > 64 for c in callbacks(tela[1])): ok(False, "limites do Telegram", tela[0])
ok(True, "pior caso: legendas ate 1024 e callbacks ate 64 bytes")
ok("1024-A: Desconfigurado, 4 sem sinal" in T._linha_problema(pior, "1024-A"), "erro do DVR nao some quando ha camera sem sinal")
[TM.desenhar_dvr(pior, i) for i in pior["itens"]]
ok(Image.open(TM.desenhar_mapa(pior)).size == (960, 1280), "pior caso: desenha tudo")
ok(TM.status_dvr(pior, "1024-B") == "nd" and "Não cadastrado" == TM.texto_status(pior, "1024-B"), "DVR fora do cadastro")
vazio = {"titulo": "", "itens": [], "cameras": [], "dvrs": {}, "switches": {}}
T.montar_tela_mapa(vazio); TM.desenhar_mapa(vazio)
ok(True, "croqui vazio nao quebra")

if len(sys.argv) > 1:            # salva as imagens para conferir a olho
    for nome, buf in [("geral", TM.desenhar_mapa(DADOS)), ("pior", TM.desenhar_mapa(pior))] + [
            (i["code"], TM.desenhar_dvr(DADOS, i)) for i in DADOS["itens"]]:
        open(os.path.join(sys.argv[1], f"t_{nome}.jpg"), "wb").write(buf.getvalue())
print("\nFALHAS:" if falhas else "\nTUDO OK", ", ".join(falhas))
sys.exit(1 if falhas else 0)
