"""
sondar_dvr.py - Sondagem multi-protocolo de gravador de video (Hermes)
======================================================================
Identifica a familia de protocolo de um DVR/NVR desconhecido SEM alterar
nada no equipamento (so faz GET/POST de leitura e RTSP DESCRIBE).

Uso:
    python sondar_dvr.py 10.99.19.40 -u admin -s <senha>
    python sondar_dvr.py 10.99.19.40 -u admin -s <senha> --portas 80,8080,85

Saida: relatorio ASCII. Copie e cole inteiro no chat.

Requisitos: requests (ja instalado no Hermes).
"""

import argparse
import base64
import hashlib
import os
import re
import socket
import sys
import uuid
from datetime import datetime, timezone

try:
    import requests
    from requests.auth import HTTPBasicAuth, HTTPDigestAuth
except ImportError:
    print("ERRO: pip install requests")
    sys.exit(1)

requests.packages.urllib3.disable_warnings()

TIMEOUT = 6
SEP = "-" * 70

PORTAS_PADRAO = [80, 8080, 443, 8443, 85, 8000, 554, 8554, 34567, 37777, 9000, 8899]

# Portas que valem tentar HTTP
PORTAS_HTTP = {80, 8080, 443, 8443, 85, 8000, 9000, 8899}


def log(msg=""):
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"))
    sys.stdout.flush()


def titulo(txt):
    log("\n" + SEP)
    log("  " + txt)
    log(SEP)


# ---------------------------------------------------------------------------
# 1. Varredura de portas
# ---------------------------------------------------------------------------

def scan_portas(ip, portas):
    abertas = []
    for p in portas:
        try:
            with socket.create_connection((ip, p), timeout=2.5):
                abertas.append(p)
                log("  [ABERTA ] %-6d" % p)
        except Exception:
            log("  [fechada] %-6d" % p)
    return abertas


# ---------------------------------------------------------------------------
# 2. Banner HTTP
# ---------------------------------------------------------------------------

def banner_http(ip, porta):
    esquema = "https" if porta in (443, 8443) else "http"
    url = "%s://%s:%d/" % (esquema, ip, porta)
    try:
        r = requests.get(url, timeout=TIMEOUT, verify=False, allow_redirects=False)
    except Exception as e:
        log("  %s -> ERRO %s: %s" % (url, type(e).__name__, e))
        return None
    log("  %s -> HTTP %s" % (url, r.status_code))
    for h in ("Server", "Location", "WWW-Authenticate", "Set-Cookie", "X-Frame-Options"):
        if h in r.headers:
            log("      %-18s: %s" % (h, r.headers[h][:160]))
    txt = r.text[:4000] if r.text else ""
    m = re.search(r"<title[^>]*>(.*?)</title>", txt, re.I | re.S)
    if m:
        log("      %-18s: %s" % ("<title>", m.group(1).strip()[:120]))
    # pistas no HTML
    pistas = []
    for chave in ("uniview", "ultra 265", "ultra265", "LAPI", "hikvision", "isapi",
                  "dahua", "RPC2", "xiongmai", "NetSurveillance", "OCX", "webplugin",
                  "intelbras", "tvt", "provision", "milesight", "vivotek", "inpex",
                  "ipx", "goolink", "dvrocx", "activex"):
        if chave.lower() in txt.lower():
            pistas.append(chave)
    if pistas:
        log("      %-18s: %s" % ("pistas no HTML", ", ".join(sorted(set(pistas)))))
    return r


# ---------------------------------------------------------------------------
# 3. Probes por familia de protocolo
# ---------------------------------------------------------------------------

def _tenta(nome, metodo, url, usuario, senha, **kw):
    """Tenta sem auth, com Basic e com Digest. Retorna (status, corpo)."""
    resultados = []
    tentativas = [("sem-auth", None),
                  ("Basic", HTTPBasicAuth(usuario, senha)),
                  ("Digest", HTTPDigestAuth(usuario, senha))]
    melhor = None
    for rotulo, auth in tentativas:
        try:
            r = requests.request(metodo, url, auth=auth, timeout=TIMEOUT,
                                 verify=False, **kw)
        except Exception as e:
            resultados.append("%s=ERRO(%s)" % (rotulo, type(e).__name__))
            continue
        resultados.append("%s=%d" % (rotulo, r.status_code))
        if rotulo == "sem-auth" and "WWW-Authenticate" in r.headers:
            resultados.append("WWW-Auth:%s" % r.headers["WWW-Authenticate"][:90])
        if r.status_code == 200 and melhor is None:
            melhor = (rotulo, r)
        if r.status_code == 404:
            break
    marca = "  OK  " if melhor else "      "
    log("%s%-34s %s" % (marca, nome, "  ".join(resultados)))
    if melhor:
        rotulo, r = melhor
        corpo = (r.text or "")[:900]
        log("        via %s | Content-Type: %s" % (rotulo, r.headers.get("Content-Type", "?")))
        for linha in corpo.splitlines()[:25]:
            if linha.strip():
                log("        | " + linha.strip()[:150])
    return melhor


