"""
onvif_tools.py — Acesso a gravadores via ONVIF + RTSP (Hermes)
===============================================================
Terceira familia de protocolo do Hermes, ao lado de ISAPI (Hikvision/JFL) e
RPC2 (Intelbras/Dahua). Usada por gravadores que NAO expoem API proprietaria
utilizavel — hoje o INPEX IPX-NVR3008DP (OEM Uniview).

Por que ONVIF e nao a API do fabricante
---------------------------------------
Sondagem ao vivo do IPX-NVR3008DP (firmware NVR-B3801.19.15.200522,
serial 210235U..., realm digest "NVRDVR") mostrou:

  * /ISAPI/*            -> 404  (nao e Hikvision/JFL)
  * /RPC2_Login, CGI    -> 404  (nao e Dahua/Intelbras)
  * /LAPI/V1.0/*        -> VIVO. Em ago/2026 eu concluira que estava "morto"
                           porque tudo dava 599 "Common Error" -- mas 599 aqui
                           e a resposta para ROTA INEXISTENTE, e eu estava
                           chutando nomes errados. Os caminhos reais sairam dos
                           bundles JS da UI (ver secao LAPI mais abaixo) e
                           entregam disco, gravacao e capacidades.
  * ONVIF               -> 200 em GetDeviceInformation, GetCapabilities,
                           GetVideoSources, GetSystemDateAndTime, GetProfiles
                           e GetStreamUri. Valida credencial (senha errada
                           retorna HTTP 400 "Sender not Authorized").
  * RTSP 554            -> rtsp://IP:554/unicast/c<N>/s0/live  (mainstream)
                           rtsp://IP:554/unicast/c<N>/s1/live  (substream)
                           H.265 + PCMU, autenticacao Digest.

ARMADILHAS (medidas em campo — nao remova sem testar)
-----------------------------------------------------
1. A porta HTTP e 80, NAO 8080. Isso contraria a convencao nº1 do CLAUDE.md,
   que vale para Hikvision/JFL/Intelbras. Use `PORTA_HTTP_PADRAO` daqui.
2. O equipamento DERRUBA conexoes sob rajada de requisicoes (ConnectTimeout /
   ConnectionError intermitentes). Por isso: header `Connection: close`,
   uma tentativa de retry com pausa, e nunca paralelizar chamadas ao mesmo IP.
3. GetSystemDateAndTime devolve DOIS blocos: UTCDateTime e LocalDateTime.
   Ler o LOCAL — o UTC vai enganar em 4 horas na timezone de Manaus.
4. O video e H.265. O ffmpeg do HLS ja transcodifica para libx264, entao o
   player nao muda; mas capturas diretas precisam de build com HEVC.
5. HTTP 599 "Common Error" = rota inexistente, nao defeito. Se um endpoint novo
   der 599, o nome esta errado -- confira a lista extraida do JS da UI.
6. Quatro rotas TRAVAM o socket ate o timeout em vez de responder: ver
   LAPI_ENDPOINTS_QUE_TRAVAM. Nunca chamar no caminho do monitor.
7. RemainCapacity=0 e o estado NORMAL de um gravador (enche e sobrescreve).

Sem dependencias novas: usa apenas requests + stdlib.
"""

import base64
import hashlib
import os
import re
import socket
import time
from datetime import datetime

import requests

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

PORTA_HTTP_PADRAO = 80      # ver armadilha nº1
PORTA_RTSP_PADRAO = 554
TIMEOUT           = 8
RETRY_PAUSA       = 1.0     # ver armadilha nº2

# Caminhos SOAP. A ordem importa: o primeiro que responder 200 vence.
# ATENCAO: "/onvif/Device" (D maiusculo) responde 400 neste firmware — fora.
PATHS_DEVICE = ("/onvif/device_service", "/onvif/device", "/onvif/services")
PATHS_MEDIA  = ("/onvif/media_service", "/onvif/media", "/onvif/device_service")

NS_DEVICE = "http://www.onvif.org/ver10/device/wsdl"
NS_MEDIA  = "http://www.onvif.org/ver10/media/wsdl"

_HDRS = {
    "Content-Type": "application/soap+xml; charset=utf-8",
    "Connection":   "close",
}


# ---------------------------------------------------------------------------
# SOAP / WS-Security
# ---------------------------------------------------------------------------

