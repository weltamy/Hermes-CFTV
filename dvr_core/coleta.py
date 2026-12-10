# -*- coding: utf-8 -*-
"""Coleta silenciosa usada por monitor/diagnostico/retencao: confirmar que o IP
e o DVR certo, pre-verificar acesso (auth + sessao numa ida so), canais
ignorados e gravacao de 3 dias em dict. (Fase 3f: recorte mecanico do dvr_tools.)"""
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from .config import REQ_TIMEOUT, SERIE_ISAPI, SERIE_ONVIF, porta_http_de, PORTA_FABRICA
from .http import _http
from .util import _ping, _xml_val, _canal_ignorado
from .isapi import _AUTH_ESQUEMA, _autenticar_url
from .rpc2 import _rpc2_login, _rpc2_call
from .cameras import _nomes_canais_isapi, _detectar_nvr, _canais_inoperantes_nvr_hik
from .gravacao import _gravacao_recente_hikvision, _gravacao_recente_intelbras
from .sem_video import confirmar_sem_video_isapi
try:
    from . import onvif as ONVIF
except Exception:            # pragma: no cover
    ONVIF = None


def _confirmar_dvr_no_ip(ip: str, porta: int, tipo: str) -> bool:
    """
    Verifica se o equipamento no IP é realmente um DVR do tipo esperado,
    antes de autenticar. Faz uma requisição sem credenciais e analisa a resposta.

    Hikvision/JFL: GET /ISAPI/System/deviceInfo sem auth → espera 401
      com WWW-Authenticate: Digest. Qualquer outro equipamento (câmera IP,
      roteador, NAS) retorna resposta diferente — 200 sem auth, 404, ou
      WWW-Authenticate: Basic sem realm Hikvision.

    Intelbras: POST /RPC2_Login sem senha → espera JSON com random/realm/session.
      Outro equipamento retorna HTML ou JSON diferente.

    Retorna True se parece ser o DVR esperado, False se parece outro equipamento.
    """
    try:
        if tipo in SERIE_ONVIF:
            # INPEX/Uniview: POST SOAP sem WS-Security. O gravador responde
            # 400 "Sender not Authorized" — a propria recusa e a assinatura.
            return bool(ONVIF and ONVIF.e_gravador_onvif(ip, porta))

        if tipo in SERIE_ISAPI:
            url = f"http://{ip}:{porta}/ISAPI/System/deviceInfo"
            r = _http.get(url, timeout=REQ_TIMEOUT)
            if r.status_code == 401:
                www = r.headers.get("WWW-Authenticate", "").lower()
                # Mesma sonda sem senha do _esquema_auth: aproveita e guarda o
                # esquema anunciado (evita outra requisicao na autenticacao).
                if "digest" in www:
                    _AUTH_ESQUEMA[(ip, int(porta))] = "digest"
                elif "basic" in www:
                    _AUTH_ESQUEMA[(ip, int(porta))] = "basic"
                # DVR Hikvision/JFL sempre retorna Digest com realm
                return "digest" in www and "realm" in www
            if r.status_code == 200:
                # Alguns DVRs retornam 200 sem auth — verifica se é XML ISAPI
                ct = r.headers.get("Content-Type", "").lower()
                return "xml" in ct or "<DeviceInfo" in r.text or "<deviceInfo" in r.text
            return False  # 404, 403, etc → não é DVR

        else:  # Intelbras
            url = f"http://{ip}:{porta}/RPC2_Login"
            r = _http.post(url,
                              json={"method": "global.login",
                                    "params": {"userName": "x", "password": "",
                                               "clientType": "Web3.0"}, "id": 1},
                              headers={"Content-Type": "application/json"},
                              timeout=REQ_TIMEOUT)
            if r.status_code == 200:
                try:
                    data = r.json()
                    params = data.get("params", {})
                    # DVR Dahua/Intelbras retorna random + realm + session
                    return bool(params.get("random") and params.get("realm"))
                except Exception:
                    return False
            return False

    except Exception:
        return False


