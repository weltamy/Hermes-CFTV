# -*- coding: utf-8 -*-
"""Serial, modelo e firmware (ISAPI deviceInfo / RPC2 / ONVIF).
(Fase 3e: recorte mecanico do dvr_tools.)"""
import re
import xml.etree.ElementTree as ET

from .config import REQ_TIMEOUT, SERIE_ISAPI, SERIE_RPC2, SERIE_ONVIF, porta_http_de, porta_http_dvr
from .config import PORTA_HTTP_PADRAO, PORTA_FABRICA  # noqa: F401
from .http import _http, HTTPBasicAuth, HTTPDigestAuth
from .saida import _set_thread_stdout
from .util import _mascara, _ping, _titulo, _xml_val, _xml_iter
from .isapi import _autenticar_url
from .sessao import ocupar_dvr, _encerrar_sessoes_thread, _com_logout
from .rpc2 import _rpc2_login, _rpc2_call
from .repo import carregar_dvr, _carregar_config, _base
try:
    from . import onvif as ONVIF
except Exception:            # pragma: no cover
    ONVIF = None


# =============================================================================
# QUANTIDADE DE CANAIS -- aprendida pela serial_auto (18/12/2026; antes o bot so
# devolvia o proprio cadastro). Conta os canais FISICOS: analogicos no DVR, as
# entradas IP so quando nao ha analogico (NVR).
# =============================================================================

def canais_do_xml_isapi(texto: str) -> int:
    """Itens de /ISAPI/System/Video/inputs/channels ou de InputProxy/channels."""
    return len(re.findall(r"<(?:VideoInputChannel|InputProxyChannel)[ >]", texto or ""))


def canais_do_count_info(info) -> int:
    """RPC2 LogicDeviceManager.getVideoInputChannels -> channelCountInfo.
    CurLocal = analogicos; zero = NVR, vale CurRemote (1025 - LPR: 0 + 8)."""
    if not isinstance(info, dict):
        return 0
    try:
        return int(info.get("CurLocal") or 0) or int(info.get("CurRemote") or 0)
    except (TypeError, ValueError):
        return 0


def _canais_isapi(ip, porta, auth_obj) -> int:
    base = f"http://{ip}:{porta}/ISAPI"
    try:
        r = _http.get(f"{base}/System/Video/inputs/channels", auth=auth_obj, timeout=REQ_TIMEOUT)
        if r.status_code == 200:
            return canais_do_xml_isapi(r.text)
        if r.status_code == 403:      # NVR: sem entrada analogica
            r = _http.get(f"{base}/ContentMgmt/InputProxy/channels", auth=auth_obj, timeout=REQ_TIMEOUT)
            if r.status_code == 200:
                return canais_do_xml_isapi(r.text)
    except Exception:
        pass
    return 0


def canais_ao_vivo(tipo, ip, porta, auth_obj=None, session_id=None, usuario=None, senha=None) -> int:
    """Quantidade de canais lida do equipamento; 0 = nao deu para ler (nunca gravar 0)."""
    try:
        if tipo in SERIE_ONVIF:
            return int(ONVIF.contar_canais(ip, porta, usuario, senha)) if ONVIF else 0
        if tipo in SERIE_RPC2:
            if not session_id:
                return 0
            r = _rpc2_call(ip, porta, session_id, "LogicDeviceManager.getVideoInputChannels")
            if r.get("result") is not True:
                return 0
            return canais_do_count_info((r.get("params") or {}).get("channelCountInfo"))
        return _canais_isapi(ip, porta, auth_obj) if auth_obj is not None else 0
    except Exception:
        return 0


# =============================================================================
# SERIAL / INFO — verificar_serial
# =============================================================================

def _serial_isapi(ip, porta, auth_obj) -> dict:
    try:
        resp = _http.get(f"http://{ip}:{porta}/ISAPI/System/deviceInfo",
                            auth=auth_obj, timeout=REQ_TIMEOUT)
        if resp.status_code != 200:
            return {}
        root = ET.fromstring(resp.text)
        return {
            "serial":   _xml_val(root, "serialNumber"),
            "modelo":   _xml_val(root, "model"),
            "nome":     _xml_val(root, "deviceName"),
            "mac":      _xml_val(root, "macAddress"),
            "firmware": _xml_val(root, "firmwareVersion"),
            "fw_data":  _xml_val(root, "firmwareReleasedDate"),
        }
    except Exception:
        return {}


def _parse_kv_cgi(texto: str) -> dict:
    """
    Converte a resposta 'chave=valor' por linha dos CGIs Dahua/Intelbras em dict.
    Linhas sem '=' sao ignoradas. Nomes e valores vem com strip().
    """
    saida = {}
    for linha in (texto or "").splitlines():
        k, sep, v = linha.partition("=")
        if sep:
            saida[k.strip()] = v.strip()
    return saida


MODELO_MIN_CHARS = 4   # "NVR"/"31" sao classe ou codigo, nao modelo


