# -*- coding: utf-8 -*-
"""corrigir_dvr: edicao do XML, trava da lista de exclusao, simulacao e conferencia. Sem rede (DVR falso).
Rodar da raiz: python testar/test_corrigir_dvr.py"""
import copy
import json
import os
import sys
import tempfile

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _RAIZ)
sys.path.insert(0, os.path.join(_RAIZ, "ferramentas"))

os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import agente_exclusoes as exclusoes  # noqa: E402
import checar_config_rpc2 as checar  # noqa: E402
import corrigir_dvr as c  # noqa: E402

c.PASTA = tempfile.mkdtemp(prefix="corrigir_dvr_")
c.time.sleep = lambda _s: None
XMLNS = 'xmlns="http://www.isapi.org/ver20/XMLSchema"'
NOT = "<EventTriggerNotification><id>{0}</id><notificationMethod>{0}</notificationMethod></EventTriggerNotification>"


class Resp:
    def __init__(self, status, text):
        self.status_code, self.text = status, text


class DvrFalso:
    """Guarda o que recebe no PUT. recusar(corpo) -> True = 400; mudo = responde 200 e nao aplica."""

    def __init__(self, recursos, recusar=lambda corpo: False, mudo=False):
        self.recursos, self.recusar, self.mudo, self.puts = dict(recursos), recusar, mudo, []

    def get(self, url, **_):
        rota = url.removeprefix("http://dvr")
        return Resp(200, self.recursos[rota]) if rota in self.recursos else Resp(403, "")

    def put(self, url, data, headers, **_):
        rota, corpo = url.removeprefix("http://dvr"), data.decode()
        self.puts.append((rota, corpo, headers["Content-Type"]))
        if self.recusar(corpo):
            return Resp(400, "<subStatusCode>badXmlContent</subStatusCode>")
        if not self.mudo:
            self.recursos[rota] = corpo
        return Resp(200, "<statusString>OK</statusString>")


def rodar(http, *acoes, simular=False):
    dvr = c.Dvr("999", http, "http://dvr", None, simular)
    return c.executar([c.ler_acao(a) for a in acoes], lambda n, v: c.aplicar_isapi(dvr, n, v))


