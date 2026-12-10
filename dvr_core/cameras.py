# -*- coding: utf-8 -*-
"""Cameras inoperantes (VideoInput/NO VIDEO), deteccao de NVR e status de canal,
e os coletores de gravacao por canal (_grav_videoinput / _grav_intelbras).
(Fase 3c: recorte mecanico do dvr_tools.)"""
import xml.etree.ElementTree as ET

from .config import REQ_TIMEOUT, SERIE_ISAPI, SERIE_ONVIF, porta_http_dvr
from .config import PORTA_HTTP_PADRAO, PORTA_FABRICA  # noqa: F401
from .http import _http
from .util import _mascara, _ping, _titulo, _xml_val, _xml_iter, _canal_ignorado, _formatar_diff
from .isapi import _autenticar_url
from .sessao import _memo_operacao, _com_logout
from .rpc2 import _rpc2_login, _rpc2_call, _workdir_getinfo
from .repo import carregar_dvr
try:
    from . import onvif as ONVIF
except Exception:            # pragma: no cover  (mesmo fallback do dvr_tools)
    ONVIF = None


# =============================================================================
# CÂMERAS INOPERANTES — verificar_cameras_inoperantes
# =============================================================================

def _nomes_canais_isapi(ip, porta, auth_obj) -> dict:
    # Memorizado ate o fim da operacao do DVR: era buscado ate 4x por DVR
    # (canais ignorados + 1x por dia na busca de 3 dias).
    memo = _memo_operacao()
    chave = ("nomes_isapi", ip, int(porta))
    if chave in memo:
        return dict(memo[chave])
    nomes = {}
    try:
        resp = _http.get(f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels",
                            auth=auth_obj, timeout=REQ_TIMEOUT)
        if resp.status_code == 200:
            root = ET.fromstring(resp.text)
            for ch in _xml_iter(root, "VideoInputChannel"):
                cid  = _xml_val(ch, "id")
                nome = _xml_val(ch, "name") or ""
                if cid:
                    nomes[int(cid)] = nome.strip()
    except Exception:
        pass
    if nomes:
        memo[chave] = dict(nomes)
    return nomes


# =============================================================================
# DETECÇÃO E TRATAMENTO DE NVRs (câmeras IP)
# =============================================================================

def _detectar_nvr(ip, porta, tipo, auth_obj=None, session_id=None):
    """
    Detecta se é NVR (câmeras IP) em vez de DVR (analógico).
    Hikvision NVR: /ISAPI/System/Video/inputs/channels retorna 403
                   + /ISAPI/ContentMgmt/InputProxy/channels retorna 200.
    Intelbras NVR: getCameraState com uniqueChannels=[-1] retorna states.
    """
    try:
        if tipo in SERIE_ISAPI:
            r = _http.get(
                f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels",
                auth=auth_obj, timeout=REQ_TIMEOUT)
            if r.status_code == 403:
                r2 = _http.get(
                    f"http://{ip}:{porta}/ISAPI/ContentMgmt/InputProxy/channels",
                    auth=auth_obj, timeout=REQ_TIMEOUT)
                return r2.status_code == 200
            return False
        else:
            # CurRemote > 0 = canais IP configurados = NVR
            # NÃO usa getCameraState — DVR analógico também responde (falso positivo)
            resp = _rpc2_call(ip, porta, session_id,
                              "LogicDeviceManager.getVideoInputChannels")
            if resp.get("result") is True:
                info = resp.get("params", {}).get("channelCountInfo", {})
                return int(info.get("CurRemote", 0) or 0) > 0
            return False
    except Exception:
        return False