def _pre_verificar_acesso(dvr, porta_http) -> dict:
    """
    Verifica conectividade e autenticação UMA vez antes de rodar os 5 testes.
    Evita 5 timeouts consecutivos caso o DVR esteja offline ou com senha errada.

    Inclui sonda de identidade: se a porta responde mas a autenticação falha,
    verifica se o equipamento no IP realmente é um DVR do tipo esperado.
    Outro equipamento (câmera, roteador) que pegou o IP → retorna "offline".

    Retorna dict com:
      status   : "offline" | "auth_falhou" | "outro_equipamento" | "ok"
      motivo   : texto do erro
      dica     : sugestão de correção
    """
    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    senhas = dvr["fila_senhas"]

    # Familias ONVIF so atendem na 80 — corrige a porta antes de qualquer ping.
    if tipo in SERIE_ONVIF:
        porta_http = porta_http_de(tipo, porta_http)

    ok_http, motivo_http = _ping(ip, porta_http)
    if not ok_http:
        # Testa a porta de fabrica para detectar DVR que perdeu configuracao
        ok_p80 = False if porta_http == PORTA_FABRICA else _ping(ip, PORTA_FABRICA)[0]
        if ok_p80 and _confirmar_dvr_no_ip(ip, PORTA_FABRICA, tipo):
            return {"status": "desconfigurado",
                    "motivo": f"porta {porta_http} sem resposta, DVR respondendo na porta {PORTA_FABRICA}",
                    "dica": f"Execute as funcoes com porta_http={PORTA_FABRICA}"}
        ok_rtsp, _ = _ping(ip, dvr["rtsp_port"], timeout=2)
        sufixo = " — DVR online (RTSP ok)" if ok_rtsp else " — sem resposta"
        return {"status": "offline",
                "motivo": f"porta {porta_http} inacessivel ({motivo_http}){sufixo}",
                "dica": ""}

    if tipo in SERIE_ONVIF:
        if ONVIF is None:
            return {"status": "auth_falhou",
                    "motivo": "onvif_tools indisponivel no servidor",
                    "dica": "Confirme que onvif_tools.py esta ao lado de dvr_tools.py"}
        senha_ok, info = ONVIF.autenticar(ip, porta_http, user, senhas)
        if senha_ok:
            return {"status": "ok", "auth_obj": None, "session_id": None,
                    "senha_ok": senha_ok, "onvif_info": info}
        if not _confirmar_dvr_no_ip(ip, porta_http, tipo):
            return {"status": "offline",
                    "motivo": "outro equipamento detectado no IP — gravador pode estar offline",
                    "dica": "Outro dispositivo assumiu o IP"}
        return {"status": "auth_falhou",
                "motivo": f"nenhuma das {len(senhas)} senha(s) autenticou via ONVIF",
                "dica": "Verifique as senhas no saida_bot.json"}

    if tipo in SERIE_ISAPI:
        url_test = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_test, user, senhas,
                                              verbose=False)
        if not auth_obj:
            # Porta aberta mas autenticação falhou — confirma se é o DVR
            if not _confirmar_dvr_no_ip(ip, porta_http, tipo):
                return {"status": "offline",
                        "motivo": "outro equipamento detectado no IP — DVR pode estar offline",
                        "dica": "Outro dispositivo assumiu o IP do DVR"}
            return {"status": "auth_falhou",
                    "motivo": f"nenhuma das {len(senhas)} senha(s) autenticou via ISAPI",
                    "dica": "Verifique as senhas no saida_bot.json"}
        return {"status": "ok", "auth_obj": auth_obj, "session_id": None,
                "senha_ok": senha_ok}
    else:
        for senha in senhas:
            sid, _ = _rpc2_login(ip, porta_http, user, senha)
            if sid:
                return {"status": "ok", "auth_obj": None, "session_id": sid,
                        "senha_ok": senha}
        # RPC2 falhou — confirma se é o DVR Intelbras
        if not _confirmar_dvr_no_ip(ip, porta_http, tipo):
            return {"status": "offline",
                    "motivo": "outro equipamento detectado no IP — DVR pode estar offline",
                    "dica": "Outro dispositivo assumiu o IP do DVR"}
        return {"status": "auth_falhou",
                "motivo": f"nenhuma das {len(senhas)} senha(s) autenticou via RPC2",
                "dica": "Verifique as senhas no saida_bot.json"}