def _ws_security(usuario: str, senha: str) -> str:
    """Cabecalho WS-UsernameToken com PasswordDigest (sha1(nonce+created+senha))."""
    nonce   = os.urandom(16)
    created = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest  = base64.b64encode(
        hashlib.sha1(nonce + created.encode() + (senha or "").encode()).digest()
    ).decode()
    return (
        '<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
        '<UsernameToken><Username>{u}</Username>'
        '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{d}</Password>'
        '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{n}</Nonce>'
        '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{c}</Created>'
        '</UsernameToken></Security></s:Header>'
    ).format(u=usuario or "", d=digest, n=base64.b64encode(nonce).decode(), c=created)


def _envelope(corpo: str, usuario: str, senha: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
        + _ws_security(usuario, senha)
        + "<s:Body>" + corpo + "</s:Body></s:Envelope>"
    ).encode("utf-8")


def _soap(ip, porta, paths, corpo, usuario, senha, timeout=TIMEOUT):
    """
    Envia o corpo SOAP tentando cada path ate um responder 200.
    Retorna (status, texto, path_usado). status 0 = falha de rede em todos.

    Faz UMA retentativa por path com pausa — ver armadilha nº2.
    """
    dados = _envelope(corpo, usuario, senha)
    ultimo = (0, "", "")
    for path in paths:
        url = "http://{}:{}{}".format(ip, porta, path)
        for tentativa in (1, 2):
            try:
                r = requests.post(url, data=dados, headers=_HDRS, timeout=timeout)
            except Exception as e:
                ultimo = (0, "{}: {}".format(type(e).__name__, e), path)
                if tentativa == 1:
                    time.sleep(RETRY_PAUSA)
                    continue
                break
            if r.status_code == 200:
                return 200, (r.text or ""), path
            ultimo = (r.status_code, (r.text or ""), path)
            break   # 400/401/404 sao respostas definitivas, nao adianta repetir
    return ultimo


def _tags(txt: str, tag: str):
    """Extrai o texto de todas as ocorrencias de <prefixo:tag>...</...>."""
    return [m.group(1).strip() for m in
            re.finditer(r"<[^>]*\b{}\s*>([^<]{{0,300}})</".format(re.escape(tag)), txt)]


def _tag1(txt: str, tag: str, padrao: str = "") -> str:
    vals = _tags(txt, tag)
    return vals[0] if vals else padrao


def _tem_falha_auth(txt: str) -> bool:
    baixo = (txt or "").lower()
    return ("not authorized" in baixo or "notauthorized" in baixo
            or "sender not authorized" in baixo)


# ---------------------------------------------------------------------------
# Identificacao do equipamento
# ---------------------------------------------------------------------------

def device_info(ip, porta=PORTA_HTTP_PADRAO, usuario="admin", senha="") -> dict:
    """
    GetDeviceInformation. Valida credencial de verdade: com senha errada o
    equipamento responde HTTP 400 + fault "Sender not Authorized".

    Retorna:
      {ok, fabricante, modelo, firmware, serial, hardware_id, http, erro}
    """
    st, txt, _ = _soap(ip, porta, PATHS_DEVICE,
                       '<GetDeviceInformation xmlns="%s"/>' % NS_DEVICE,
                       usuario, senha)
    base = {"ok": False, "fabricante": "", "modelo": "", "firmware": "",
            "serial": "", "hardware_id": "", "http": st, "erro": ""}
    if st != 200:
        if st == 0:
            base["erro"] = "sem resposta: " + txt[:120]
        elif _tem_falha_auth(txt):
            base["erro"] = "credencial rejeitada"
        else:
            base["erro"] = "HTTP {}".format(st)
        return base

    fab = _tag1(txt, "Manufacturer")
    # O IPX-NVR3008DP devolve literalmente "NONE" em Manufacturer.
    if fab.strip().upper() in ("NONE", "N/A"):
        fab = ""
    base.update({
        "ok":          True,
        "fabricante":  fab,
        "modelo":      _tag1(txt, "Model"),
        "firmware":    _tag1(txt, "FirmwareVersion"),
        "serial":      _tag1(txt, "SerialNumber"),
        "hardware_id": _tag1(txt, "HardwareId"),
    })
    return base


def autenticar(ip, porta, usuario, senhas):
    """
    Testa a fila de senhas via GetDeviceInformation.
    Retorna (senha_ok, info) — (None, ultima_info) se nenhuma autenticou.
    """
    ultima = {"ok": False, "erro": "fila de senhas vazia", "http": 0}
    for senha in (senhas or []):
        info = device_info(ip, porta, usuario, senha)
        if info["ok"]:
            return senha, info
        ultima = info
        # HTTP 0 = equipamento inacessivel; insistir com outras senhas nao ajuda
        if info["http"] == 0:
            break
        time.sleep(0.3)
    return None, ultima