def _canais_inoperantes_nvr_hik(ip, porta, auth_obj, nomes_osd, canais):
    """
    NVR Hikvision (DS-7616NI-Q2): usa InputProxy/channels/status.
    Confirmado no HAR:
      online=true  + chanDetectResult=connect    -> ATIVA
      online=false ou chanDetectResult=disconnect -> INOPERANTE
      Canal sem entrada configurada              -> IGNORADO
    Retorna (ativas, inoperantes, ignorados_set).
    """
    url_status       = f"http://{ip}:{porta}/ISAPI/ContentMgmt/InputProxy/channels/status"
    ativas           = 0
    inoperantes      = []
    ignorados        = set()
    status_por_canal = {}
    try:
        resp = _http.get(url_status, auth=auth_obj, timeout=REQ_TIMEOUT)
        if resp.status_code == 200:
            root = ET.fromstring(resp.text)
            for ch in _xml_iter(root, "InputProxyChannelStatus"):
                cid    = _xml_val(ch, "id")
                online = (_xml_val(ch, "online") or "").lower()
                detect = (_xml_val(ch, "chanDetectResult") or "").lower()
                ip_cam = _xml_val(ch, "ipAddress")
                if cid:
                    status_por_canal[int(cid)] = {
                        "online": online == "true",
                        "detect": detect,
                        "ip":     ip_cam,
                    }
    except Exception:
        pass

    for canal in range(1, canais + 1):
        nome_osd = nomes_osd.get(canal, f"Cam {canal:02d}")
        if _canal_ignorado(nome_osd):
            ignorados.add(canal)
            print(f"  Cam {canal:>2}  IGNORADO   {nome_osd}")
            continue
        st = status_por_canal.get(canal)
        if st is None:
            ignorados.add(canal)
            print(f"  Cam {canal:>2}  IGNORADO   {nome_osd} (sem camera IP configurada)")
            continue
        if st["online"] and st["detect"] == "connect":
            print(f"  Cam {canal:>2}  ATIVA      {nome_osd} | {st['ip']}")
            ativas += 1
        else:
            motivo = f"online={st['online']} detect={st['detect']}"
            print(f"  Cam {canal:>2}  INOPERANTE {nome_osd} | {st['ip']} ({motivo})")
            inoperantes.append({"canal": canal, "nome": nome_osd, "ip": st["ip"]})
    return ativas, inoperantes, ignorados


def _canais_inoperantes_nvr_intelbras(ip, porta, session_id, nome_fn, canais,
                                       ignorar_inoperantes=False):
    """
    NVR Intelbras iNVD (3008-P): usa getCameraState com uniqueChannels=[-1].
    Confirmado no HAR:
      Connected    -> ATIVA
      Empty        -> IGNORADO (slot sem camera configurada)
      Disconnected/Idle -> INOPERANTE
    Retorna (ativas, inoperantes, ignorados_set).
    """
    resp = _rpc2_call(ip, porta, session_id,
                      "LogicDeviceManager.getCameraState",
                      {"uniqueChannels": [-1]})
    ativas      = 0
    inoperantes = []
    ignorados   = set()
    if resp.get("result") is not True:
        return ativas, inoperantes, ignorados

    estados = {s["channel"]: s.get("connectionState", "")
               for s in resp.get("params", {}).get("states", [])}

    for canal in range(1, canais + 1):
        nome_osd = nome_fn(canal - 1)
        if _canal_ignorado(nome_osd):
            ignorados.add(canal)
            print(f"  Cam {canal:>2}  IGNORADO   {nome_osd}")
            continue
        state = estados.get(canal - 1, "Unknown")
        if state == "Empty":
            ignorados.add(canal)
            print(f"  Cam {canal:>2}  IGNORADO   {nome_osd} (sem camera IP configurada)")
        elif state == "Connected":
            print(f"  Cam {canal:>2}  ATIVA      {nome_osd} | {state}")
            ativas += 1
        else:
            print(f"  Cam {canal:>2}  INOPERANTE {nome_osd} | {state}")
            inoperantes.append({"canal": canal, "nome": nome_osd})
            if ignorar_inoperantes:
                ignorados.add(canal)
    return ativas, inoperantes, ignorados