def _canais_ignorados_dados(ip, porta_http, tipo, canais,
                            auth_obj=None, session_id=None) -> set:
    """
    Canais que nao devem entrar em nenhuma analise de gravacao: slot sem camera
    configurada, entrada com NO VIDEO, camera IP inoperante e nome na lista de
    ignorados (SEM CAMERA / etc).

    Extraida de _gravacao_3dias_dados para que a analise de retencao use
    exatamente o mesmo critério — sondar um canal sem camera devolvia 0 dias e
    rebaixava o equipamento inteiro.
    """
    # Detecta canais ignorados (SEM CAMERA / NO VIDEO)
    canais_ignorados = set()

    if tipo in SERIE_ISAPI:
        nomes_osd = _nomes_canais_isapi(ip, porta_http, auth_obj)
        if _detectar_nvr(ip, porta_http, tipo, auth_obj=auth_obj):
            # NVR Hikvision: ignora slots vazios + câmeras inoperantes
            _, inop_nvr, ign_nvr = _canais_inoperantes_nvr_hik(
                ip, porta_http, auth_obj, nomes_osd, canais)
            canais_ignorados.update(ign_nvr)
            canais_ignorados.update(c["canal"] for c in inop_nvr)
        else:
            for canal in range(1, canais + 1):
                nome = nomes_osd.get(canal, "")
                if _canal_ignorado(nome):
                    canais_ignorados.add(canal); continue
                url_vi = f"http://{ip}:{porta_http}/ISAPI/System/Video/inputs/channels/{canal}"
                try:
                    r = _http.get(url_vi, auth=auth_obj, timeout=REQ_TIMEOUT)
                    if r.status_code == 200:
                        root = ET.fromstring(r.text)
                        res  = (_xml_val(root, "resDesc") or "").upper()
                        if "NO VIDEO" in res or res in ("NOVIDEO", "0X0"):
                            canais_ignorados.add(canal)
                except Exception:
                    pass
    else:
        nomes_resp  = _rpc2_call(ip, porta_http, session_id,
                                  "configManager.getConfig", {"name": "ChannelTitle"})
        nomes_table = nomes_resp.get("params", {}).get("table", []) if nomes_resp.get("result") else []

        def _nome_3d(idx):
            item = nomes_table[idx] if idx < len(nomes_table) else {}
            return (item.get("Name","") if isinstance(item, dict) else str(item)).strip()

        if _detectar_nvr(ip, porta_http, "intelbras", session_id=session_id):
            # NVR Intelbras: só Empty (slot vazio) → ignorado
            resp_cs = _rpc2_call(ip, porta_http, session_id,
                                  "LogicDeviceManager.getCameraState",
                                  {"uniqueChannels": [-1]})
            for s in resp_cs.get("params", {}).get("states", []):
                if s.get("connectionState") == "Empty":
                    canais_ignorados.add(s["channel"] + 1)
            for idx in range(canais):
                if _canal_ignorado(_nome_3d(idx)):
                    canais_ignorados.add(idx + 1)
        else:
            # DVR Intelbras: devVideoInput.factory.instance + getMaxSize
            url_rpc = f"http://{ip}:{porta_http}/RPC2"
            hdrs_vi = {"Content-Type": "application/json"}
            req_vi  = [200]
            for idx in range(canais):
                nome = _nome_3d(idx)
                if _canal_ignorado(nome):
                    canais_ignorados.add(idx + 1)
                    continue
                req_vi[0] += 1
                try:
                    r_inst = _http.post(url_rpc,
                        json={"method": "devVideoInput.factory.instance",
                              "params": {"channel": idx},
                              "id": req_vi[0], "session": session_id},
                        headers=hdrs_vi, timeout=REQ_TIMEOUT)
                    obj_id = r_inst.json().get("result") if r_inst.status_code == 200 else None
                    if isinstance(obj_id, int):
                        req_vi[0] += 1
                        r_size = _http.post(url_rpc,
                            json={"method": "devVideoInput.getMaxSize",
                                  "params": None,
                                  "id": req_vi[0], "session": session_id,
                                  "object": obj_id},
                            headers=hdrs_vi, timeout=REQ_TIMEOUT)
                        p = r_size.json().get("params", {}) if r_size.status_code == 200 else {}
                        if int(p.get("width", 0) or 0) == 0 and int(p.get("height", 0) or 0) == 0:
                            canais_ignorados.add(idx + 1)
                except Exception:
                    pass

    return canais_ignorados


