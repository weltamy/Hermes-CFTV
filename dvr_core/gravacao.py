# -*- coding: utf-8 -*-
"""Gravacao por canal: hoje (verificar_gravacao_hoje) e ultimos 3 dias
(gravacao_ultimos_3dias), mais as buscas recentes por familia
(_gravacao_recente_hikvision / _intelbras), inclusive o fallback de substream.
(Fase 3d: recorte mecanico do dvr_tools.)"""
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from .sessao import _com_logout
from .config import REQ_TIMEOUT, BUSCA_GRAV_TIMEOUT, SERIE_ISAPI, porta_http_dvr
from .config import PORTA_HTTP_PADRAO, PORTA_FABRICA  # noqa: F401
from .http import _http
from .util import _mascara, _ping, _titulo, _xml_val, _xml_iter, _canal_ignorado
from .isapi import _autenticar_url
from .rpc2 import _rpc2_login, _rpc2_call
from .repo import carregar_dvr
from .cameras import _nomes_canais_isapi, _detectar_nvr, _canais_inoperantes_nvr_hik


# =============================================================================
# GRAVAÇÃO HOJE — verificar_gravacao_hoje
# =============================================================================

def _gravacao_recente_hikvision(ip, porta, auth_obj, canais: int,
                                 inicio=None, fim=None) -> dict:
    import uuid
    agora = datetime.now()
    if inicio is None:
        inicio = agora.replace(hour=0, minute=0, second=0, microsecond=0)
    if fim is None:
        fim = agora

    def fmt_iso(dt): return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    url       = f"http://{ip}:{porta}/ISAPI/ContentMgmt/search"
    nomes_osd = _nomes_canais_isapi(ip, porta, auth_obj)
    resultados = []

    for canal in range(1, canais + 1):
        nome_osd = nomes_osd.get(canal, f"Cam {canal:02d}")
        if _canal_ignorado(nome_osd):
            resultados.append({"canal": canal, "gravou_recente": None, "registros": 0,
                               "ultimo_registro": f"IGNORADO ({nome_osd})"})
            continue

        # Busca no stream principal (X01); se vier vazio, tenta o substream (X02).
        # Alguns DVRs gravam so o substream num canal (ex.: 733 Cam 1, 28/10/2026):
        # sem o fallback o canal aparecia como DESCONFIGURADO com gravacao no disco.
        try:
            res = None
            for track in (canal * 100 + 1, canal * 100 + 2):
                search_id = str(uuid.uuid4()).upper()
                xml_body  = (
                    f'<?xml version="1.0" encoding="utf-8"?>'
                    f'<CMSearchDescription>'
                    f'<searchID>{search_id}</searchID>'
                    f'<trackList><trackID>{track}</trackID></trackList>'
                    f'<timeSpanList><timeSpan>'
                    f'<startTime>{fmt_iso(inicio)}</startTime>'
                    f'<endTime>{fmt_iso(fim)}</endTime>'
                    f'</timeSpan></timeSpanList>'
                    f'<maxResults>10</maxResults>'
                    f'<searchResultPostion>0</searchResultPostion>'
                    f'<metadataList><metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor></metadataList>'
                    f'</CMSearchDescription>'
                )
                resp = _http.post(url, data=xml_body.encode("utf-8"), auth=auth_obj,
                                  headers={"Content-Type": "application/xml"},
                                  timeout=BUSCA_GRAV_TIMEOUT)
                if resp.status_code == 200:
                    root   = ET.fromstring(resp.text)
                    num    = int(_xml_val(root, "numOfMatches") or "0")
                    items  = list(_xml_iter(root, "searchMatchItem"))
                    ultimo = ""
                    if items:
                        span = list(_xml_iter(items[-1], "timeSpan"))
                        if span:
                            ultimo = (_xml_val(span[0], "startTime") or
                                      _xml_val(span[0], "endTime")).replace("T"," ").replace("Z","")[:19]
                    sub = track % 100 == 2
                    if num > 0:
                        res = {"canal": canal, "gravou_recente": True, "registros": num,
                               "ultimo_registro": (ultimo or "encontrado") + (" (substream)" if sub else ""),
                               "stream": "sub" if sub else "main"}
                        break
                    if res is None:
                        res = {"canal": canal, "gravou_recente": False, "registros": 0,
                               "ultimo_registro": "sem registros"}
                elif track % 100 == 1:
                    # Erro no principal: mantem o comportamento antigo, sem fallback
                    if resp.status_code == 404:
                        res = {"canal": canal, "gravou_recente": True,
                               "registros": -1, "ultimo_registro": "N/D"}
                    else:
                        res = {"canal": canal, "gravou_recente": None,
                               "registros": 0, "ultimo_registro": f"HTTP {resp.status_code}"}
                    break
                # erro no substream: fica com o resultado do principal (sem registros)
            resultados.append(res)
        except Exception as e:
            resultados.append({"canal": canal, "gravou_recente": None,
                               "registros": 0, "ultimo_registro": f"Erro: {type(e).__name__}"})
    return {"ok": True, "canais": resultados}