def _grav_videoinput(ip, porta, auth_obj, canais, tipo):
    """
    Verifica canais ISAPI (Hikvision/JFL).
    - DVR analógico: VideoInput resDesc=NO VIDEO → INOPERANTE
    - NVR IP (DS-7616NI-Q2): Video/inputs/channels retorna 403;
      usa InputProxy/channels/status (online + chanDetectResult).
    Retorna (ativas, inoperantes).
    """
    nomes_osd = _nomes_canais_isapi(ip, porta, auth_obj)

    # NVR Hikvision detectado → usa InputProxy/channels/status
    if _detectar_nvr(ip, porta, tipo, auth_obj=auth_obj):
        ativas, inoperantes, _ = _canais_inoperantes_nvr_hik(
            ip, porta, auth_obj, nomes_osd, canais)
        return ativas, inoperantes

    ativas      = 0
    inoperantes = []

    for canal in range(1, canais + 1):
        nome_osd = nomes_osd.get(canal, f"Cam {canal:02d}")
        if _canal_ignorado(nome_osd):
            print(f"  Cam {canal:>2}  IGNORADO   {nome_osd}")
            continue
        url = f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels/{canal}"
        try:
            resp = _http.get(url, auth=auth_obj, timeout=REQ_TIMEOUT)
            if resp.status_code == 200:
                root = ET.fromstring(resp.text)
                nome = _xml_val(root, "name") or nome_osd
                res  = (_xml_val(root, "resDesc") or "").strip()
                sem_sinal = "NO VIDEO" in res.upper() or res.upper() in ("NOVIDEO", "0X0")
                if sem_sinal:
                    print(f"  Cam {canal:>2}  INOPERANTE {nome} | {res}")
                    inoperantes.append({"canal": canal, "nome": nome})
                else:
                    label = res if res else "ativa"
                    print(f"  Cam {canal:>2}  ATIVA      {nome} | {label}")
                    ativas += 1
            elif resp.status_code == 404:
                print(f"  Cam {canal:>2}  INOPERANTE {nome_osd} (sem resposta)")
                inoperantes.append({"canal": canal, "nome": nome_osd})
            else:
                print(f"  Cam {canal:>2}  HTTP {resp.status_code}")
        except Exception as e:
            print(f"  Cam {canal:>2}  ERRO  {type(e).__name__}: {e}")

    return ativas, inoperantes