def e_gravador_onvif(ip, porta=PORTA_HTTP_PADRAO) -> bool:
    """
    Sonda de identidade SEM credencial: confirma que quem esta no IP fala ONVIF.
    Serve para distinguir "senha errada" (PING ALTO) de "outro equipamento
    assumiu o IP" (OFFLINE) — mesmo papel de _confirmar_dvr_no_ip no dvr_tools.

    Sem WS-Security o equipamento responde 400 "Sender not Authorized", o que
    ja e prova de que ha um servico ONVIF ali. Uma camera IP tambem responderia,
    mas o par IP+porta e cadastrado, entao o risco e aceitavel.
    """
    corpo = ('<?xml version="1.0" encoding="UTF-8"?>'
             '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
             '<s:Body><GetDeviceInformation xmlns="%s"/></s:Body></s:Envelope>' % NS_DEVICE)
    for path in PATHS_DEVICE:
        try:
            r = requests.post("http://{}:{}{}".format(ip, porta, path),
                              data=corpo.encode("utf-8"), headers=_HDRS,
                              timeout=TIMEOUT)
        except Exception:
            continue
        if r.status_code in (200, 400, 401):
            baixo = (r.text or "").lower()
            if "envelope" in baixo or "onvif" in baixo or _tem_falha_auth(baixo):
                return True
    return False


# ---------------------------------------------------------------------------
# Canais e data/hora
# ---------------------------------------------------------------------------

def contar_canais(ip, porta, usuario, senha) -> int:
    """
    GetVideoSources -> numero de fontes de video (canais fisicos do gravador).
    No IPX-NVR3008DP retorna 8 tokens: 00100, 00200, ... 00800.
    Retorna 0 se nao conseguir determinar.
    """
    st, txt, _ = _soap(ip, porta, PATHS_MEDIA,
                       '<GetVideoSources xmlns="%s"/>' % NS_MEDIA, usuario, senha)
    if st != 200:
        return 0
    tokens = re.findall(r'token="([^"]+)"', txt)
    return len(dict.fromkeys(tokens))


def _parse_datetime(txt: str):
    """
    Extrai o datetime LOCAL de uma resposta GetSystemDateAndTime.

    ARMADILHA nº3: a resposta traz UTCDateTime E LocalDateTime, nessa ordem.
    Ler o primeiro bloco que aparecer devolveria o UTC — em Manaus (UTC-4)
    isso vira um falso "ERRO DE DATA/HORA" de 4 horas em TODO equipamento.
    Isolamos o bloco LocalDateTime antes de procurar Year/Month/Day/...

    Separado de data_hora() para ser testavel sem rede.
    """
    m = re.search(r"<[^>]*\bLocalDateTime\s*>(.*?)</[^>]*\bLocalDateTime\s*>",
                  txt or "", re.S)
    if not m:
        return None            # sem bloco local, melhor nao arriscar o UTC
    bloco = m.group(1)
    try:
        return datetime(
            int(_tag1(bloco, "Year")), int(_tag1(bloco, "Month")),
            int(_tag1(bloco, "Day")),  int(_tag1(bloco, "Hour")),
            int(_tag1(bloco, "Minute")), int(_tag1(bloco, "Second")),
        )
    except (ValueError, TypeError):
        return None


def data_hora(ip, porta, usuario, senha):
    """GetSystemDateAndTime -> datetime LOCAL do gravador (ou None)."""
    st, txt, _ = _soap(ip, porta, PATHS_DEVICE,
                       '<GetSystemDateAndTime xmlns="%s"/>' % NS_DEVICE,
                       usuario, senha)
    if st != 200:
        return None
    return _parse_datetime(txt)


def lapi_canais(ip, porta, usuario, senha) -> dict:
    """
    LAPI /Channels/System/ChannelDetailInfos — UNICO endpoint LAPI que responde
    200 no firmware NVR-B3801.19.15.200522 (os outros dao HTTP 599
    "Common Error"). Traz Nums + lista com o estado de cada camera IP.

    Nao usado pelo monitoramento hoje (fora do escopo acordado); fica aqui
    documentado e testado para a fase de "cameras apagadas" deste modelo.

    Retorna {} em qualquer falha.
    """
    from requests.auth import HTTPDigestAuth
    url = "http://{}:{}/LAPI/V1.0/Channels/System/ChannelDetailInfos".format(ip, porta)
    try:
        r = requests.get(url, auth=HTTPDigestAuth(usuario, senha),
                         headers={"Connection": "close"}, timeout=TIMEOUT)
        if r.status_code != 200:
            return {}
        corpo = r.json().get("Response", {})
        if corpo.get("ResponseCode") != 0:
            return {}
        return corpo.get("Data", {}) or {}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# RTSP