def _gravacao_recente_intelbras(ip, porta, session_id, canais: int,
                                 inicio=None, fim=None) -> dict:
    agora = datetime.now()
    if inicio is None:
        inicio = agora.replace(hour=0, minute=0, second=0, microsecond=0)
    if fim is None:
        fim = agora

    def _fmt_dahua(dt):
        return f"{dt.year}-{dt.month}-{dt.day} {dt.strftime('%H:%M:%S')}"

    url_rpc = f"http://{ip}:{porta}/RPC2"
    hdrs    = {"Content-Type": "application/json"}
    req_id  = [50]

    def rpc(payload):
        try:
            r = _http.post(url_rpc, json=payload, headers=hdrs, timeout=REQ_TIMEOUT)
            return r.json() if r.status_code == 200 else {"result": False}
        except Exception:
            return {"result": False}

    def nid():
        req_id[0] += 1; return req_id[0]

    nomes_resp  = _rpc2_call(ip, porta, session_id, "configManager.getConfig", {"name": "ChannelTitle"})
    nomes_table = nomes_resp.get("params", {}).get("table", []) if nomes_resp.get("result") else []

    def _nome(idx):
        if idx < len(nomes_table):
            item = nomes_table[idx]
            return (item.get("Name", "") if isinstance(item, dict) else str(item)).strip()
        return f"Cam {idx+1:02d}"

    resultados = []
    for canal in range(0, canais):
        nome_osd = _nome(canal)
        if _canal_ignorado(nome_osd):
            resultados.append({"canal": canal + 1, "gravou_recente": None, "registros": 0,
                               "ultimo_registro": f"IGNORADO ({nome_osd})"})
            continue

        r_c    = rpc({"method": "mediaFileFind.factory.create", "params": None,
                      "id": nid(), "session": session_id})
        obj_id = r_c.get("result")
        if not isinstance(obj_id, int):
            resultados.append({"canal": canal + 1, "gravou_recente": None,
                               "registros": 0, "ultimo_registro": "create falhou"})
            continue

        r_f = rpc({"method": "mediaFileFind.findFile",
                   "params": {"condition": {
                       "StartTime": _fmt_dahua(inicio), "EndTime": _fmt_dahua(fim),
                       "Types": ["dav"], "Flags": None, "Events": ["*"],
                       "Channel": canal, "VideoStream": "Main",
                   }},
                   "id": nid(), "session": session_id, "object": obj_id})

        gravou  = None   # None = não foi possível verificar
        found_count = 0
        ultimo      = ""
        if r_f.get("result") is True:
            r_n = rpc({"method": "mediaFileFind.findNextFile",
                       "params": {"count": 32},
                       "id": nid(), "session": session_id, "object": obj_id})
            p           = r_n.get("params", {})
            found_count = p.get("found", 0)
            infos       = p.get("infos", [])
            if infos:
                ultimo = infos[-1].get("StartTime", "") or infos[-1].get("EndTime", "")
            gravou = found_count > 0   # confirmado: True ou False

        rpc({"method": "mediaFileFind.close", "params": None,
             "id": nid(), "session": session_id, "object": obj_id})

        resultados.append({"canal": canal + 1, "gravou_recente": gravou,
                           "registros": found_count,
                           "ultimo_registro": ultimo or ("sem gravacao" if gravou is False else "N/D")})
    return {"ok": True, "canais": resultados}


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def verificar_gravacao_hoje(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Verifica se o DVR tem gravações reais hoje (desde meia-noite).
    Confirma arquivo gravado no disco — diferente de "canal ativo".

    Exemplos:
      verificar_gravacao_hoje("482")
      verificar_gravacao_hoje("546")
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    agora       = datetime.now()
    inicio_hoje = agora.replace(hour=0, minute=0, second=0, microsecond=0)

    _titulo(f"GRAVACOES HOJE  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo  : {dvr['modelo']}")
    print(f"  Tipo    : {dvr['tipo']}")
    print(f"  Canais  : {dvr['canais']}")
    print(f"  Periodo : {inicio_hoje.strftime('%Y-%m-%d %H:%M')} ate agora ({agora.strftime('%H:%M:%S')})")

    ok_http, motivo = _ping(dvr["ip"], porta_http)
    if not ok_http:
        print(f"  FALHA  Porta {porta_http} inacessivel: {motivo}"); return

    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    canais = dvr["canais"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]
    resultado = None

    if tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas, verbose=False)
        if not auth_obj:
            print(f"  FALHA  Autenticacao falhou"); return
        print(f"  Auth OK ('{_mascara(senha_ok)}') — buscando via ISAPI...")
        resultado = _gravacao_recente_hikvision(ip, porta_http, auth_obj, canais, inicio=inicio_hoje)
    else:
        for senha in senhas:
            session_id, _ = _rpc2_login(ip, porta_http, user, senha)
            if session_id:
                print(f"  Auth OK ('{_mascara(senha)}') — buscando via RPC2...")
                resultado = _gravacao_recente_intelbras(ip, porta_http, session_id, canais, inicio=inicio_hoje)
                break

    if not resultado:
        print(f"  FALHA  Autenticacao ou busca falhou"); return

    canais_res = resultado.get("canais", [])
    gravando   = sum(1 for c in canais_res if c.get("gravou_recente") is True)
    nao_gravou = [c for c in canais_res
                  if c.get("gravou_recente") is False
                  and "IGNORADO" not in str(c.get("ultimo_registro", ""))]
    sem_dados  = sum(1 for c in canais_res
                     if c.get("gravou_recente") is None
                     and "IGNORADO" not in str(c.get("ultimo_registro", "")))

    print(f"\n  {'CAM':<5} {'GRAVOU HOJE?':<14} {'REGISTROS':<12} {'ULTIMO REGISTRO'}")
    print(f"  {'-'*5} {'-'*14} {'-'*12} {'-'*25}")
    for c in canais_res:
        grav = c.get("gravou_recente")
        ult  = str(c.get("ultimo_registro", ""))
        if "IGNORADO" in ult:   flag = "IGNORADO"
        elif grav is True:      flag = "SIM"
        elif grav is None:      flag = "N/D"
        else:                   flag = "NAO"
        reg = str(c.get("registros", "?")) if "IGNORADO" not in ult else "-"
        print(f"  {c['canal']:<5} {flag:<14} {reg:<12} {ult[:25]}")

    print()
    if nao_gravou:
        nomes = ", ".join(f"Cam {c['canal']}" for c in nao_gravou)
        print(f"  ATENCAO  Sem gravacao hoje: {nomes}")
    elif gravando > 0 and sem_dados:
        # 482 em 29/10: 1 SIM + 3 N/D saia "OK Todas as cameras gravando hoje"
        print(f"  PARCIAL  {gravando} canal(is) gravando hoje; {sem_dados} sem resposta (ver nota)")
    elif gravando > 0:
        print(f"  OK  Todas as cameras gravando hoje ({gravando} canal(is) com registros)")
    if sem_dados > 0:
        # N/D por timeout e link/DVR lento, nao firmware sem a busca (482 em 29/10:
        # os 4 canais "Erro: ReadTimeout" saiam como "endpoint nao suportado").
        expirou = sum(1 for c in canais_res if "timeout" in str(c.get("ultimo_registro", "")).lower())
        if expirou:
            print(f"  Nota    : {sem_dados} canal(is) N/D — {expirou} por TIMEOUT na busca "
                  f"(link ou DVR lento; repita a consulta)")
        else:
            print(f"  Nota    : {sem_dados} canal(is) N/D — endpoint nao suportado pelo firmware")
    print()



