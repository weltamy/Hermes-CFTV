# -*- coding: utf-8 -*-
"""
Testes sem rede da autenticacao/sessao dos DVRs (Fase 3b): ISAPI (esquema e
fila de senhas), RPC2 Intelbras (login em 2 passos, hash, logout), sessao por
thread (_com_logout, memo da operacao), trava por DVR e utilitarios.

Roda contra o dvr_tools atual ou contra um arquivo indicado (para provar que a
extracao nao mudou comportamento):
    python testar/test_dvr_core_auth.py
    python testar/test_dvr_core_auth.py dvr_tools.py.bak-AAAAMMDD-xxx
"""
import hashlib, importlib.machinery as _m, importlib.util as _u, io, os, sys, threading, time
RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))

if len(sys.argv) > 1:
    _l = _m.SourceFileLoader("dt_alvo", os.path.join(RAIZ, sys.argv[1]))
    _s = _u.spec_from_loader("dt_alvo", _l); D = _u.module_from_spec(_s); _l.exec_module(D)
else:
    import dvr_tools as D

falhas = []
def ok(cond, nome, info=""):
    sys.__stdout__.write(f"  {'OK  ' if cond else 'FALHA'}  {nome:56s} {info}\n")
    if not cond:
        falhas.append(nome)


# --------------------------------------------------------------------------
# Cliente HTTP dublado: respostas roteiradas, chamadas registradas
# --------------------------------------------------------------------------
class Resp:
    def __init__(self, status=200, js=None, headers=None, text=""):
        self.status_code, self._js, self.headers, self.text = status, js, headers or {}, text
    def json(self):
        return self._js

class Fake:
    def __init__(self): self.chamadas, self.fila = [], []
    def _r(self, metodo, url, kw):
        self.chamadas.append((metodo, url, kw))
        r = self.fila.pop(0) if self.fila else Resp(200, {"result": True})
        if isinstance(r, Exception): raise r
        return r
    def get(self, url, **kw):  return self._r("GET", url, kw)
    def post(self, url, **kw): return self._r("POST", url, kw)
    def put(self, url, **kw):  return self._r("PUT", url, kw)
    def close(self): pass

fake = Fake()
D._http._cliente = lambda: fake       # instancia compartilhada por todos os modulos
_silencio = io.StringIO()
D._set_thread_stdout(_silencio)

def limpar():
    fake.chamadas.clear(); fake.fila.clear()
    D._encerrar_sessoes_thread(); fake.chamadas.clear()
    D._AUTH_ESQUEMA.clear()


sys.__stdout__.write("\n== utilitarios ==\n")
ok(D._mascara("Abc12345") == "Abc*****" and D._mascara("") == "(vazia)", "_mascara: 3 chars + tamanho fixo")
ok(not D._canal_ignorado("COZINHA") and not D._canal_ignorado("GARAGEM INTERNA"), "_canal_ignorado: 'NA' dentro da palavra nao conta")
ok(not D._canal_ignorado("CAM NA PORTARIA"), "_canal_ignorado: 'NA' como palavra no meio nao conta")
ok(D._canal_ignorado("NA") and D._canal_ignorado("SEM CAMERA") and D._canal_ignorado("s/cam"), "_canal_ignorado: NA / SEM CAMERA / S/CAM")
ok(D._formatar_diff(59) == "59s" and D._formatar_diff(-125) == "2min 5s" and D._formatar_diff(3725) == "1h 2min", "_formatar_diff")

sys.__stdout__.write("\n== RPC2 Intelbras ==\n")
md5u = lambda s: hashlib.md5(s.encode()).hexdigest().upper()
esperado = md5u("admin:RND:" + md5u("admin:Login to X:12345"))
ok(D._dahua_hash("admin", "12345", "Login to X", "RND") == esperado, "_dahua_hash (MD5 Dahua 2 niveis)")

limpar()
fake.fila = [Resp(200, {"params": {"random": "RND", "realm": "Login to X", "encryption": "Default"},
                         "session": "S1"}),
             Resp(200, {"result": True})]
sid, _ = D._rpc2_login("10.0.0.1", 8080, "admin", "12345", verbose=False)
p2 = fake.chamadas[1][2]["json"]
ok(sid == "S1", "login 2 passos devolve a sessao")
ok(p2["params"]["password"] == esperado and p2["session"] == "S1", "passo 2 manda o hash e a sessao do passo 1")
ok(fake.chamadas[0][1] == "http://10.0.0.1:8080/RPC2_Login", "usa /RPC2_Login na porta pedida")
fake.chamadas.clear()
D._encerrar_sessoes_thread()
lo = [c for c in fake.chamadas if c[2].get("json", {}).get("method") == "global.logout"]
ok(len(lo) == 1 and lo[0][2]["json"]["session"] == "S1" and lo[0][1].endswith("/RPC2"),
   "encerrar faz global.logout da sessao aberta")

limpar()
fake.fila = [Resp(200, {"params": {"random": "R", "realm": "Z"}, "session": "S2"}),
             Resp(200, {"result": False})]
sid, _ = D._rpc2_login("10.0.0.1", 8080, "admin", "errada", verbose=False)
fake.chamadas.clear(); D._encerrar_sessoes_thread()
ok(sid is None and not fake.chamadas, "senha errada: sem sessao e sem logout")