# ---------------------------------------------------------------------------

def url_rtsp(ip, porta_rtsp, canal, usuario=None, senha=None, sub=False) -> str:
    """
    Monta a URL RTSP do padrao Uniview: /unicast/c<canal>/s<0|1>/live
      s0 = mainstream   s1 = substream
    Se usuario for informado, embute as credenciais (formato aceito pelo ffmpeg).
    """
    from urllib.parse import quote
    stream = 1 if sub else 0
    if usuario:
        cred = "{}:{}@".format(quote(usuario, safe=""), quote(senha or "", safe=""))
    else:
        cred = ""
    return "rtsp://{}{}:{}/unicast/c{}/s{}/live".format(
        cred, ip, porta_rtsp, int(canal), stream)


def _digest_rtsp(usuario, senha, metodo, uri, cabecalho):
    def val(chave):
        m = re.search(r'{}="([^"]*)"'.format(chave), cabecalho)
        return m.group(1) if m else ""
    realm, nonce, qop = val("realm"), val("nonce"), val("qop")
    if not realm:
        return None
    ha1 = hashlib.md5("{}:{}:{}".format(usuario, realm, senha).encode()).hexdigest()
    ha2 = hashlib.md5("{}:{}".format(metodo, uri).encode()).hexdigest()
    if qop:
        cnonce, nc = os.urandom(8).hex(), "00000001"
        resp = hashlib.md5("{}:{}:{}:{}:auth:{}".format(
            ha1, nonce, nc, cnonce, ha2).encode()).hexdigest()
        return ('Digest username="{}", realm="{}", nonce="{}", uri="{}", '
                'qop=auth, nc={}, cnonce="{}", response="{}"'
                ).format(usuario, realm, nonce, uri, nc, cnonce, resp)
    resp = hashlib.md5("{}:{}:{}".format(ha1, nonce, ha2).encode()).hexdigest()
    return ('Digest username="{}", realm="{}", nonce="{}", uri="{}", response="{}"'
            ).format(usuario, realm, nonce, uri, resp)


def rtsp_describe(ip, porta_rtsp, canal, usuario, senha, sub=False, timeout=6):
    """
    DESCRIBE em um canal. Retorna (ok, detalhe).
      ok=True            -> canal respondeu 200, credencial valida
      detalhe "auth"     -> 401 mesmo apos o digest (senha errada)
      detalhe "offline"  -> nao conectou na porta RTSP
      detalhe "http_XXX" -> outro codigo RTSP

    Checagem de vida mais barata que abrir ffmpeg, e valida a senha de quebra.
    """
    uri = url_rtsp(ip, porta_rtsp, canal, sub=sub)
    try:
        sk = socket.create_connection((ip, int(porta_rtsp)), timeout=timeout)
    except Exception as e:
        return False, "offline ({})".format(type(e).__name__)
    try:
        sk.settimeout(timeout)

        def envia(auth_hdr=None, cseq=1):
            req = ("DESCRIBE {} RTSP/1.0\r\nCSeq: {}\r\n"
                   "User-Agent: Hermes\r\nAccept: application/sdp\r\n").format(uri, cseq)
            if auth_hdr:
                req += "Authorization: {}\r\n".format(auth_hdr)
            sk.sendall((req + "\r\n").encode())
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

        resp = envia()
        linha = resp.split("\r\n")[0] if resp else ""
        if "401" in linha:
            m = re.search(r"WWW-Authenticate:\s*(.*)", resp, re.I)
            cab = m.group(1) if m else ""
            auth = (_digest_rtsp(usuario, senha, "DESCRIBE", uri, cab)
                    if "Digest" in cab else
                    "Basic " + base64.b64encode(
                        "{}:{}".format(usuario, senha).encode()).decode())
            if auth:
                resp = envia(auth, 2)
                linha = resp.split("\r\n")[0] if resp else ""
        if "200 OK" in linha:
            return True, "ok"
        if "401" in linha:
            return False, "auth"
        return False, "http_" + (linha.split(" ")[1] if " " in linha else "?")
    except Exception as e:
        return False, "erro ({})".format(type(e).__name__)
    finally:
        try:
            sk.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# LAPI — discos e gravacao (Uniview)