def modelo_valido(valor) -> bool:
    """Nome de modelo de verdade: tem letra e ao menos MODELO_MIN_CHARS caracteres.
    O NVR iNVD 3008-P (fw 4.001.00IB000.1.R) devolve deviceType=31 no
    getSystemInfo; aceitar isso gravou "31" no cadastro."""
    v = str(valor or "").strip()
    return len(v) >= MODELO_MIN_CHARS and any(c.isalpha() for c in v)


def _serial_intelbras(ip, porta, session_id=None, usuario=None, senha_ok=None,
                      senhas=None) -> dict:
    """
    Coleta info do DVR Intelbras. Os dois passos sao INDEPENDENTES: o serial sai
    do CGI mesmo que o RPC2 esteja indisponivel ou o login RPC2 falhe.

    Passo 1 — HTTP CGI, unico jeito de obter serialNumber:
      GET /cgi-bin/magicBox.cgi?action=getSystemInfo   (Digest; Basic como fallback)

      Resposta real de campo (iMHDX 3108, confirmada ao vivo em 02/09/2026) tem
      APENAS tres campos:
        processor=ST7108
        serialNumber=DII0005450301
        updateSerial=iMHDX3108      <- este e o MODELO

      NAO vem deviceType, nem hardwareVersion, nem MAC. Por isso o modelo sai de
      updateSerial; deviceType fica como preferencia caso o firmware o exponha.

    Passo 2 — RPC2 (opcional, exige session_id): firmware, build, nome e MAC.
      Nada aqui bloqueia o passo 1.

    Credenciais: passe 'senhas' (a fila do saida_bot.json) e/ou 'senha_ok' (a
    senha que ja autenticou, tentada primeiro). Sem usuario+senha nenhuma, o
    passo 1 e pulado e o serial volta vazio.
    """
    info = {}

    # ------------------------------------------------------------------
    # Passo 1 — HTTP CGI magicBox (serial + modelo)
    # ------------------------------------------------------------------
    fila = []
    for s in ([senha_ok] if senha_ok else []) + list(senhas or []):
        if s is not None and s not in fila:
            fila.append(s)

    if usuario and fila:
        url = f"http://{ip}:{porta}/cgi-bin/magicBox.cgi?action=getSystemInfo"
        parar = False
        for senha in fila:
            if parar:
                break
            for auth_cls in (HTTPDigestAuth, HTTPBasicAuth):
                try:
                    resp = _http.get(url, auth=auth_cls(usuario, senha),
                                        timeout=REQ_TIMEOUT)
                except Exception:
                    continue
                if resp.status_code == 404:
                    parar = True          # firmware sem magicBox — nao insistir
                    break
                if resp.status_code != 200:
                    continue              # 401 -> proximo metodo / proxima senha
                dados = _parse_kv_cgi(resp.text)
                if dados.get("serialNumber"):
                    info["serial"] = dados["serialNumber"]
                # Modelo: deviceType (raro) tem preferencia; updateSerial e o
                # que os firmwares de campo realmente devolvem (ex.: iMHDX3108).
                # NVR iNVD 3008-P: deviceType=31 (codigo) -> descartado.
                modelo_cgi = next((v for v in (dados.get("deviceType"),
                                               dados.get("updateSerial"))
                                   if modelo_valido(v)), "")
                if modelo_cgi and not info.get("modelo"):
                    info["modelo"] = modelo_cgi.strip()
                if dados.get("processor"):
                    info["processador"] = dados["processor"]
                if info.get("serial"):
                    parar = True          # objetivo cumprido
                    break

    # ------------------------------------------------------------------
    # Passo 2 — RPC2 (complementa modelo/firmware/nome/MAC)
    # ------------------------------------------------------------------
    if session_id:
        if not info.get("modelo"):
            r = _rpc2_call(ip, porta, session_id, "magicBox.getDeviceType")
            tipo_rpc = (r.get("params") or {}).get("type", "") if r.get("result") else ""
            if modelo_valido(tipo_rpc):
                info["modelo"] = tipo_rpc.strip()
        r = _rpc2_call(ip, porta, session_id, "magicBox.getSoftwareVersion")
        if r.get("result"):
            ver = r.get("params", {}).get("version", {})
            if isinstance(ver, dict):
                info["firmware"] = ver.get("Version", "")
                info["fw_data"]  = ver.get("BuildDate", "")[:10]
        r = _rpc2_call(ip, porta, session_id, "configManager.getConfig", {"name": "General"})
        if r.get("result") is True:
            table = r.get("params", {}).get("table", {})
            if isinstance(table, dict):
                info["nome"] = (table.get("MachineName", "") or
                                table.get("HostName", "") or
                                table.get("DeviceName", ""))
        # MAC — o getSystemInfo do magicBox nao devolve MAC em nenhum firmware
        # visto; unica fonte e a config de rede.
        if not info.get("mac"):
            r = _rpc2_call(ip, porta, session_id, "configManager.getConfig", {"name": "Network"})
            if r.get("result") is True:
                tb = r.get("params", {}).get("table", {})
                if isinstance(tb, dict):
                    for chave in ("eth0", "eth1", "eth2"):
                        eth = tb.get(chave)
                        if isinstance(eth, dict) and eth.get("PhysicalAddress"):
                            info["mac"] = eth["PhysicalAddress"]
                            break

    for campo in ("serial", "modelo", "mac", "firmware", "fw_data", "nome"):
        info.setdefault(campo, "")
    return info


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def verificar_serial(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Busca informações do equipamento: serial, modelo, firmware, MAC, nome.

    Hikvision/JFL → GET /ISAPI/System/deviceInfo
    Intelbras     → GET /cgi-bin/magicBox.cgi?action=getSystemInfo  (serial +
                    modelo, via Digest) e, se o RPC2 logar, magicBox
                    .getSoftwareVersion + configManager (firmware/nome/MAC)
    INPEX/Uniview → ONVIF GetDeviceInformation

    O MAC nao existe no caminho CGI: em Intelbras sem RPC2 ele fica N/D.

    Exemplos:
      verificar_serial("482")
      verificar_serial("409")
      verificar_serial("546")
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    # Familias ONVIF so atendem na 80 (ver PORTA_HTTP_POR_TIPO)
    if dvr["tipo"] in SERIE_ONVIF:
        porta_http = porta_http_de(dvr["tipo"], porta_http)

    _titulo(f"INFORMACOES DO EQUIPAMENTO  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo JSON: {dvr['modelo']}")
    print(f"  Tipo       : {dvr['tipo']}")
    print(f"  Porta HTTP : {porta_http}")

    ok_http, motivo = _ping(dvr["ip"], porta_http)
    if not ok_http:
        print(f"  FALHA  Porta {porta_http} inacessivel: {motivo}"); return

    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]
    info   = {}

    if tipo in SERIE_ONVIF:
        if ONVIF is None:
            print("  FALHA  onvif_tools indisponivel"); return
        senha_ok, dados = ONVIF.autenticar(ip, porta_http, user, senhas)
        if not senha_ok:
            print(f"  FALHA  Autenticacao falhou ({dados.get('erro','')})"); return
        print(f"  Auth OK ('{_mascara(senha_ok)}')")
        canais = ONVIF.contar_canais(ip, porta_http, user, senha_ok)
        info = {
            "nome":     dados.get("fabricante", ""),
            "modelo":   dados.get("modelo", ""),
            "serial":   dados.get("serial", ""),
            "mac":      "",   # ONVIF GetDeviceInformation nao expoe MAC
            "firmware": dados.get("firmware", ""),
            "fw_data":  f"{canais} canais" if canais else "",
        }
    elif tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas, verbose=False)
        if not auth_obj:
            print(f"  FALHA  Autenticacao falhou"); return
        print(f"  Auth OK ('{_mascara(senha_ok)}')")
        info = _serial_isapi(ip, porta_http, auth_obj)
    elif tipo in SERIE_RPC2:
        # Intelbras: o serial vem do CGI magicBox (Digest), que NAO depende do
        # RPC2. O login RPC2 e tentado apenas para complementar firmware, nome
        # e MAC — se ele falhar, o serial e o modelo ainda saem.
        sid      = None
        senha_ok = None
        for senha in senhas:
            sid, _ = _rpc2_login(ip, porta_http, user, senha, verbose=False)
            if sid:
                senha_ok = senha
                print(f"  Auth OK RPC2 ('{_mascara(senha)}')")
                break

        info = _serial_intelbras(ip, porta_http, sid, usuario=user,
                                 senha_ok=senha_ok, senhas=senhas)

        if not sid:
            if info.get("serial") or info.get("modelo"):
                print(f"  Auth OK CGI magicBox  (RPC2 indisponivel — "
                      f"firmware/nome/MAC ficam N/D)")
            else:
                print(f"  FALHA  Autenticacao falhou (RPC2 e CGI magicBox)")
                return
    else:
        print(f"  FALHA  tipo '{tipo}' sem coleta de serial implementada")
        print(f"         suportados: {SERIE_ISAPI + SERIE_RPC2 + SERIE_ONVIF}")
        return

    print()
    serial_val = info.get("serial", "")

    campos = [
        ("Nome",     info.get("nome", "")     or "N/D"),
        ("Modelo",   info.get("modelo", "")   or dvr["modelo"]),
        ("Serial",   serial_val               or "N/D"),
        ("MAC",      info.get("mac", "")      or "N/D"),
        ("Firmware", info.get("firmware", "") or "N/D"),
        ("Build",    info.get("fw_data", "")  or "N/D"),
    ]
    largura = max(len(k) for k, _ in campos)
    for chave, valor in campos:
        print(f"  {chave:<{largura}} : {valor}")
    print()