limpar()
fake.fila = [Resp(200, {"params": {}, "session": "S3"})]
ok(D._rpc2_login("10.0.0.1", 8080, "admin", "x", verbose=False) == (None, None), "passo 1 sem random/realm -> falha")
limpar()
fake.fila = [RuntimeError("rede")]
ok(D._rpc2_login("10.0.0.1", 8080, "admin", "x", verbose=False) == (None, None), "excecao de rede -> (None, None)")

limpar()
tit = {"method": "configManager.getConfig", "params": {"name": "ChannelTitle"}}
fake.fila = [Resp(200, {"result": True, "params": {"table": [{"Name": "CAM 1"}]}})]
r1 = D._rpc2_call("10.0.0.1", 8080, "S", tit["method"], tit["params"])
r1["params"]["table"][0]["Name"] = "ALTERADO"         # copia: nao pode contaminar o memo
r2 = D._rpc2_call("10.0.0.1", 8080, "S", tit["method"], tit["params"])
ok(len(fake.chamadas) == 1 and r2["params"]["table"][0]["Name"] == "CAM 1", "ChannelTitle memorizado na operacao (copia)")
D._encerrar_sessoes_thread(); fake.chamadas.clear()
D._rpc2_call("10.0.0.1", 8080, "S", tit["method"], tit["params"])
ok(len(fake.chamadas) == 1, "memo limpo ao encerrar a operacao")
limpar()
fake.fila = [Resp(500)]
ok(D._rpc2_call("10.0.0.1", 8080, "S", "x.y")["result"] is False, "_rpc2_call HTTP != 200 -> result False")

limpar()
fake.fila = [Resp(200, {"result": False}), Resp(200, {"result": True, "params": {"info": 1}})]
r = D._workdir_getinfo("10.0.0.1", 8080, "S", 77)
ok(fake.chamadas[0][2]["json"].get("object") == 77 and "object" not in fake.chamadas[1][2]["json"]
   and r["result"] is True, "workDirectory.getInfo: com object, recusado -> repete sem")

sys.__stdout__.write("\n== sessao por thread ==\n")
limpar()
@D._com_logout
def interna(): return "i"
@D._com_logout
def externa(): return interna() + "e"
# conta encerramentos observando o memo: so o mais externo limpa
D._memo_operacao()["marca"] = 1
v = externa()
ok(v == "ie" and "marca" not in D._memo_operacao(), "_com_logout aninhado encerra so no mais externo")
D._memo_operacao()["marca"] = 1
def externa2():
    interna()                          # interna sozinha (prof 0) encerra
    return "marca" in D._memo_operacao()
ok(externa2() is False, "_com_logout sem aninhamento encerra ao sair")

sys.__stdout__.write("\n== trava por DVR ==\n")
with D.ocupar_dvr("482", espera=1) as a:
    with D.ocupar_dvr("482", espera=1) as b:
        reentrou = a and b
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("x", D.ocupar_dvr("482", espera=0.2).__enter__()))
    t0 = time.monotonic(); t.start(); t.join()
ok(reentrou, "reentrante na mesma thread")
ok(res["x"] is False and time.monotonic() - t0 < 2, "outra thread espera e segue sem a trava")
with D.ocupar_dvr(" 482 ", espera=0.2) as c:
    ok(c, "codigo normalizado (strip/upper) e trava liberada")

sys.__stdout__.write("\n== ISAPI Hikvision/JFL ==\n")
limpar()
fake.fila = [Resp(401, headers={"WWW-Authenticate": 'Digest realm="x"'})]
ok(D._esquema_auth("10.0.0.2", 8080, "http://u") == "digest", "esquema lido do WWW-Authenticate")
ok(D._esquema_auth("10.0.0.2", 8080, "http://u") == "digest" and len(fake.chamadas) == 1, "esquema em cache por (ip, porta)")
ok([m for m, _ in D._get_auth_objects("u", "s", "digest")] == ["Digest"], "so Digest quando anunciado")
ok([m for m, _ in D._get_auth_objects("u", "s", None)] == ["Digest", "Basic"], "desconhecido: Digest antes de Basic")

limpar()
fake.fila = [Resp(401, headers={"WWW-Authenticate": "Digest"}), Resp(401), Resp(200)]
auth, senha = D._autenticar_url("10.0.0.3", 8080, "http://u", "admin", ["velha", "nova"], verbose=False)
ok(senha == "nova" and auth is not None, "401 na 1a senha, 200 na 2a")
limpar()
fake.fila = [Resp(401, headers={"WWW-Authenticate": "Digest"}), Resp(401), Resp(401)]
auth, senha = D._autenticar_url("10.0.0.4", 8080, "http://u", "admin", ["a", "b"], verbose=False)
ok(auth is None and senha is None and ("10.0.0.4", 8080) not in D._AUTH_ESQUEMA,
   "nenhuma senha: (None, None) e esquema sai do cache")
limpar()
fake.fila = [Resp(401, headers={"WWW-Authenticate": "Digest"}), Resp(404)]
ok(D._autenticar_url("10.0.0.5", 8080, "http://u", "admin", ["a"], verbose=False) == (None, "404"), "404 encerra a fila")
limpar()
fake.fila = [D.requests.exceptions.Timeout()]
ok(D._autenticar_url("10.0.0.6", 8080, "http://u", "admin", ["a"], verbose=False) == (None, "timeout"), "timeout na sondagem")

D._set_thread_stdout(None)
print("\n" + "=" * 62)
print("  TODOS OS TESTES PASSARAM" if not falhas else f"  {len(falhas)} FALHA(S): {falhas}")
print("=" * 62)
sys.exit(1 if falhas else 0)
