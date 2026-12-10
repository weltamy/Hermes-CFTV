# -*- coding: utf-8 -*-
"""Dupla checagem de canal sem video (dvr_core.sem_video) -- sem rede.
Rodar da raiz:  python testar/test_sem_video.py"""
import io, json, os, random, sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
from PIL import Image, ImageDraw
from dvr_core import sem_video as SV

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:58s} {info}")
    if not cond: falhas.append(nome)

W, H = 704, 576
rnd = random.Random(3)
FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "hik_tela_sem_video.jpg")

def jpg(im):
    b = io.BytesIO(); im.save(b, "JPEG", quality=85); return b.getvalue()

def osd(d):
    d.text((20, 20), "09-12-2026 qua 07:31:47", fill=(255, 255, 255))
    d.text((W - 130, H - 40), "Camera 05", fill=(255, 255, 255))

def cena_real():
    im = Image.new("RGB", (W, H)); d = ImageDraw.Draw(im)
    for y in range(0, H, 36):
        for x in range(0, W, 44):
            d.rectangle((x, y, x + 43, y + 35),
                        fill=(rnd.randint(50, 220), rnd.randint(50, 220), rnd.randint(50, 220)))
    osd(d); return im

def tela_escura(logo=True, nivel=16):
    im = Image.new("RGB", (W, H), (nivel, nivel, nivel)); d = ImageDraw.Draw(im)
    if logo:   # "HIK" vermelho + "VISION" cinza no centro, como o placeholder
        d.rectangle((180, 265, 300, 310), fill=(200, 40, 50))
        d.rectangle((310, 265, 520, 310), fill=(110, 110, 110))
    osd(d); return im

print("\n== tela_sem_video (imagem) ==")
ok(SV.tela_sem_video(open(FIXTURE, "rb").read()) is True, "placeholder REAL do DVR 460 canal 5 -> True")
ok(SV.tela_sem_video(jpg(tela_escura())) is True, "placeholder sintetico -> True")
ok(SV.tela_sem_video(jpg(cena_real())) is False, "cena com imagem -> False")
ok(SV.tela_sem_video(jpg(tela_escura(logo=False))) is False, "camera toda preta sem logo -> False (nao confirma)")
ok(SV.tela_sem_video(jpg(tela_escura(logo=False, nivel=2))) is False, "preto puro (noite) -> False")
im = cena_real(); ImageDraw.Draw(im).rectangle((250, 250, 450, 330), fill=(210, 30, 40))
ok(SV.tela_sem_video(jpg(im)) is False, "cena com objeto vermelho no centro -> False")
ok(SV.tela_sem_video(b"") is None, "bytes vazios -> None")
ok(SV.tela_sem_video(b"nao e jpeg") is None, "lixo -> None")

print("\n== sinal_por_canal (chanStatus) ==")
cs = {"ChanStatusList": {"ChanStatus": [
    {"chanNo": 5, "signal": 0}, {"chanNo": 8, "signal": 1}, {"chanNo": 9}]}}
s = SV.sinal_por_canal(json.dumps(cs))
ok(s == {5: True, 8: False}, "signal 0 = tem sinal, 1 = sem sinal; sem campo = ignora", str(s))
ok(SV.sinal_por_canal('{"ChanStatusList":{"ChanStatus":[]}}') == {}, "lista vazia -> {}")
ok(SV.sinal_por_canal("<xml/>") == {}, "resposta nao JSON -> {}")

print("\n== decidir (dupla checagem) ==")
ok(SV.decidir(sinal=True,  tela=True)  == "snapshot", "status diz sinal, snapshot diz sem video -> snapshot")
ok(SV.decidir(sinal=False, tela=False) == "status", "status diz sem sinal -> status")
ok(SV.decidir(sinal=False, tela=True)  == "status+snapshot", "os dois confirmam")
ok(SV.decidir(sinal=True,  tela=False) is None, "os dois veem video -> continua desconfigurado")
ok(SV.decidir(sinal=None,  tela=None)  is None, "nenhuma leitura -> continua desconfigurado")

print("\n== confirmar_sem_video_isapi (rede simulada) ==")
class Resp:
    def __init__(self, code, text="", content=b""):
        self.status_code, self.text, self.content = code, text, content
class HttpFalso:
    def __init__(self, rotas): self.rotas, self.urls = rotas, []
    def get(self, url, **kw):
        self.urls.append(url)
        for trecho, r in self.rotas.items():
            if trecho in url:
                if isinstance(r, Exception): raise r
                return r
        return Resp(404)
placeholder = open(FIXTURE, "rb").read()
http = HttpFalso({
    "chanStatus":           Resp(200, json.dumps(cs)),
    "channels/501/picture": Resp(200, content=placeholder),
    "channels/301/picture": Resp(200, content=jpg(cena_real())),
    "channels/801/picture": Resp(500),
})
res = SV.confirmar_sem_video_isapi("1.2.3.4", 8080, None, [3, 5, 8], http=http)
ok(res == {5: "snapshot", 8: "status"}, "3 grava video, 5 pelo snapshot, 8 pelo status", str(res))
ok(sum("chanStatus" in u for u in http.urls) == 1, "chanStatus consultado 1 vez so")
ok(SV.confirmar_sem_video_isapi("1.2.3.4", 8080, None, [], http=HttpFalso({})) == {},
   "sem canais suspeitos -> nada consultado")
res = SV.confirmar_sem_video_isapi("1.2.3.4", 8080, None, [5],
                                   http=HttpFalso({"chanStatus": OSError("timeout"),
                                                   "picture": OSError("timeout")}))
ok(res == {}, "rede caiu -> nada confirmado (fica desconfigurado)")

print()
if falhas:
    print(f"FALHAS: {len(falhas)}"); sys.exit(1)
print("Todos os testes passaram.")