def probe_isapi(ip, porta, u, s):
    base = "http://%s:%d" % (ip, porta)
    _tenta("ISAPI deviceInfo", "GET", base + "/ISAPI/System/deviceInfo", u, s)
    _tenta("ISAPI capabilities", "GET", base + "/ISAPI/System/capabilities", u, s)


def probe_dahua(ip, porta, u, s):
    base = "http://%s:%d" % (ip, porta)
    _tenta("Dahua CGI getSystemInfo", "GET",
           base + "/cgi-bin/magicBox.cgi?action=getSystemInfo", u, s)
    _tenta("Dahua CGI getDeviceType", "GET",
           base + "/cgi-bin/magicBox.cgi?action=getDeviceType", u, s)
    # RPC2_Login (handshake, passo 1 apenas)
    try:
        r = requests.post(base + "/RPC2_Login",
                          json={"method": "global.login",
                                "params": {"userName": u, "password": "",
                                           "clientType": "Web3.0"}, "id": 1},
                          headers={"Content-Type": "application/json"},
                          timeout=TIMEOUT)
        ok = "  OK  " if r.status_code == 200 else "      "
        log("%s%-34s %d  %s" % (ok, "Dahua RPC2_Login", r.status_code, (r.text or "")[:220]))
    except Exception as e:
        log("      %-34s ERRO %s" % ("Dahua RPC2_Login", type(e).__name__))


def probe_uniview_lapi(ip, porta, u, s):
    base = "http://%s:%d" % (ip, porta)
    _tenta("Uniview LAPI DeviceBasicInfo", "GET",
           base + "/LAPI/V1.0/System/DeviceBasicInfo", u, s)
    _tenta("Uniview LAPI Channels", "GET",
           base + "/LAPI/V1.0/Channels", u, s)
    _tenta("Uniview LAPI DiskList", "GET",
           base + "/LAPI/V1.0/Storage/DiskList", u, s)
    _tenta("Uniview LAPI (V2) DevBasicInfo", "GET",
           base + "/LAPI/V2.0/System/DeviceBasicInfo", u, s)


def probe_xiongmai(ip, porta, u, s):
    base = "http://%s:%d" % (ip, porta)
    _tenta("XM/Hi3510 param.cgi", "GET",
           base + "/cgi-bin/hi3510/param.cgi?cmd=getserverinfo", u, s)
    _tenta("XM webs/ device.rsp", "GET",
           base + "/device.rsp?opt=sys&cmd=get", u, s)


def probe_generico_cgi(ip, porta, u, s):
    base = "http://%s:%d" % (ip, porta)
    _tenta("TVT/generic queryDeviceInfo", "GET",
           base + "/cgi-bin/main-cgi?json={\"cmd\":\"queryDeviceInfo\"}", u, s)
    _tenta("Web API /api/system/deviceInfo", "GET",
           base + "/api/system/deviceInfo", u, s)


# ---------------------------------------------------------------------------
# 4. ONVIF
# ---------------------------------------------------------------------------

ONVIF_PATHS = ["/onvif/device_service", "/onvif/device", "/onvif/services",
               "/onvif/Device", "/device_service"]


