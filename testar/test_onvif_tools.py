"""
test_onvif_tools.py — testes offline do modulo ONVIF (sem tocar em rede)
=======================================================================
Fixtures reproduzem as respostas REAIS do INPEX IPX-NVR3008DP
(firmware NVR-B3801.19.15.200522), capturadas em 2026-08-06.

    python testar/test_onvif_tools.py
"""

import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))

import onvif_tools as O

_falhas = []


def check(nome, obtido, esperado):
    if obtido == esperado:
        print("  OK    %-52s %r" % (nome, obtido))
    else:
        print("  FALHA %-52s obtido=%r esperado=%r" % (nome, obtido, esperado))
        _falhas.append(nome)


def check_true(nome, cond, detalhe=""):
    if cond:
        print("  OK    %-52s %s" % (nome, detalhe))
    else:
        print("  FALHA %-52s %s" % (nome, detalhe))
        _falhas.append(nome)


# ---------------------------------------------------------------------------
# Fixtures — respostas reais do equipamento
# ---------------------------------------------------------------------------

RESP_DEVICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope"
 xmlns:tds="http://www.onvif.org/ver10/device/wsdl">
<env:Body><tds:GetDeviceInformationResponse>
<tds:Manufacturer>NONE</tds:Manufacturer>
<tds:Model>IPX-NVR3008DP</tds:Model>
<tds:FirmwareVersion>NVR-B3801.19.15.200522</tds:FirmwareVersion>
<tds:SerialNumber>210235U0633229000051</tds:SerialNumber>
<tds:HardwareId>1</tds:HardwareId>
</tds:GetDeviceInformationResponse></env:Body></env:Envelope>"""

# ATENCAO: UTC 12:12:09 e LOCAL 08:12:09 -- Manaus UTC-4.
RESP_DATETIME = """<?xml version="1.0" encoding="UTF-8"?>
<env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope"
 xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
 xmlns:tt="http://www.onvif.org/ver10/schema">
<env:Body><tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime>
<tt:DateTimeType>NTP</tt:DateTimeType>
<tt:DaylightSavings>false</tt:DaylightSavings>
<tt:TimeZone><tt:TZ>AST4</tt:TZ></tt:TimeZone>
<tt:UTCDateTime>
  <tt:Time><tt:Hour>12</tt:Hour><tt:Minute>12</tt:Minute><tt:Second>9</tt:Second></tt:Time>
  <tt:Date><tt:Year>2026</tt:Year><tt:Month>8</tt:Month><tt:Day>6</tt:Day></tt:Date>
</tt:UTCDateTime>
<tt:LocalDateTime>
  <tt:Time><tt:Hour>8</tt:Hour><tt:Minute>12</tt:Minute><tt:Second>9</tt:Second></tt:Time>
  <tt:Date><tt:Year>2026</tt:Year><tt:Month>8</tt:Month><tt:Day>6</tt:Day></tt:Date>
</tt:LocalDateTime>
</tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse></env:Body></env:Envelope>"""

RESP_FAULT_AUTH = """<?xml version="1.0" encoding="UTF-8"?>
<env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope">
<env:Body><env:Fault><env:Code><env:Value>env:Sender</env:Value>
<env:Subcode><env:Value>ter:NotAuthorized</env:Value></env:Subcode></env:Code>
<env:Reason><env:Text xml:lang="en">Sender not Authorized</env:Text></env:Reason>
</env:Fault></env:Body></env:Envelope>"""

RESP_VIDEO_SOURCES = "".join(
    '<trt:VideoSources token="00%d00"><tt:Resolution><tt:Width>1920</tt:Width>'
    '<tt:Height>1080</tt:Height></tt:Resolution></trt:VideoSources>' % n
    for n in range(1, 9)
)


# ---------------------------------------------------------------------------
print("\n== extracao de tags ==")
check("Model", O._tag1(RESP_DEVICE_INFO, "Model"), "IPX-NVR3008DP")
check("SerialNumber", O._tag1(RESP_DEVICE_INFO, "SerialNumber"),
      "210235U0633229000051")
check("FirmwareVersion", O._tag1(RESP_DEVICE_INFO, "FirmwareVersion"),
      "NVR-B3801.19.15.200522")
# "Model" nao pode casar dentro de outra tag; "Day" nao pode casar DaylightSavings
check("Day nao casa DaylightSavings", O._tag1(RESP_DATETIME, "Day"), "6")

print("\n== deteccao de falha de autenticacao ==")
check("fault auth detectado", O._tem_falha_auth(RESP_FAULT_AUTH), True)
check("resposta boa nao e falha", O._tem_falha_auth(RESP_DEVICE_INFO), False)

print("\n== data/hora: LOCAL, nunca UTC (armadilha no3) ==")
dt = O._parse_datetime(RESP_DATETIME)
check("datetime local", dt, datetime(2026, 8, 6, 8, 12, 9))
check_true("nao pegou o UTC (12h)", dt is not None and dt.hour == 8,
           "hour=%s" % (dt.hour if dt else None))
check("sem bloco local -> None", O._parse_datetime("<a>x</a>"), None)
check("resposta vazia -> None", O._parse_datetime(""), None)

print("\n== contagem de canais ==")
import re as _re
check("8 tokens distintos",
      len(dict.fromkeys(_re.findall(r'token="([^"]+)"', RESP_VIDEO_SOURCES))), 8)

print("\n== URLs RTSP (padrao Uniview) ==")
check("c1 main sem credencial",
      O.url_rtsp("10.0.0.5", 554, 1),
      "rtsp://10.0.0.5:554/unicast/c1/s0/live")
check("c8 sub sem credencial",
      O.url_rtsp("10.0.0.5", 554, 8, sub=True),
      "rtsp://10.0.0.5:554/unicast/c8/s1/live")
# senha com @ e / precisa ser percent-encoded ou o ffmpeg corta a URL errado
check("senha com @ escapada",
      O.url_rtsp("10.0.0.5", 554, 2, "admin", "@Exemplo123", sub=True),
      "rtsp://admin:%40Exemplo123@10.0.0.5:554/unicast/c2/s1/live")
check("senha com / escapada",
      O.url_rtsp("10.0.0.5", 554, 1, "admin", "a/b"),
      "rtsp://admin:a%2Fb@10.0.0.5:554/unicast/c1/s0/live")

print("\n== WS-Security ==")
cab = O._ws_security("admin", "@Exemplo123")
check_true("tem UsernameToken", "<Username>admin</Username>" in cab)
check_true("tem PasswordDigest", "PasswordDigest" in cab)
check_true("nonce muda a cada chamada",
           O._ws_security("admin", "x") != O._ws_security("admin", "x"))

print("\n== envelope SOAP ==")
env = O._envelope('<GetDeviceInformation xmlns="%s"/>' % O.NS_DEVICE,
                  "admin", "senha").decode()
check_true("envelope bem formado",
           env.startswith("<?xml") and env.endswith("</s:Envelope>"))
check_true("Header antes de Body", env.index("s:Header") < env.index("s:Body"))

print("\n== porta padrao ==")
check("porta HTTP e 80, nao 8080", O.PORTA_HTTP_PADRAO, 80)

print("\n" + "=" * 62)
if _falhas:
    print("  %d TESTE(S) FALHARAM: %s" % (len(_falhas), ", ".join(_falhas)))
    sys.exit(1)
print("  TODOS OS TESTES PASSARAM")
print("=" * 62)