# ---------------------------------------------------------------------------
# COMO ESTES CAMINHOS FORAM DESCOBERTOS (2026-10-09)
#   Chutar nomes de rota NAO funciona: este firmware responde HTTP 599
#   "Common Error" para QUALQUER rota inexistente, o que parece defeito mas e
#   so 404 com outro numero. Os caminhos reais sairam dos bundles JavaScript da
#   propria interface web, servidos SEM autenticacao: baixar http://IP:PORTA/,
#   extrair os *.js referenciados e rodar regex /LAPI/[A-Za-z0-9_./{}$+-]+ neles.
#   Em /script/static_*.js havia 113 rotas em texto claro.
#   Tecnica reaproveitavel para qualquer equipamento novo.
#
#   O que eu chutava (599)              O que existe de verdade
#   /LAPI/V1.0/Storage/DiskList     ->  /LAPI/V1.0/Storage/Containers/DetailInfos
#   /LAPI/V1.0/System/DeviceBasicInfo-> /LAPI/V1.0/System/DeviceInfo
#   /LAPI/V1.0/Channels/1/Record/Status -> /LAPI/V1.0/Channels/System/RecordStatus

LAPI_TIMEOUT = 6     # curto de proposito: ver LAPI_ENDPOINTS_QUE_TRAVAM

# NAO CHAMAR em producao. Nao respondem nem com erro: seguram o socket ate o
# timeout (medido no IPX-NVR3008DP, que nao tem RAID configurado). Uma chamada
# dessas dentro do monitor multiplicaria o tempo da rodada.
LAPI_ENDPOINTS_QUE_TRAVAM = (
    "/LAPI/V1.0/Storage/Containers/Arrays",
    "/LAPI/V1.0/Storage/Containers/Arrays/HDDs",
    "/LAPI/V1.0/Storage/RAID",
    "/LAPI/V1.0/System/DiagnosisInfo",
)

# Status do disco em LocalHDDList[].Status
#
# O enum NAO esta documentado publicamente e a busca web esta indisponivel
# nesta conta, entao ele NAO foi confirmado por documentacao. O unico valor
# observado ao vivo e 3, num disco comprovadamente saudavel: o SEAGATE de 1,8 TB
# do IPX-NVR3008DP (10.99.6.19) marcava Status=3 enquanto gravava 24 h
# continuas (154 trechos via ONVIF) com RecordStatus=1 nos 8 canais.
#
# Dai a politica: so levantamos ERRO DE HD com evidencia inequivoca (nenhum
# disco, ou disco com capacidade total zero). Um Status desconhecido e
# REPORTADO, nunca convertido em erro — um falso ERRO DE HD em 1200+
# equipamentos custa mais caro que um erro real nao detectado, e polui os KPIs.
# Conforme discos defeituosos forem aparecendo em campo, anote o valor aqui.
HDD_STATUS_OK      = {3}
HDD_STATUS_ROTULOS = {3: "normal/em uso"}

# RecordStatus em Statuses[].RecordStatus. Mesma ressalva do enum acima:
# 1 foi observado nos 8 canais de um NVR comprovadamente gravando.
RECORD_STATUS_GRAVANDO = 1

# Status do canal em DetailInfos[].Status — ver canais_detalhe()
CANAL_STATUS_ONLINE    = 1   # observado em canal com camera gravando
CANAL_STATUS_SEM_SINAL = 0   # convencao do fabricante, NAO observado aqui


def _lapi_get(ip, porta, path, usuario, senha, timeout=LAPI_TIMEOUT):
    """
    GET num endpoint LAPI com Digest. Devolve o dicionario Data, ou None.

    None cobre tudo que nao for sucesso logico: erro de rede, HTTP != 200,
    JSON invalido, e tambem 200 com ResponseCode != 0 (o LAPI sinaliza erro
    de aplicacao dentro de um 200).
    """
    from requests.auth import HTTPDigestAuth
    url = "http://{}:{}{}".format(ip, porta, path)
    try:
        r = requests.get(url, auth=HTTPDigestAuth(usuario, senha),
                         headers={"Connection": "close"}, timeout=timeout)
    except Exception:
        return None
    if r.status_code != 200:
        return None
    try:
        resp = r.json().get("Response", {})
    except Exception:
        return None
    if resp.get("ResponseCode") != 0:
        return None
    return resp.get("Data")