def _gravacao_3dias_dados(ip, porta_http, tipo, canais, auth_obj, session_id) -> dict:
    """
    Versão silenciosa de gravacao_ultimos_3dias para uso interno no monitorar.
    Retorna:
      {
        "canais_desconfig":     [1, 3, 5],   # sem gravacao nos 3 dias
        "canais_intermitentes": [2],
        "canais_ok":            [4],
        "canais_ignorados":     [6, 7, 8],
        "total_ativos":         5,
      }
    """
    agora = datetime.now()
    hoje  = agora.date()

    dias = []
    for d in range(3):
        data   = hoje - timedelta(days=d)
        inicio = datetime(data.year, data.month, data.day, 0, 0, 0)
        fim    = min(datetime(data.year, data.month, data.day, 23, 59, 59), agora)
        dias.append({"inicio": inicio, "fim": fim, "label": f"D{d}"})

    # Detecta canais ignorados (SEM CAMERA / NO VIDEO)
    canais_ignorados = _canais_ignorados_dados(
        ip, porta_http, tipo, canais, auth_obj, session_id)

    canais_ativos = [c for c in range(1, canais + 1) if c not in canais_ignorados]
    gravacoes     = {c: {} for c in canais_ativos}

    for dia in dias:
        if tipo in SERIE_ISAPI:
            meta = _gravacao_recente_hikvision(ip, porta_http, auth_obj, canais,
                                               inicio=dia["inicio"], fim=dia["fim"])
        else:
            meta = _gravacao_recente_intelbras(ip, porta_http, session_id, canais,
                                               inicio=dia["inicio"], fim=dia["fim"])
        if not meta:
            continue
        for c in meta.get("canais", []):
            num = c["canal"]
            if num not in gravacoes: continue
            ult = str(c.get("ultimo_registro", ""))
            if "IGNORADO" not in ult:
                # Preserva None (falha de consulta) — não usa bool()
                gravacoes[num][dia["label"]] = c.get("gravou_recente")

    canais_ok            = []
    canais_desconfig     = []
    canais_intermitentes = []
    canais_ping_alto     = []

    for canal in canais_ativos:
        dias_grav = gravacoes[canal]
        dias_com  = sum(1 for v in dias_grav.values() if v is True)
        dias_sem  = sum(1 for v in dias_grav.values() if v is False)
        dias_nd   = sum(1 for v in dias_grav.values() if v is None)

        if dias_com == len(dias):
            # Todos os 3 dias com gravação confirmada
            canais_ok.append(canal)
        elif dias_com > 0:
            # Pelo menos 1 dia com gravação confirmada → intermitente
            canais_intermitentes.append(canal)
        elif dias_nd > 0:
            # Nenhum dia gravando, mas ≥1 leitura falhou — sem evidência completa
            # Leitura parcial não confirma DESCONFIGURADO → PING ALTO
            canais_ping_alto.append(canal)
        elif dias_sem > 0:
            # Verificação completa (dias_nd == 0): todos os dias confirmaram sem gravação
            canais_desconfig.append(canal)
        else:
            # Nenhuma evidência em nenhum sentido — todas as consultas falharam
            canais_ping_alto.append(canal)

    # Dupla checagem (status do canal + snapshot) antes de acusar DESCONFIGURADO:
    # canal sem camera pode mostrar a tela "sem video" com resDesc de resolucao
    # (DVR 460, 09/12/2026). Confirmado -> camera sem sinal, nao desconfigurado.
    sem_video = {}
    if tipo in SERIE_ISAPI and canais_desconfig:
        sem_video = confirmar_sem_video_isapi(ip, porta_http, auth_obj, canais_desconfig)
        canais_desconfig = [c for c in canais_desconfig if c not in sem_video]

    return {
        "canais_desconfig":     canais_desconfig,
        "canais_sem_video":     sorted(sem_video),
        "sem_video_motivo":     sem_video,
        "canais_intermitentes": canais_intermitentes,
        "canais_ok":            canais_ok,
        "canais_ping_alto":     canais_ping_alto,
        "canais_ignorados":     sorted(canais_ignorados),
        "total_ativos":         len(canais_ativos),
    }