def _ws_security(usuario, senha):
    nonce = os.urandom(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest = base64.b64encode(
        hashlib.sha1(nonce + created.encode() + senha.encode()).digest()
    ).decode()
    return """<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
<UsernameToken><Username>%s</Username>
<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">%s</Password>
<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">%s</Nonce>
<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">%s</Created>
</UsernameToken></Security></s:Header>""" % (
        usuario, digest, base64.b64encode(nonce).decode(), created)


def probe_onvif(ip, porta, u, s):
    corpo = ("""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">%s
<s:Body><GetDeviceInformation xmlns="http://www.onvif.org/ver10/device/wsdl"/></s:Body>
</s:Envelope>""" % _ws_security(u, s))
    hdrs = {"Content-Type": "application/soap+xml; charset=utf-8"}
    achou = False
    for path in ONVIF_PATHS:
        url = "http://%s:%d%s" % (ip, porta, path)
        try:
            r = requests.post(url, data=corpo.encode("utf-8"), headers=hdrs,
                              timeout=TIMEOUT)
        except Exception as e:
            continue
        if r.status_code == 404:
            continue
        ok = "  OK  " if r.status_code == 200 else "      "
        log("%s%-34s %d" % (ok, "ONVIF " + path, r.status_code))
        txt = r.text or ""
        for tag in ("Manufacturer", "Model", "FirmwareVersion", "SerialNumber",
                    "HardwareId", "faultstring", "Text"):
            for m in re.finditer(r"<[^>]*%s[^>]*>([^<]{1,120})</" % tag, txt):
                log("        %-16s: %s" % (tag, m.group(1).strip()))
        if r.status_code == 200:
            achou = True
    if not achou:
        log("      ONVIF: nenhum endpoint respondeu 200 na porta %d" % porta)
    return achou


def probe_onvif_media(ip, porta, u, s):
    """Pede os perfis e as URIs de stream via ONVIF Media."""
    corpo = ("""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">%s
<s:Body><GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/></s:Body>
</s:Envelope>""" % _ws_security(u, s))
    hdrs = {"Content-Type": "application/soap+xml; charset=utf-8"}
    for path in ["/onvif/media_service", "/onvif/Media", "/onvif/media",
                 "/onvif/device_service"]:
        url = "http://%s:%d%s" % (ip, porta, path)
        try:
            r = requests.post(url, data=corpo.encode("utf-8"), headers=hdrs,
                              timeout=TIMEOUT)
        except Exception:
            continue
        if r.status_code != 200:
            continue
        log("  OK  ONVIF GetProfiles em %s" % path)
        tokens = re.findall(r'token="([^"]+)"', r.text or "")
        log("        tokens: %s" % ", ".join(tokens[:12]))
        # tenta GetStreamUri do primeiro token
        if tokens:
            uri_body = ("""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">%s
<s:Body><GetStreamUri xmlns="http://www.onvif.org/ver10/media/wsdl">
<StreamSetup><Stream xmlns="http://www.onvif.org/ver10/schema">RTP-Unicast</Stream>
<Transport xmlns="http://www.onvif.org/ver10/schema"><Protocol>RTSP</Protocol></Transport>
</StreamSetup><ProfileToken>%s</ProfileToken></GetStreamUri></s:Body></s:Envelope>"""
                        % (_ws_security(u, s), tokens[0]))
            try:
                r2 = requests.post(url, data=uri_body.encode("utf-8"),
                                   headers=hdrs, timeout=TIMEOUT)
                for m in re.finditer(r"<[^>]*Uri[^>]*>(rtsp[^<]+)</", r2.text or ""):
                    log("        STREAM URI: %s" % m.group(1))
            except Exception:
                pass
        return True
    return False


# ---------------------------------------------------------------------------
# 5. RTSP
# ---------------------------------------------------------------------------

RTSP_PATHS = [
    "/unicast/c1/s0/live",                     # Uniview main
    "/unicast/c1/s1/live",                     # Uniview sub
    "/media/video1",                           # Uniview/ONVIF generico
    "/Streaming/Channels/101",                 # Hikvision main
    "/Streaming/Channels/102",                 # Hikvision sub
    "/cam/realmonitor?channel=1&subtype=0",    # Dahua/Intelbras main
    "/cam/realmonitor?channel=1&subtype=1",    # Dahua/Intelbras sub
    "/h264/ch01/main/av_stream",               # generico
    "/h264/ch1/main/av_stream",
    "/live/ch00_0",                            # XiongMai
    "/profile1",
    "/stream1",
    "/ch01/0",
    "/1",
]


def _digest_rtsp(usuario, senha, metodo, uri, cabecalho):
    def val(chave):
        m = re.search(r'%s="([^"]*)"' % chave, cabecalho)
        return m.group(1) if m else ""
    realm, nonce = val("realm"), val("nonce")
    if not realm:
        return None
    ha1 = hashlib.md5(("%s:%s:%s" % (usuario, realm, senha)).encode()).hexdigest()
    ha2 = hashlib.md5(("%s:%s" % (metodo, uri)).encode()).hexdigest()
    resp = hashlib.md5(("%s:%s:%s" % (ha1, nonce, ha2)).encode()).hexdigest()
    return ('Digest username="%s", realm="%s", nonce="%s", uri="%s", response="%s"'
            % (usuario, realm, nonce, uri, resp))


def rtsp_describe(ip, porta, path, usuario, senha):
    uri = "rtsp://%s:%d%s" % (ip, porta, path)
    try:
        sk = socket.create_connection((ip, porta), timeout=5)
    except Exception as e:
        return "ERRO-CONEXAO(%s)" % type(e).__name__, ""
    try:
        sk.settimeout(5)

        def envia(auth_hdr=None, cseq=1):
            req = "DESCRIBE %s RTSP/1.0\r\nCSeq: %d\r\nUser-Agent: HermesProbe\r\nAccept: application/sdp\r\n" % (uri, cseq)
            if auth_hdr:
                req += "Authorization: %s\r\n" % auth_hdr
            req += "\r\n"
            sk.sendall(req.encode())
            dados = b""
            try:
                while b"\r\n\r\n" not in dados and len(dados) < 8192:
                    ch = sk.recv(4096)
                    if not ch:
                        break
                    dados += ch
            except socket.timeout:
                pass
            return dados.decode("utf-8", "replace")

        r1 = envia()
        linha1 = r1.split("\r\n")[0] if r1 else "(vazio)"
        if "401" in linha1:
            m = re.search(r"WWW-Authenticate:\s*(.*)", r1, re.I)
            cab = m.group(1) if m else ""
            if "Digest" in cab:
                auth = _digest_rtsp(usuario, senha, "DESCRIBE", uri, cab)
            else:
                auth = "Basic " + base64.b64encode(
                    ("%s:%s" % (usuario, senha)).encode()).decode()
            if auth:
                r2 = envia(auth, 2)
                linha1 = r2.split("\r\n")[0] if r2 else "(vazio)"
                r1 = r2
        sdp = ""
        if "200 OK" in linha1:
            corpo = r1.split("\r\n\r\n", 1)
            if len(corpo) > 1:
                sdp = " | ".join(l for l in corpo[1].splitlines()
                                 if l.startswith(("m=", "a=rtpmap", "a=control")))[:200]
        return linha1, sdp
    finally:
        try:
            sk.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Sondagem multi-protocolo de DVR/NVR")
    ap.add_argument("ip")
    ap.add_argument("-u", "--user", default="admin")
    ap.add_argument("-s", "--senha", default="")
    ap.add_argument("--portas", default="",
                    help="lista extra separada por virgula, ex: 80,8080,85")
    args = ap.parse_args()

    portas = list(PORTAS_PADRAO)
    if args.portas:
        for p in args.portas.split(","):
            p = p.strip()
            if p.isdigit() and int(p) not in portas:
                portas.append(int(p))
    portas.sort()

    log("=" * 70)
    log("  SONDAGEM HERMES  |  alvo %s  |  usuario '%s'" % (args.ip, args.user))
    log("  %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    log("=" * 70)

    titulo("1. PORTAS TCP")
    abertas = scan_portas(args.ip, portas)
    if not abertas:
        log("\nNenhuma porta aberta. Verifique IP/rota/firewall.")
        return

    http_abertas = [p for p in abertas if p in PORTAS_HTTP]

    titulo("2. BANNER HTTP")
    for p in http_abertas:
        banner_http(args.ip, p)

    for p in http_abertas:
        if p in (443, 8443):
            continue
        titulo("3. PROBES DE PROTOCOLO NA PORTA %d" % p)
        log("-- ISAPI (Hikvision / JFL) --")
        probe_isapi(args.ip, p, args.user, args.senha)
        log("-- RPC2 / CGI (Dahua / Intelbras) --")
        probe_dahua(args.ip, p, args.user, args.senha)
        log("-- LAPI (Uniview / OEM Uniview) --")
        probe_uniview_lapi(args.ip, p, args.user, args.senha)
        log("-- XiongMai / Hi3510 --")
        probe_xiongmai(args.ip, p, args.user, args.senha)
        log("-- Outros CGI --")
        probe_generico_cgi(args.ip, p, args.user, args.senha)
        log("-- ONVIF --")
        probe_onvif(args.ip, p, args.user, args.senha)
        probe_onvif_media(args.ip, p, args.user, args.senha)

    portas_rtsp = [p for p in abertas if p in (554, 8554)] or [554]
    for pr in portas_rtsp:
        titulo("4. RTSP DESCRIBE NA PORTA %d" % pr)
        for path in RTSP_PATHS:
            linha, sdp = rtsp_describe(args.ip, pr, path, args.user, args.senha)
            marca = "  OK  " if "200 OK" in linha else "      "
            log("%s%-42s %s" % (marca, path, linha))
            if sdp:
                log("        %s" % sdp)

    titulo("FIM - copie TODO este relatorio e cole no chat")


if __name__ == "__main__":
    main()