def discos(ip, porta, usuario, senha) -> dict:
    """
    Status dos discos — equivalente de _hd_isapi/_hd_intelbras para esta familia.
    Fonte: /LAPI/V1.0/Storage/Containers/DetailInfos

    Retorna:
      {ok, erro_hd, detalhe, discos: [...], total_gb, consultou}
        consultou=False  -> nao deu para ler (nao concluir nada)
        erro_hd=True     -> evidencia inequivoca de problema

    ARMADILHA: RemainCapacity vem 0 num NVR saudavel. Gravador de CFTV enche o
    disco e sobrescreve, entao "0 livre" e o estado NORMAL de operacao —
    jamais tratar como erro (seria erro em praticamente toda a frota).
    """
    base = {"ok": False, "erro_hd": False, "detalhe": "", "discos": [],
            "total_gb": 0, "consultou": False}

    data = _lapi_get(ip, porta, "/LAPI/V1.0/Storage/Containers/DetailInfos",
                     usuario, senha)
    if data is None:
        base["detalhe"] = "nao foi possivel ler os discos (LAPI sem resposta)"
        return base

    base["consultou"] = True
    lista = data.get("LocalHDDList") or []
    # Armazenamento que nao seja HD local. Se houver, um LocalHDDNum=0 deixa de
    # ser "sem disco" e passa a ser so "o video nao esta em HD interno".
    outros = sum(int(data.get(k) or 0) for k in
                 ("SDNum", "NASNum", "eSATANum", "ArrayNum",
                  "ExtendCabinet1HDDNum", "ExtendCabinet2HDDNum"))

    if not lista:
        if outros:
            base.update(ok=True, detalhe="sem HD local; %d unidade(s) de "
                                         "armazenamento externo" % outros)
        else:
            base.update(erro_hd=True, detalhe="nenhum HD detectado")
        return base

    com_erro, ok_nomes, desconhecidos, total_mb = [], [], [], 0
    for d in lista:
        did    = d.get("ID", "?")
        nome   = (d.get("Manufacturer") or "hdd%s" % did).strip()
        total  = int(d.get("TotalCapacity") or 0)   # MB
        status = d.get("Status")
        total_mb += total
        base["discos"].append({
            "id": did, "fabricante": nome, "total_mb": total,
            "livre_mb": int(d.get("RemainCapacity") or 0),
            "status": status, "grupo": d.get("GroupID"),
            "formatando": int(d.get("FormatProgress") or 0),
        })
        if total == 0:
            com_erro.append("%s(sem capacidade)" % nome)
        elif status in HDD_STATUS_OK:
            ok_nomes.append(nome)
        else:
            # Desconhecido != defeituoso. Ver nota do enum acima.
            desconhecidos.append("%s(status=%s)" % (nome, status))

    base["total_gb"] = round(total_mb / 1024.0, 1)

    if com_erro:
        base.update(erro_hd=True, detalhe="HD com erro: " + ", ".join(com_erro))
    elif ok_nomes and not desconhecidos:
        base.update(ok=True, detalhe="ok (%s, %.1f GB)"
                    % (", ".join(ok_nomes), base["total_gb"]))
    else:
        # Nao vira ERRO DE HD de proposito — so fica visivel para calibrar o enum.
        base.update(ok=True, detalhe="status nao mapeado: " + ", ".join(desconhecidos))
    return base


def gravacao_canais(ip, porta, usuario, senha) -> dict:
    """
    Gravacao por canal — equivalente de gravacao_ultimos_3dias para esta familia.
    Fonte: /LAPI/V1.0/Channels/System/RecordStatus

    Diferenca conceitual em relacao as outras marcas: aqui a leitura e do estado
    AGORA ("este canal esta gravando neste instante"), nao de historico. Para o
    proposito do monitor — detectar gravador que parou de gravar — isso serve
    melhor e e muito mais barato que varrer historico.

    Retorna {consultou, total, gravando, parados: [ids], detalhe, canais: [...]}
    """
    base = {"consultou": False, "total": 0, "gravando": 0, "parados": [],
            "detalhe": "", "canais": []}

    data = _lapi_get(ip, porta, "/LAPI/V1.0/Channels/System/RecordStatus",
                     usuario, senha)
    if data is None:
        base["detalhe"] = "nao foi possivel ler o status de gravacao"
        return base

    base["consultou"] = True
    for c in (data.get("Statuses") or []):
        cid = c.get("ID")
        grava = c.get("RecordStatus") == RECORD_STATUS_GRAVANDO
        base["canais"].append({
            "id": cid, "gravando": grava,
            "tipo_gravacao": c.get("RecordType"),
            "bitrate": c.get("BitRate"), "fps": c.get("FrameRate"),
            "largura": c.get("Width"), "altura": c.get("Height"),
        })
        base["total"] += 1
        if grava:
            base["gravando"] += 1
        else:
            base["parados"].append(cid)

    if base["total"] == 0:
        base["detalhe"] = "nenhum canal reportado"
    elif base["gravando"] == 0:
        base["detalhe"] = "NENHUM canal gravando (%d canais)" % base["total"]
    elif base["parados"]:
        base["detalhe"] = ("%d/%d gravando; parados: %s"
                           % (base["gravando"], base["total"],
                              ", ".join("c%s" % c for c in base["parados"])))
    else:
        base["detalhe"] = "ok (%d/%d canais gravando)" % (base["gravando"], base["total"])
    return base