def falha(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return True
    return False


def test_canais_e_acoes():
    assert c.canais_de("1,3-5") == [1, 3, 4, 5]
    assert all(falha(c.canais_de, x) for x in ("", "0", "5-3", "a"))
    assert c.ler_acao("nome=CA - 1=2") == ("nome", "CA - 1=2")
    assert all(falha(c.ler_acao, x) for x in ("fps", "fps=x", "ntp=1", "sensib=100", "nome=", "gatilho=diskerror",
                                              "gatilho=diskerror:email", "nome-canal=Camera 1"))


def test_acao_invalida_nao_toca_no_dvr():
    chamado = []
    original, c._corrigir = c._corrigir, lambda *a: chamado.append(a)
    try:
        assert c.main(["999", "ntp", "sensib=100"]) == 2 and c.main(["999", "ntp", "--forcar"]) == 2
    finally:
        c._corrigir = original
    assert not chamado


def test_trava():
    lista = {"nome_contem": [{"texto": "SEDE", "motivo": "sede"}],
             "dvrs": [{"codigo": "44", "unidade": "CLIENTE SEDE", "motivo": "de proposito"}, {"codigo": "77"}],
             "liberados": [{"codigo": "126"}, {"codigo": "77"}],
             "canais": [{"codigo": "101", "canal": 8, "motivo": "ajuste tecnico"}]}
    with tempfile.TemporaryDirectory() as pasta:
        arq = os.path.join(pasta, "exclusoes.json")
        with open(arq, "w", encoding="utf-8") as f:
            json.dump(lista, f)
        # `arquivo` e o ultimo parametro (com padrao) das duas funcoes
        antes = [(f, f.__defaults__) for f in (exclusoes.excluido, exclusoes.canal_especial)]
        for f, padrao in antes:
            f.__defaults__ = (*padrao[:-1], arq)
        try:
            assert c.motivo_bloqueio("44", "OUTRO NOME", [], False)             # por codigo
            assert c.motivo_bloqueio("999", "CA SEDE - 999", [], False)         # texto no nome
            assert c.motivo_bloqueio("999", "CA - 999", [], False, "SEDE - BLOCO B")   # so na unidade
            assert c.motivo_bloqueio("999", "CA - 999", [], False, "UNIDADE TESTE") is None
            assert c.motivo_bloqueio("126", "CA - 126", [], False, "SEDE") is None     # liberado da regra do nome
            assert c.motivo_bloqueio("1261", "CA - 1261", [], False, "SEDE")
            assert c.motivo_bloqueio("77", "CA - 77", [], False)                # liberado, mas segue na lista por codigo
            assert c.motivo_bloqueio("999", None, [], False)                    # nome nao lido
            assert c.motivo_bloqueio("101", "CA - 101", [8], False)             # canal com ajuste tecnico
            assert c.motivo_bloqueio("101", "CA - 101", [7], False) is None
            assert c.motivo_bloqueio("44", "CLIENTE SEDE", [], True) is None    # liberado pelo operador
        finally:
            for f, padrao in antes:
                f.__defaults__ = padrao

def test_fuso_so_grava_se_configurado():
    guardado = c.FUSO_WINDOWS
    try:
        c.FUSO_WINDOWS = ""
        http = DvrFalso({})
        assert rodar(http, "fuso") == 1 and http.puts == []
    finally:
        c.FUSO_WINDOWS = guardado


def test_campo_por_canal_e_repetir_nao_grava():
    r = {f"/ISAPI/Streaming/channels/{n}01": "<maxFrameRate>0</maxFrameRate><Audio><enabled>true</enabled></Audio>"
         for n in (1, 2)}
    http = DvrFalso(r)
    assert rodar(http, "fps=1-2", "audio-off=1") == 0 and len(http.puts) == 3
    assert http.recursos["/ISAPI/Streaming/channels/101"] == \
        "<maxFrameRate>1500</maxFrameRate><Audio><enabled>false</enabled></Audio>"
    assert rodar(http, "fps=1-2", "audio-off=1") == 0 and len(http.puts) == 3


def test_simular_nao_grava():
    http = DvrFalso({"/ISAPI/Streaming/channels/101": "<maxFrameRate>0</maxFrameRate>"})
    assert rodar(http, "fps=1", simular=True) == 0 and http.puts == []


def test_falhas_sao_acusadas():
    stream = {"/ISAPI/Streaming/channels/101": "<maxFrameRate>0</maxFrameRate>"}
    assert rodar(DvrFalso(stream, mudo=True), "fps=1") == 1                    # 200 sem efeito
    assert rodar(DvrFalso(stream, recusar=lambda _: True), "fps=1") == 1       # 400
    assert rodar(DvrFalso(stream), "h265plus=1") == 1                          # campo nao existe
    http = DvrFalso(stream)
    assert rodar(http, "fps=5,6", "fps=1") == 1 and len(http.puts) == 1        # rota 403; a acao seguinte roda


def test_ntp():
    rota = "/ISAPI/System/time/ntpServers/1"
    http = DvrFalso({rota: f'<NTPServer version="2.0" {XMLNS}><id>1</id><hostName>a.ntp.br</hostName>'
                           "<synchronizeInterval>60</synchronizeInterval></NTPServer>"})
    assert rodar(http, "ntp") == 0
    assert XMLNS in http.recursos[rota] and "<ipAddress>216.239.35.0<" in http.recursos[rota]
    assert rodar(http, "ntp") == 0 and len(http.puts) == 1


def test_gravacao_so_nos_canais_pedidos_e_como_formulario():
    rota = "/ISAPI/ContentMgmt/record/tracks"
    http = DvrFalso({rota: "".join(f"<Track><id>{t}</id><ActionRecordingMode>AllEvent</ActionRecordingMode></Track>"
                                   for t in (101, 102, 201))})
    assert rodar(http, "gravacao=1") == 0
    assert c.modos_gravacao(http.recursos[rota]) == {"101": ["MOTION"], "102": ["AllEvent"], "201": ["AllEvent"]}
    assert http.puts[0][2].startswith("application/x-www-form-urlencoded")
    assert rodar(http, "gravacao=1") == 0 and len(http.puts) == 1


def test_video_loss_mantem_as_outras_acoes():
    v, g = "/ISAPI/System/Video/inputs/channels/6/videoLoss", "/ISAPI/Event/triggers/videoloss-6"
    http = DvrFalso({v: "<enabled>false</enabled>",
                     g: f"<EventTriggerNotificationList>{NOT.format('record')}</EventTriggerNotificationList>"})
    assert rodar(http, "videoloss-on=6") == 0
    assert http.recursos[v] == "<enabled>true</enabled>" and c.acoes_do_gatilho(http.recursos[g]) == ["center"]
    assert rodar(http, "videoloss-off=6") == 0
    assert http.recursos[v] == "<enabled>false</enabled>" and c.acoes_do_gatilho(http.recursos[g]) == []
    assert "<id>record</id>" in http.recursos[g]


def test_vbr():
    rota = "/ISAPI/Streaming/channels/101"
    http = DvrFalso({rota: "<videoQualityControlType>CBR</videoQualityControlType><constantBitRate>2048"
                           "</constantBitRate><vbrAverageCap>1440</vbrAverageCap>"})
    assert rodar(http, "vbr=1") == 0
    assert http.recursos[rota] == ("<videoQualityControlType>VBR</videoQualityControlType><vbrUpperCap>1536"
                                   "</vbrUpperCap><vbrAverageCap>1536</vbrAverageCap>")


def test_ddns_usa_o_corpo_da_tela_so_sem_usuario():
    rota = "/ISAPI/System/Network/DDNS/1"
    xml = f"<DDNS {XMLNS}><id>1</id><enabled>true</enabled><provider>p</provider><userName>{{}}</userName></DDNS>"
    http = DvrFalso({rota: xml.format("")}, recusar=lambda corpo: "xmlns" in corpo)
    assert rodar(http, "ddns-off") == 0 and len(http.puts) == 2
    http = DvrFalso({rota: xml.format("fulano")}, recusar=lambda corpo: "xmlns" in corpo)
    assert rodar(http, "ddns-off") == 1 and len(http.puts) == 1


def test_copia_anterior_sem_senha():
    assert "segredo" not in c.mascarar("<userName>segredo</userName><verificationCode a='1'>segredo</verificationCode>")
    rodar(DvrFalso({"/ISAPI/System/Network/EZVIZ": "<EZVIZ><enabled>true</enabled><verificationCode>segredo"
                                                   "</verificationCode></EZVIZ>"}), "p2p-off")
    pasta = os.path.join(c.PASTA, "999")
    copias = [open(os.path.join(pasta, a), encoding="utf-8").read() for a in os.listdir(pasta) if "p2p" in a]
    assert copias and "segredo" not in copias[0] and "<enabled>true</enabled>" in copias[0]


def test_gravacao_em_canal_que_nao_existe_falha_sem_gravar():
    http = DvrFalso({"/ISAPI/ContentMgmt/record/tracks":
                     "<Track><id>101</id><ActionRecordingMode>AllEvent</ActionRecordingMode></Track>"})
    assert rodar(http, "gravacao=9") == 1 and rodar(http, "gravacao=1,9") == 1 and http.puts == []


def test_gatilho_de_canal_passa_pela_trava():
    assert c.canais_da_acao(*c.ler_acao("gatilho=videoloss-8:nenhuma")) == [8]
    assert c.canais_da_acao(*c.ler_acao("gatilho=diskerror:beep+center")) == []
    assert falha(c.ler_acao, "gatilho=videoloss-8/x:nenhuma")


def test_releitura_falhou_avisa_que_pode_ter_mudado():
    http = DvrFalso({"/ISAPI/Streaming/channels/101": "<maxFrameRate>0</maxFrameRate>"})
    gravar = http.put

    def put_e_cai(url, **kw):
        r = gravar(url, **kw)
        http.recursos.clear()
        return r
    http.put = put_e_cai
    dvr = c.Dvr("999", http, "http://dvr", None, False)
    try:
        c.aplicar_isapi(dvr, "fps", "1")
        raise AssertionError("deveria falhar")
    except c.Falha as exc:
        assert "PODE TER MUDADO" in str(exc) and "nada feito" not in str(exc)


def test_vbr_teto_e_canal_recusado():
    xml = "{}<videoQualityControlType>CBR</videoQualityControlType><constantBitRate>1536</constantBitRate>"
    smart = "<SmartCodec><enabled>true</enabled></SmartCodec>"
    r = {c._STREAM.format(n=n): xml.format(smart if n == 2 else "") + f"<id>{n}</id>" for n in (1, 2, 3)}
    http = DvrFalso(r, recusar=lambda corpo: "<id>1</id>" in corpo)
    assert rodar(http, "vbr=1-3") == 1                       # o canal 1 recusa; 2 e 3 sao feitos
    assert "<vbrUpperCap>2048" in http.recursos[c._STREAM.format(n=2)]
    assert "<vbrUpperCap>1536" in http.recursos[c._STREAM.format(n=3)]


def test_agenda_24h():
    dias = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

    def track(tid, fim="00:00:00", ini="00:02:00", amanha=True):
        return f"<Track><id>{tid}</id>" + "".join(
            f"<ScheduleAction><id>{i}</id><ScheduleActionStartTime><DayOfWeek>{d}</DayOfWeek><TimeOfDay>{ini}</TimeOfDay>"
            f"</ScheduleActionStartTime><ScheduleActionEndTime><DayOfWeek>{dias[i % 7] if amanha else d}</DayOfWeek><TimeOfDay>{fim}</TimeOfDay>"
            "</ScheduleActionEndTime></ScheduleAction>" for i, d in enumerate(dias, 1)) + "</Track>"
    rota = "/ISAPI/ContentMgmt/record/tracks"
    http = DvrFalso({rota: track(101) + track(201)})
    assert rodar(http, "agenda-24h=1") == 0
    assert http.recursos[rota] == track(101).replace("00:02:00", "00:00:00") + track(201)   # so o canal pedido
    http = DvrFalso({rota: track(101, "23:59:00", "00:00:00", amanha=False)})
    assert rodar(http, "agenda-24h=1") == 0 and http.recursos[rota] == track(101, ini="00:00:00")
    http = DvrFalso({rota: track(101, "18:00:00")})
    assert rodar(http, "agenda-24h=1") == 1 and http.puts == []


def test_gravacao_evento_e_hora_ntp():
    rota, hora = "/ISAPI/ContentMgmt/record/tracks", "/ISAPI/System/time"
    t = "<Track><id>{}</id><ActionRecordingMode>CMR</ActionRecordingMode></Track>"
    http = DvrFalso({rota: t.format(101) + t.format(301), hora: "<timeMode>manual</timeMode><timeZone>CST+4:00:00</timeZone>"})
    assert rodar(http, "gravacao-evento=3", "hora-ntp") == 0
    assert http.recursos[rota] == t.format(101) + t.format(301).replace("CMR", "AllEvent")
    assert http.recursos[hora] == "<timeMode>NTP</timeMode><timeZone>CST+4:00:00</timeZone>"


def test_idioma_como_o_menu_escreve():
    rota = "/ISAPI/System/DeviceLanguage"
    for opcoes, fim, erro in (("English,BrazilianPortugues", "BrazilianPortugues", 0), ("English,Thai", "English", 1),
                              ("English,Portuguese", "Portuguese", 0)):
        http = DvrFalso({rota: "<language>English</language>", rota + "/capabilities": f'<language opt="{opcoes}">x</language>'})
        assert rodar(http, "idioma=Portuguese") == erro and http.recursos[rota] == f"<language>{fim}</language>"


def test_nome_com_caractere_especial():
    http = DvrFalso({"/ISAPI/System/Video/inputs/channels/13": "<name>CAMERA 13</name>"})
    assert rodar(http, "nome-canal=13:Sala A & B") == 0
    assert http.recursos["/ISAPI/System/Video/inputs/channels/13"] == "<name>Sala A &amp; B</name>"


def test_intelbras():
    tabelas = {"ChannelTitle": [{"Name": "CAM 1", "x": 1}, {"Name": "CAM 2"}], "General": {"MachineName": "MHDX", "y": 2}}

    def chamar(metodo, params):
        if metodo.endswith("setConfig"):
            tabelas[params["name"]] = params["table"]
            return {"result": True}
        return {"params": {"table": tabelas[params["name"]]}}

    def aplicar(simular):
        return lambda n, v: c.aplicar_rpc2("999", chamar, simular, n, v)
    assert c.executar([("nome-canal", "1:Camera 01")], aplicar(True)) == 0
    assert tabelas["ChannelTitle"][0]["Name"] == "CAM 1"
    assert c.executar([("nome-canal", "1:Camera 01"), ("nome", "CB - 1")], aplicar(False)) == 0
    assert tabelas["ChannelTitle"] == [{"Name": "Camera 01", "x": 1}, {"Name": "CAM 2"}]
    assert tabelas["General"] == {"MachineName": "CB - 1", "y": 2}
    assert c.executar([("vbr", "1"), ("nome-canal", "9:x")], aplicar(False)) == 2


class Rpc2Falso:
    def __init__(self, tabelas, ao_gravar=lambda t: t):
        self.t, self.ao_gravar, self.gravacoes = tabelas, ao_gravar, 0

    def __call__(self, metodo, params):
        if metodo.endswith("setConfig"):
            self.gravacoes += 1
            self.t[params["name"]] = self.ao_gravar(copy.deepcopy(params["table"]))
            return {"result": True}
        return {"params": {"table": copy.deepcopy(self.t[params["name"]])}}

    def rodar(self, *acoes, simular=False):
        return c.executar([c.ler_acao(a) for a in acoes], lambda n, v: c.aplicar_rpc2("999", self, simular, n, v))


def _tabelas_intelbras():
    video = {"BitRate": 512, "BitRateControl": "VBR", "FPS": 25, "GOP": 50, "Compression": "H.265"}
    dia = ["6 00:00:00-24:00:00", "1 00:00:00-24:00:00"]
    widget = {"TimeTitle": {"Rect": [5000, 200, 8000, 900]}, "ChannelTitle": {"Rect": [100, 7400, 1900, 7800]},
              "PictureTitle": {"EncodeBlend": True}}
    return json.loads(json.dumps({   # JSON: cada canal com o seu objeto, como no DVR
        "Encode": [{"MainFormat": [{"Video": video}] * 3}, {"MainFormat": [{"Video": video}] * 3}, None],
        "NTP": {"Enable": True, "Address": "a.ntp.br", "Port": 123, "UpdatePeriod": 5, "TimeZone": 24,
                "TimeZoneDesc": "Asuncion", "ServerList": [{"Address": "a.ntp.br", "Enable": True, "Port": 123}]},
        "T2UServer": [{"Enable": True, "VerifyPwd": "segredo"}], "AICoding": [{"Enable": False}] * 2, "LossDetect": [{"Enable": True, "x": 1}] * 2,
        "RecordMode": [{"Mode": 0}] * 2, "Record": [{"TimeSection": [dia] * 8}] * 2, "VideoWidget": [widget] * 2}))


def test_intelbras_configuracoes():
    d = Rpc2Falso(_tabelas_intelbras())
    acoes = ("ntp", "fuso", "p2p-off", "fps=2", "media=2", "gravacao=2", "videoloss-off=2", "posicao-data=2",
             "posicao-nome=2", "marca-off=2", "codec-ia=2")
    antes = copy.deepcopy(d.t)
    assert d.rodar(*acoes, simular=True) == 0 and d.gravacoes == 0 and d.t == antes
    assert d.rodar(*acoes) == 0
    for config in ("Encode", "LossDetect", "Record", "VideoWidget"):
        assert d.t[config][0] == antes[config][0]                                    # canal 1 intacto
    perfis = [f["Video"] for f in d.t["Encode"][1]["MainFormat"]]
    assert perfis[1] == {"BitRate": 1536, "BitRateControl": "CBR", "FPS": 15, "GOP": 30, "Compression": "H.265"}
    assert perfis[0]["BitRate"] == perfis[2]["BitRate"] == 512                        # so o perfil Movimento
    assert d.t["NTP"]["TimeZoneDesc"] == "Georgetown" and d.t["NTP"]["ServerList"][0]["Address"] == c.NTP_SERVIDOR
    assert d.t["T2UServer"] == [{"Enable": False, "VerifyPwd": "segredo"}]
    dias = d.t["Record"][1]["TimeSection"]
    assert dias[:7] == [["2 00:00:00-24:00:00", "0 00:00:00-24:00:00"]] * 7 and dias[7][0].startswith("6 ")
    assert d.t["AICoding"] == [{"Enable": False}, {"Enable": True}]
    assert d.t["LossDetect"][1] == {"Enable": False, "x": 1}
    assert d.t["VideoWidget"][1]["TimeTitle"]["Rect"] == list(c.RECT_DATA)
    assert d.t["VideoWidget"][1]["ChannelTitle"]["Rect"] == list(c.RECT_NOME)
    assert checar.regra_marca_dagua(d.t["VideoWidget"][1]) == checar.PADRAO
    assert checar.regra_marca_dagua(d.t["VideoWidget"][0]).startswith("ligada")
    feitas = d.gravacoes
    assert d.rodar(*acoes) == 0 and d.gravacoes == feitas                             # repetir nao grava


def test_posicao_do_texto():
    pos = checar._posicao
    assert pos({"Rect": [186, 7282, 8192, 8192]}) == "inf-esq"     # caixa da largura da tela
    assert pos({"Rect": [3910, 372, 8192, 1282]}) == "sup-dir"
    assert pos({"Rect": list(c.RECT_DATA)}) == "sup-esq" and pos({"Rect": list(c.RECT_NOME)}) == "inf-dir"
    d = Rpc2Falso(_tabelas_intelbras())
    d.t["VideoWidget"][0]["ChannelTitle"]["Rect"] = [186, 7282, 8192, 8192]
    assert d.rodar("posicao-nome=1") == 0 and d.t["VideoWidget"][0]["ChannelTitle"]["Rect"] == list(c.RECT_NOME)


def test_intelbras_falhas():
    assert Rpc2Falso(_tabelas_intelbras(), lambda t: _tabelas_intelbras()["Encode"]).rodar("fps=1") == 1   # sem efeito
    d = Rpc2Falso(_tabelas_intelbras())
    d.t["Record"][0]["TimeSection"] = [["2 08:00:00-18:00:00"]] * 8
    assert d.rodar("fps=3", "fps=9", "gravacao=1", "idioma=Portuguese") == 4 and d.gravacoes == 0
    d.t["AICoding"] = None   # modelo sem codec de inteligencia
    assert d.rodar("codec-ia=1") == 1 and d.gravacoes == 0
    assert rodar(DvrFalso({}), "posicao-data=1") == 1                                 # so Intelbras


def test_intelbras_copia_sem_senha():
    Rpc2Falso(_tabelas_intelbras()).rodar("p2p-off")
    pasta = os.path.join(c.PASTA, "999")
    textos = [open(os.path.join(pasta, a), encoding="utf-8").read() for a in os.listdir(pasta)]
    assert any('"VerifyPwd": "***"' in x for x in textos) and not any("segredo" in x for x in textos)


if __name__ == "__main__":
    for nome, fn in list(globals().items()):
        if nome.startswith("test_"):
            fn()
            print("ok ", nome)