def _grav_intelbras(ip, porta, usuario, senhas, canais):
    """
    Verifica canais Intelbras via RPC2.

    Confirmado pelo HAR (10.99.23.4 MHDX 3004-C):
    Usa devVideoInput.factory.instance + devVideoInput.getMaxSize por canal.
    Canal com câmera conectada retorna width/height > 0 (ex: 1920x1080).
    Canal SEM câmera (inoperante) retorna width=0, height=0.

    Fluxo por canal (0-based):
      1. POST /RPC2 devVideoInput.factory.instance {channel: N} → object_id
      2. POST /RPC2 devVideoInput.getMaxSize {object: object_id} → {width, height}
      3. width == 0 e height == 0 → INOPERANTE

    Retorna (ativas, inoperantes).
    """
    session_id = None
    for senha in senhas:
        sid, _ = _rpc2_login(ip, porta, usuario, senha)
        if sid:
            session_id = sid
            break
    if not session_id:
        print(f"  FALHA  Nenhuma senha autenticou via RPC2")
        return 0, []

    # Nomes OSD dos canais
    nomes_resp  = _rpc2_call(ip, porta, session_id, "configManager.getConfig",
                              {"name": "ChannelTitle"})
    nomes_table = nomes_resp.get("params", {}).get("table", []) if nomes_resp.get("result") else []

    def _nome(idx):
        if idx < len(nomes_table):
            item = nomes_table[idx]
            return (item.get("Name", "") if isinstance(item, dict) else str(item)).strip()
        return f"Cam {idx+1:02d}"

    url_rpc = f"http://{ip}:{porta}/RPC2"
    hdrs    = {"Content-Type": "application/json"}
    req_id  = [100]

    def rpc_obj(method, obj_id, params=None):
        req_id[0] += 1
        payload = {"method": method, "params": params, "id": req_id[0],
                   "session": session_id, "object": obj_id}
        try:
            r = _http.post(url_rpc, json=payload, headers=hdrs, timeout=REQ_TIMEOUT)
            return r.json() if r.status_code == 200 else {"result": False}
        except Exception:
            return {"result": False}

    # NVR Intelbras (iNVD): getCameraState retorna Connected/Empty/Disconnected
    if _detectar_nvr(ip, porta, "intelbras", session_id=session_id):
        ativas, inoperantes, _ = _canais_inoperantes_nvr_intelbras(
            ip, porta, session_id, _nome, canais)
        return ativas, inoperantes

    # DVR analógico: devVideoInput.factory.instance + getMaxSize
    ativas      = 0
    inoperantes = []

    for canal in range(1, canais + 1):
        nome_osd = _nome(canal - 1)

        if _canal_ignorado(nome_osd):
            print(f"  Cam {canal:>2}  IGNORADO   {nome_osd}")
            continue

        # Cria objeto para o canal (0-based no protocolo Dahua)
        r_inst = _rpc2_call(ip, porta, session_id,
                             "devVideoInput.factory.instance",
                             {"channel": canal - 1})
        obj_id = r_inst.get("result") if isinstance(r_inst.get("result"), int) else None

        if obj_id is None:
            # Fallback: sem object_id não consegue verificar — assume ATIVA
            print(f"  Cam {canal:>2}  ATIVA      {nome_osd} (sem object_id)")
            ativas += 1
            continue

        # Lê resolução máxima — 0x0 indica sem sinal
        r_size = rpc_obj("devVideoInput.getMaxSize", obj_id)
        w = int(r_size.get("params", {}).get("width",  0) or 0)
        h = int(r_size.get("params", {}).get("height", 0) or 0)

        sem_sinal = (w == 0 and h == 0)

        if sem_sinal:
            print(f"  Cam {canal:>2}  INOPERANTE {nome_osd} | {w}x{h} (sem sinal)")
            inoperantes.append({"canal": canal, "nome": nome_osd})
        else:
            print(f"  Cam {canal:>2}  ATIVA      {nome_osd} | {w}x{h}")
            ativas += 1

    return ativas, inoperantes


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def verificar_cameras_inoperantes(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Verifica status dos canais — detecta câmeras inoperantes (NO VIDEO).

    Hikvision/JFL → VideoInput/channels/{N}: detecta resDesc=NO VIDEO
    Intelbras     → devVideoInput.factory.instance + getMaxSize por canal
                    width=0, height=0 → sem sinal → INOPERANTE
                    (confirmado no HAR: MHDX 3004-C, 10.99.23.4)

    Exemplos:
      verificar_cameras_inoperantes("482")
      verificar_cameras_inoperantes("546")
      verificar_cameras_inoperantes("4026")
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    _titulo(f"CAMERAS INOPERANTES  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo  : {dvr['modelo']}")
    print(f"  Tipo    : {dvr['tipo']}")
    print(f"  Canais  : {dvr['canais']}")
    print(f"  Usuario : {dvr['usuario']}")
    print(f"  Porta   : {porta_http}")

    print(f"\n[1/3] Ping HTTP -> {dvr['ip']}:{porta_http}")
    ok_http, motivo = _ping(dvr["ip"], porta_http)
    if not ok_http:
        print(f"  FALHA  {motivo}")
        ok_rtsp, _ = _ping(dvr["ip"], dvr.get("rtsp_port", 554))
        if ok_rtsp:
            print(f"  INFO: RTSP acessivel — DVR online, porta HTTP {porta_http} fechada")
            print(f"  Dica: tente porta 80 se o DVR perdeu configuracoes")
        else:
            print(f"  INFO: DVR offline")
        return
    print(f"  OK  Porta {porta_http} acessivel")

    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    canais = dvr["canais"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]

    print(f"\n[2/3] Autenticando ({len(senhas)} senha(s)) — Tipo: {tipo}")

    if tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas)
        if not auth_obj:
            return
        print(f"\n[3/3] Status dos canais via VideoInput (ISAPI)...")
        print(f"  Nota: INOPERANTE = camera apagada ou sem sinal (NO VIDEO)")
        ativas, inoperantes = _grav_videoinput(ip, porta_http, auth_obj, canais, tipo)
        print(f"  Senha valida: '{_mascara(senha_ok)}'")
    else:
        print(f"\n[3/3] Status dos canais via RPC2 (Intelbras)...")
        ativas, inoperantes = _grav_intelbras(ip, porta_http, user, senhas, canais)

    print()
    if inoperantes:
        nomes_inop = ", ".join(f"Cam {c['canal']} ({c['nome']})" for c in inoperantes)
        print(f"  ATENCAO  {len(inoperantes)} camera(s) inoperante(s): {nomes_inop}")
    else:
        print(f"  OK  Todas as cameras operando normalmente")
    print()