def canais_detalhe(ip, porta, usuario, senha) -> dict:
    """
    Estado de cada canal — equivalente de _grav_videoinput/_grav_intelbras.
    Fonte: /LAPI/V1.0/Channels/System/ChannelDetailInfos

    Retorna {consultou, total, online, sem_sinal, desconhecidos, canais: [...]}

    SOBRE O ENUM DE Status (mesma ressalva do HDD_STATUS_OK):
    nao ha documentacao publica. Observado ao vivo: Status=1 em canal com camera
    conectada e gravando. Status=0 para canal sem camera e a convencao usual do
    fabricante, mas NAO foi observado aqui — nenhum canal estava vazio no
    equipamento de teste.
    Por isso: 1 -> online, 0 -> sem sinal, qualquer outro valor -> DESCONHECIDO,
    que nao conta como sem_sinal (vai para "ignorados"). Assim um enum maior que
    o esperado nunca inventa camera apagada. Os valores novos sao devolvidos em
    `desconhecidos` para calibracao.
    """
    base = {"consultou": False, "total": 0, "online": 0, "sem_sinal": 0,
            "desconhecidos": [], "canais": []}
    data = _lapi_get(ip, porta, "/LAPI/V1.0/Channels/System/ChannelDetailInfos",
                     usuario, senha)
    if data is None:
        return base

    base["consultou"] = True
    for c in (data.get("DetailInfos") or []):
        st = c.get("Status")
        item = {"id": c.get("ID"), "nome": (c.get("Name") or "").strip(),
                "status": st, "streams": c.get("StreamNums")}
        base["canais"].append(item)
        base["total"] += 1
        if st == CANAL_STATUS_ONLINE:
            base["online"] += 1
        elif st == CANAL_STATUS_SEM_SINAL:
            base["sem_sinal"] += 1
        else:
            base["desconhecidos"].append(st)
    return base


def capacidades(ip, porta, usuario, senha) -> dict:
    """
    /LAPI/V1.0/System/Capabilities — quantos discos e canais o equipamento
    DEVERIA ter. Util para distinguir "HD removido" de "modelo sem HD".
    """
    data = _lapi_get(ip, porta, "/LAPI/V1.0/System/Capabilities", usuario, senha)
    dc = (data or {}).get("DeviceCapabilities") or {}
    return {
        "discos_esperados": dc.get("DiskNums"),
        "canais_digitais":  dc.get("DigitalChannelNums"),
        "canais_analogicos": dc.get("AnalogChannelNums"),
        "portas_poe":       dc.get("PoENums"),
    }


def info_dispositivo_lapi(ip, porta, usuario, senha) -> dict:
    """/LAPI/V1.0/System/DeviceInfo — alternativa ao ONVIF GetDeviceInformation."""
    d = _lapi_get(ip, porta, "/LAPI/V1.0/System/DeviceInfo", usuario, senha) or {}
    return {"modelo": d.get("DeviceModel") or d.get("DeviceName") or "",
            "serial": d.get("SerialNumber") or "",
            "firmware": d.get("FirmwareVersion") or ""}


# ---------------------------------------------------------------------------
# Gravacoes arquivadas (ONVIF Profile G)
# ---------------------------------------------------------------------------

