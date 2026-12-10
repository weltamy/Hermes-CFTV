# -*- coding: utf-8 -*-
"""Diagnostico completo do terminal: testar() encadeia serial, HD, cameras,
3 dias, data/hora e gravacao de hoje (ramo ONVIF em _testar_onvif).
(Fase 3h: recorte mecanico do dvr_tools.)"""
import xml.etree.ElementTree as ET
from datetime import datetime

from .sessao import _com_logout
from .config import REQ_TIMEOUT, SERIE_ISAPI, SERIE_ONVIF, porta_http_de, porta_http_dvr
from .config import PORTA_HTTP_PADRAO, PORTA_FABRICA  # noqa: F401
from .http import _http
from .util import _mascara, _xml_val, _xml_iter
from .isapi import _autenticar_url
from .rpc2 import _rpc2_login, _rpc2_call
from .repo import carregar_dvr
from .coleta import _pre_verificar_acesso
from .serial import verificar_serial
from .hd import verificar_hd
from .cameras import verificar_cameras_inoperantes
from .gravacao import verificar_gravacao_hoje, gravacao_ultimos_3dias
from .datahora import verificar_datetime
from .monitorar import _testar_onvif


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def testar(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Diagnóstico completo do DVR — executa 6 testes em sequência:
      1. verificar_serial           — serial, modelo, firmware (MAC: so ISAPI/RPC2)
      2. verificar_hd               — capacidade e uso do HD
      3. verificar_cameras_inoperantes — câmeras com NO VIDEO
      4. gravacao_ultimos_3dias     — canais desconfigurados (pula se ERRO DE HD)
      5. verificar_datetime         — relógio sincronizado
      6. verificar_gravacao_hoje    — arquivos gravados desde meia-noite

    Faz pré-verificação de conectividade e autenticação UMA vez antes
    de iniciar. Se o DVR estiver offline ou a senha errada, encerra
    imediatamente sem tentar os 5 testes.

    Exemplos:
      testar("482")
      testar("546")
      testar("4026")
      testar("809", porta_http=80)
      testar("409", senha_forcada="<senha tecnico>")
    """
    dvr = carregar_dvr(codigo)
    if not dvr:
        return
    porta_http = porta_http_dvr(dvr, porta_http)

    SEP62 = "=" * 62
    agora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    print(f"\n{SEP62}")
    print(f"  DIAGNOSTICO COMPLETO  | {dvr['codigo']} | {dvr['ip']} |  {agora}")
    print(f"{SEP62}")

    if senha_forcada:
        dvr["fila_senhas"] = [senha_forcada]

    # ── Pré-verificação ───────────────────────────────────────────────────────
    print(f"  Verificando acesso...")
    acesso = _pre_verificar_acesso(dvr, porta_http)

    if acesso["status"] == "offline":
        print(f"  DVR OFFLINE  |  {acesso['motivo']}")
        if acesso.get("dica"):
            print(f"  Dica: {acesso['dica']}")
        print(f"{SEP62}")
        print(f"  Diagnostico encerrado — DVR inacessivel.")
        print(f"{SEP62}\n")
        return

    if acesso["status"] == "auth_falhou":
        print(f"  FALHA AUTENTICACAO  |  {acesso['motivo']}")
        if acesso.get("dica"):
            print(f"  Dica: {acesso['dica']}")
        print(f"{SEP62}")
        print(f"  Diagnostico encerrado — sem acesso valido.")
        print(f"{SEP62}\n")
        return

    senha_ok = acesso.get("senha_ok", "")
    print(f"  Online  |  Auth OK ('{_mascara(senha_ok)}')")
    print()

    # ── Familias ONVIF: bateria propria ───────────────────────────────────────
    # HD, gravacao e cameras inoperantes dependem de ISAPI/RPC2 e nao existem
    # aqui. Rodar os testes padrao so produziria 5 falhas enganosas.
    if dvr["tipo"] in SERIE_ONVIF:
        _testar_onvif(dvr, codigo, porta_http_de(dvr["tipo"], porta_http),
                      senha_ok, senha_forcada)
        print(f"{SEP62}")
        print(f"  Diagnostico concluido.")
        print(f"{SEP62}\n")
        return

    # ── Teste 1: Serial ───────────────────────────────────────────────────────
    verificar_serial(codigo, porta_http, senha_forcada)

    # ── Teste 2: HD ───────────────────────────────────────────────────────────
    # Verifica status do HD internamente para decidir se pula o teste de gravações
    ip_t   = dvr["ip"]
    tipo_t = dvr["tipo"]
    senhas_t = [senha_forcada] if senha_forcada else dvr["fila_senhas"]
    _erro_hd_testar = False
    if tipo_t in SERIE_ISAPI:
        _url_st = f"http://{ip_t}:{porta_http}/ISAPI/ContentMgmt/Storage"
        _auth_t, _ = _autenticar_url(ip_t, porta_http,
                         f"http://{ip_t}:{porta_http}/ISAPI/System/deviceInfo",
                         dvr["usuario"], senhas_t, verbose=False)
        if _auth_t:
            try:
                _r = _http.get(_url_st, auth=_auth_t, timeout=REQ_TIMEOUT)
                if _r.status_code == 200:
                    _root = ET.fromstring(_r.text)
                    for _hd in _xml_iter(_root, "hdd"):
                        _st = (_xml_val(_hd, "status") or "").lower()
                        _cap = int(_xml_val(_hd, "capacity") or 0)
                        if _st not in ("ok", "normal", "") or _cap == 0:
                            _erro_hd_testar = True; break
            except Exception:
                pass
    else:
        _sid_t = None
        for _s in senhas_t:
            _sid_t, _ = _rpc2_login(ip_t, porta_http, dvr["usuario"], _s)
            if _sid_t: break
        if _sid_t:
            _r_hd = _rpc2_call(ip_t, porta_http, _sid_t,
                                "StorageDeviceManager.getDeviceInfos",
                                {"volume": "InvidualPhysicalVolume"})
            for _dev in (_r_hd.get("params",{}).get("device",[]) or
                         _r_hd.get("params",{}).get("infos",[])):
                _st  = (_dev.get("State","") or _dev.get("Status","")).lower()
                _cap = int(_dev.get("Capacity",0) or 0)
                if _st not in ("running","lvavailable","ok","normal","") or _cap==0:
                    _erro_hd_testar = True; break
    verificar_hd(codigo, porta_http, senha_forcada)

    # ── Teste 3: Câmeras inoperantes ──────────────────────────────────────────
    verificar_cameras_inoperantes(codigo, porta_http, senha_forcada)

    # ── Teste 4: Gravação últimos 3 dias ─────────────────────────────────────
    # Pula se ERRO DE HD — HD com problema pode causar ausência de gravações
    if _erro_hd_testar:
        print(f"\n  [TESTE PULADO] Gravacao 3 dias — HD com erro detectado")
    else:
        gravacao_ultimos_3dias(codigo, porta_http, senha_forcada)

    # ── Teste 5: Data/hora ────────────────────────────────────────────────────
    verificar_datetime(codigo, porta_http, senha_forcada)

    # ── Teste 6: Gravação hoje ────────────────────────────────────────────────
    verificar_gravacao_hoje(codigo, porta_http, senha_forcada)

    print(f"{SEP62}")
    print(f"  Diagnostico concluido.")
    print(f"{SEP62}\n")