# =============================================================================
# GRAVAÇÃO ÚLTIMOS 3 DIAS — gravacao_ultimos_3dias
# =============================================================================

@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def gravacao_ultimos_3dias(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Verifica gravações dos últimos 3 dias por canal, dia a dia.
    Objetivo: identificar canais que pararam de gravar (sem gravação por dia inteiro).

    Comportamento:
      - Canais com NO VIDEO ou SEM CAMERA são ignorados (sem câmera física)
      - Canais com gravação em pelo menos 1 dos 3 dias → OK
      - Canais sem nenhuma gravação nos 3 dias → DESCONFIGURADO
      - Canais com gravação parcial (alguns dias sem, outros com) → INTERMITENTE

    Dias verificados: hoje, ontem e anteontem (D-0, D-1, D-2).

    Exemplos:
      gravacao_ultimos_3dias("482")
      gravacao_ultimos_3dias("546")
      gravacao_ultimos_3dias("4026")
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    agora  = datetime.now()
    hoje   = agora.date()

    # Monta os 3 períodos: cada dia das 00:00 às 23:59:59
    dias = []
    for d in range(3):
        data    = hoje - timedelta(days=d)
        inicio  = datetime(data.year, data.month, data.day, 0, 0, 0)
        fim_dia = datetime(data.year, data.month, data.day, 23, 59, 59)
        # Dia atual: fim é agora (não 23:59 de um dia futuro)
        fim     = min(fim_dia, agora)
        label   = "Hoje" if d == 0 else (f"D-{d} ({data.strftime('%d/%m')})")
        dias.append({"inicio": inicio, "fim": fim, "label": label, "data": data})

    _titulo(f"GRAVACAO ULTIMOS 3 DIAS  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo  : {dvr['modelo']}")
    print(f"  Tipo    : {dvr['tipo']}")
    print(f"  Canais  : {dvr['canais']}")
    print(f"  Periodo : {dias[-1]['data'].strftime('%d/%m/%Y')} ate {hoje.strftime('%d/%m/%Y')}")
    print(f"  Objetivo: detectar canais sem gravacao (possivelmente desconfigurados)")

    ok_http, motivo = _ping(dvr["ip"], porta_http)
    if not ok_http:
        print(f"  FALHA  Porta {porta_http} inacessivel: {motivo}"); return

    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    canais = dvr["canais"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]

    # ── Autentica ─────────────────────────────────────────────────────────────
    auth_obj   = None
    session_id = None

    if tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas,
                                              verbose=False)
        if not auth_obj:
            print(f"  FALHA  Autenticacao falhou"); return
        print(f"  Auth OK ('{_mascara(senha_ok)}')")
        # NVR Hikvision: usa InputProxy/channels/status
        # DVR analógico: VideoInput resDesc=NO VIDEO
        nomes_osd = _nomes_canais_isapi(ip, porta_http, auth_obj)
        canais_no_video = set()
        if _detectar_nvr(ip, porta_http, tipo, auth_obj=auth_obj):
            _, inop_nvr, ign_nvr = _canais_inoperantes_nvr_hik(
                ip, porta_http, auth_obj, nomes_osd, canais)
            # Ignora: slots sem câmera configurada (ign_nvr)
            #       + câmeras INOPERANTE (online=False) — offline = sem gravação esperado
            canais_no_video.update(ign_nvr)
            canais_no_video.update(c["canal"] for c in inop_nvr)
        else:
            for canal in range(1, canais + 1):
                nome = nomes_osd.get(canal, "")
                if _canal_ignorado(nome):
                    canais_no_video.add(canal)
                    continue
                url_vi = f"http://{ip}:{porta_http}/ISAPI/System/Video/inputs/channels/{canal}"
                try:
                    r = _http.get(url_vi, auth=auth_obj, timeout=REQ_TIMEOUT)
                    if r.status_code == 200:
                        root = ET.fromstring(r.text)
                        res  = (_xml_val(root, "resDesc") or "").upper()
                        if "NO VIDEO" in res or res in ("NOVIDEO", "0X0"):
                            canais_no_video.add(canal)
                except Exception:
                    pass  # falha na sonda → não ignora o canal

    else:
        # Intelbras: autentica e detecta canais sem sinal
        for senha in senhas:
            sid, _ = _rpc2_login(ip, porta_http, user, senha)
            if sid:
                session_id = sid
                senha_ok   = senha
                break
        if not session_id:
            print(f"  FALHA  Autenticacao falhou"); return
        print(f"  Auth OK ('{_mascara(senha_ok)}')")

        nomes_resp  = _rpc2_call(ip, porta_http, session_id, "configManager.getConfig",
                                  {"name": "ChannelTitle"})
        nomes_table = nomes_resp.get("params", {}).get("table", []) if nomes_resp.get("result") else []

        def _nome_int(idx):
            item = nomes_table[idx] if idx < len(nomes_table) else {}
            return (item.get("Name","") if isinstance(item, dict) else str(item)).strip()

        canais_no_video = set()

        if _detectar_nvr(ip, porta_http, "intelbras", session_id=session_id):
            # NVR Intelbras: getCameraState
            # Apenas Empty (slot sem câmera) → IGNORADO.
            # Disconnected/Idle: câmera configurada mas offline → mantém ativo
            # para detectar DESCONFIGURADO (sem gravação nos 3 dias).
            resp_cs = _rpc2_call(ip, porta_http, session_id,
                                  "LogicDeviceManager.getCameraState",
                                  {"uniqueChannels": [-1]})
            for s in resp_cs.get("params", {}).get("states", []):
                if s.get("connectionState") == "Empty":
                    canais_no_video.add(s["channel"] + 1)
            for idx in range(canais):
                if _canal_ignorado(_nome_int(idx)):
                    canais_no_video.add(idx + 1)
        else:
            # DVR Intelbras: devVideoInput.factory.instance + getMaxSize
            url_rpc = f"http://{ip}:{porta_http}/RPC2"
            hdrs_vi = {"Content-Type": "application/json"}
            req_vi  = [200]
            for idx in range(canais):
                nome = _nome_int(idx)
                if _canal_ignorado(nome):
                    canais_no_video.add(idx + 1)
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
                            canais_no_video.add(idx + 1)
                except Exception:
                    pass

    ignorados_total = len(canais_no_video)
    canais_ativos   = [c for c in range(1, canais + 1) if c not in canais_no_video]

    print(f"  Canais ativos  : {len(canais_ativos)}  |  Ignorados: {ignorados_total} (NO VIDEO / SEM CAMERA / sem sinal)")
    print()

    # ── Busca gravações por dia para cada canal ativo ─────────────────────────
    # Estrutura: resultados[canal] = {dia_label: bool}
    gravacoes = {canal: {} for canal in canais_ativos}

    for dia in dias:
        print(f"  Buscando {dia['label']} ({dia['inicio'].strftime('%d/%m')} "
              f"{dia['inicio'].strftime('%H:%M')} — {dia['fim'].strftime('%H:%M')})...")

        if tipo in SERIE_ISAPI:
            meta = _gravacao_recente_hikvision(ip, porta_http, auth_obj, canais,
                                               inicio=dia["inicio"], fim=dia["fim"])
        else:
            meta = _gravacao_recente_intelbras(ip, porta_http, session_id, canais,
                                               inicio=dia["inicio"], fim=dia["fim"])

        if not meta:
            for canal in canais_ativos:
                gravacoes[canal][dia["label"]] = None
            continue

        for c in meta.get("canais", []):
            num = c["canal"]
            if num not in gravacoes:
                continue
            ult = str(c.get("ultimo_registro", ""))
            if "IGNORADO" in ult:
                gravacoes[num][dia["label"]] = None   # ignorado neste dia
            else:
                # Preserva None (falha de leitura) — não usa bool()
                gravacoes[num][dia["label"]] = c.get("gravou_recente")

    # ── Tabela de resultado ───────────────────────────────────────────────────
    labels_dias = [d["label"] for d in dias]
    col_w       = max(len(l) for l in labels_dias) + 2

    header_dias = "  ".join(f"{l:<{col_w}}" for l in labels_dias)
    print(f"\n  {'CAM':<5} {'STATUS':<18} {header_dias} {'DIAGNOSTICO'}")
    print(f"  {'-'*5} {'-'*18} {'  '.join('-'*col_w for _ in dias)} {'-'*25}")

    canais_ok            = []
    canais_desconfig     = []
    canais_intermitentes = []

    for canal in canais_ativos:
        dias_grav   = gravacoes[canal]
        flags_dias  = []
        dias_com    = 0
        dias_sem    = 0
        dias_nd     = 0

        for label in labels_dias:
            val = dias_grav.get(label)
            if val is True:
                flags_dias.append(f"{'SIM':<{col_w}}")
                dias_com += 1
            elif val is False:
                flags_dias.append(f"{'NAO':<{col_w}}")
                dias_sem += 1
            else:
                flags_dias.append(f"{'N/D':<{col_w}}")
                dias_nd += 1

        # Define status do canal
        if dias_com == len(dias):
            status_canal  = "OK"
            diagnostico   = "gravando normalmente"
            canais_ok.append(canal)
        elif dias_com > 0:
            status_canal  = "INTERMITENTE"
            diagnostico   = f"{dias_com}/{len(dias)} dias com gravacao"
            canais_intermitentes.append(canal)
        elif dias_nd > 0:
            # Verificação incompleta — leitura falhou em ≥1 dia; sem evidência suficiente
            status_canal  = "LEITURA PARCIAL"
            diagnostico   = f"falha em {dias_nd} dia(s) — sem evidencia"
        elif dias_sem > 0:
            # Todos os dias consultados, todos confirmaram sem gravação
            status_canal  = "DESCONFIGURADO"
            diagnostico   = "sem gravacao nos 3 dias"
            canais_desconfig.append(canal)
        else:
            status_canal  = "N/D"
            diagnostico   = "nenhuma leitura concluida"

        linha_dias = "  ".join(flags_dias)
        print(f"  {canal:<5} {status_canal:<18} {linha_dias} {diagnostico}")

    # ── Resumo ────────────────────────────────────────────────────────────────
    print()
    if not canais_desconfig and not canais_intermitentes:
        print(f"  OK  Todos os {len(canais_ativos)} canal(is) gravando nos ultimos 3 dias")
    else:
        if canais_desconfig:
            nomes = ", ".join(f"Cam {c}" for c in canais_desconfig)
            print(f"  DESCONFIGURADO  Sem gravacao nos 3 dias: {nomes}")
            print(f"  Verifique: cabo, configuracao de agenda, canal habilitado no DVR")
        if canais_intermitentes:
            nomes = ", ".join(f"Cam {c}" for c in canais_intermitentes)
            print(f"  INTERMITENTE    Gravacao irregular: {nomes}")
            print(f"  Verifique: perda de sinal, reinicializacoes do DVR, problemas de HD")
    if ignorados_total:
        print(f"  Nota  : {ignorados_total} canal(is) ignorado(s) (NO VIDEO / SEM CAMERA)")
    print()