def _token_gravacao(token: str):
    """
    Decodifica o RecordingToken do Profile G: 'C<canal>/B<epoch>/E<epoch>'.
    Ex.: C1/B1791461769/E1791461772 -> (1, 1791461769, 1791461772)

    POR QUE PARSEAR O TOKEN em vez de perguntar ao equipamento:
    GetRecordingInformation e BUGADO neste firmware — para tokens diferentes
    devolve sempre o mesmo EarliestRecording/LatestRecording/SourceId (o do
    primeiro trecho) e RecordingStatus='Unknown'. GetRecordingSummary tambem
    mente: DataFrom vem 1970-01-01 e NumberRecordings vem 1000 (placeholders).
    O token, por outro lado, e exato e nao custa chamada nenhuma.
    """
    m = re.match(r"^C(\d+)/B(\d+)/E(\d+)$", (token or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def url_replay(ip, porta_rtsp, canal, inicio, fim, usuario=None, senha=None) -> str:
    """
    URL RTSP de playback de um trecho gravado — e assim que se BAIXA gravacao
    deste equipamento, sem app do fabricante.

    Derivada do token, identica a que GetReplayUri devolve (conferido), entao
    nao gastamos uma chamada SOAP por trecho.
    """
    from urllib.parse import quote
    cred = ""
    if usuario:
        cred = "{}:{}@".format(quote(usuario, safe=""), quote(senha or "", safe=""))
    return "rtsp://{}{}:{}/c{}/b{}/e{}/replay/".format(
        cred, ip, porta_rtsp, int(canal), int(inicio), int(fim))


def buscar_gravacoes(ip, porta, usuario, senha, max_voltas=25) -> dict:
    """
    Busca completa do Profile G. Retorna {ok, trechos, por_canal, erro}.
      por_canal[N] = {"trechos": n, "inicio": epoch, "fim": epoch, "segundos": n}

    ATENCAO ao usar isto como prova de gravacao: no IPX-NVR3008DP so o CANAL 1
    aparece na busca, embora os 8 canais estivessem gravando (RecordStatus=1).
    Ou seja, o Profile G aqui NAO cobre a frota de canais — serve para recuperar
    e baixar trecho gravado, nao para auditar quem gravou. Para auditoria use
    gravacao_canais().
    """
    corpo = ('<FindRecordings xmlns="http://www.onvif.org/ver10/search/wsdl">'
             '<Scope></Scope><MaxMatches>2000</MaxMatches>'
             '<KeepAliveTime>PT120S</KeepAliveTime></FindRecordings>')
    st, txt, _ = _soap(ip, porta, ("/onvif/search",), corpo, usuario, senha)
    if st != 200:
        return {"ok": False, "trechos": [], "por_canal": {},
                "erro": "FindRecordings HTTP %s" % st}
    tok = _tag1(txt, "SearchToken")
    if not tok:
        return {"ok": False, "trechos": [], "por_canal": {}, "erro": "sem SearchToken"}

    vistos, volta = [], 0
    while volta < max_voltas:
        volta += 1
        c2 = ('<GetRecordingSearchResults xmlns="http://www.onvif.org/ver10/search/wsdl">'
              '<SearchToken>%s</SearchToken><MinResults>1</MinResults>'
              '<MaxResults>200</MaxResults><WaitTime>PT5S</WaitTime>'
              '</GetRecordingSearchResults>' % tok)
        st2, txt2, _ = _soap(ip, porta, ("/onvif/search",), c2, usuario, senha, timeout=20)
        if st2 != 200:
            break
        antes = len(vistos)
        for t in _tags(txt2, "RecordingToken"):
            if t not in vistos:
                vistos.append(t)
        estado = _tag1(txt2, "SearchState")
        if estado.lower() == "completed" or (len(vistos) == antes and volta > 2):
            break

    por_canal = {}
    trechos = []
    for t in vistos:
        p = _token_gravacao(t)
        if not p:
            continue
        canal, ini, fim = p
        trechos.append({"canal": canal, "inicio": ini, "fim": fim, "token": t})
        a = por_canal.setdefault(canal, {"trechos": 0, "inicio": ini,
                                         "fim": fim, "segundos": 0})
        a["trechos"] += 1
        a["inicio"] = min(a["inicio"], ini)
        a["fim"] = max(a["fim"], fim)
        a["segundos"] += max(0, fim - ini)
    return {"ok": True, "trechos": trechos, "por_canal": por_canal, "erro": ""}


# ---------------------------------------------------------------------------
# Uso manual
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("uso: python onvif_tools.py <ip> [usuario] [senha] [porta]")
        sys.exit(1)
    _ip = sys.argv[1]
    _u  = sys.argv[2] if len(sys.argv) > 2 else "admin"
    _s  = sys.argv[3] if len(sys.argv) > 3 else ""
    _p  = int(sys.argv[4]) if len(sys.argv) > 4 else PORTA_HTTP_PADRAO

    _info = device_info(_ip, _p, _u, _s)
    print("device_info :", _info)
    if _info["ok"]:
        print("canais      :", contar_canais(_ip, _p, _u, _s))
        print("data/hora   :", data_hora(_ip, _p, _u, _s))
        print("rtsp c1     :", rtsp_describe(_ip, PORTA_RTSP_PADRAO, 1, _u, _s))
        print("url c1 sub  :", url_rtsp(_ip, PORTA_RTSP_PADRAO, 1, sub=True))
