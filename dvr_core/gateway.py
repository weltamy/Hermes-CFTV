# -*- coding: utf-8 -*-
"""Gateway IPv4 (ISAPI interfaces / RPC2 Network / ONVIF) e o lote em CSV.
(Fase 3e: recorte mecanico do dvr_tools.)"""
import os
from datetime import datetime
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
from .serial import _parse_kv_cgi


# =============================================================================
# GATEWAY IPv4 — verificar_gateway / gateway_lote
# =============================================================================
# Rotas confirmadas nos HAR de campo (21/10/2026):
#   Hikvision/JFL : GET /ISAPI/System/Network/interfaces
#                   <NetworkInterface><IPAddress><DefaultGateway><ipAddress>
#                   Equipamento com Wi-Fi traz 2 interfaces (a 2a com gateway
#                   0.0.0.0) -> vale a de <defaultConnection>true</>, senao a 1a
#                   com gateway preenchido.
#   Intelbras     : a web le a rede via system.multiSec (criptografado); o
#                   configManager.getConfig {"name":"Network"} em claro tambem
#                   responde (ja usado no MAC do verificar_serial). Fallback:
#                   CGI configManager.cgi?action=getConfig&name=Network (Digest).
#   INPEX (ONVIF) : GetNetworkDefaultGateway.

def _gw_vazio() -> dict:
    return {"interface": "", "ip": "", "mascara": "", "gateway": "",
            "dns1": "", "dns2": "", "modo": "", "mac": "", "fonte": ""}


def _gw_alerta(info: dict) -> str:
    """Sinaliza gateway ausente ou fora da sub-rede do proprio IP."""
    import ipaddress
    gw = (info.get("gateway") or "").strip()
    if not gw or gw == "0.0.0.0":
        return "SEM GATEWAY"
    try:
        gw_ip = ipaddress.IPv4Address(gw)
        if info.get("ip") and info.get("mascara"):
            rede = ipaddress.IPv4Network(f"{info['ip']}/{info['mascara']}", strict=False)
            if gw_ip not in rede:
                return f"FORA DA SUB-REDE ({rede})"
    except ValueError:
        return "GATEWAY INVALIDO"
    return ""


def _gateway_isapi(ip, porta, auth_obj) -> dict:
    info = _gw_vazio()
    try:
        resp = _http.get(f"http://{ip}:{porta}/ISAPI/System/Network/interfaces",
                         auth=auth_obj, timeout=REQ_TIMEOUT)
        if resp.status_code != 200:
            return info
        root = ET.fromstring(resp.text)
    except Exception:
        return info

    def _sub_ip(elem, tag):
        for e in _xml_iter(elem, tag):
            return _xml_val(e, "ipAddress")
        return ""

    candidatos = []
    for nic in _xml_iter(root, "NetworkInterface"):
        ipel = next(_xml_iter(nic, "IPAddress"), None)
        if ipel is None:
            continue
        mac = ""
        for lk in _xml_iter(nic, "Link"):
            mac = _xml_val(lk, "MACAddress"); break
        candidatos.append({
            "interface": _xml_val(nic, "id"),
            "ip":        _xml_val(ipel, "ipAddress"),
            "mascara":   _xml_val(ipel, "subnetMask"),
            "gateway":   _sub_ip(ipel, "DefaultGateway"),
            "dns1":      _sub_ip(ipel, "PrimaryDNS"),
            "dns2":      _sub_ip(ipel, "SecondaryDNS"),
            "modo":      _xml_val(ipel, "addressingType"),   # static | dynamic
            "mac":       mac or _xml_val(ipel, "MACAddress"),
            "padrao":    _xml_val(nic, "defaultConnection").lower() == "true",
        })
    if not candidatos:
        return info

    escolhido = (next((c for c in candidatos if c["padrao"]), None) or
                 next((c for c in candidatos
                       if c["gateway"] and c["gateway"] != "0.0.0.0"), None) or
                 candidatos[0])
    escolhido.pop("padrao", None)
    info.update(escolhido)
    info["fonte"] = "ISAPI"
    return info


def _gateway_intelbras(ip, porta, session_id=None, usuario=None, senhas=None) -> dict:
    info = _gw_vazio()

    # Passo 1 — RPC2 em claro
    if session_id:
        r = _rpc2_call(ip, porta, session_id, "configManager.getConfig", {"name": "Network"})
        tb = r.get("params", {}).get("table", {}) if r.get("result") is True else {}
        if isinstance(tb, dict) and tb:
            iface = tb.get("DefaultInterface") or "eth0"
            eth = tb.get(iface) if isinstance(tb.get(iface), dict) else {}
            if not eth:
                for k in ("eth0", "eth1", "eth2"):
                    if isinstance(tb.get(k), dict):
                        iface, eth = k, tb[k]; break
            dns = eth.get("DnsServers") or []
            info.update({
                "interface": iface,
                "ip":        eth.get("IPAddress", ""),
                "mascara":   eth.get("SubnetMask", ""),
                "gateway":   eth.get("DefaultGateway", ""),
                "dns1":      dns[0] if len(dns) > 0 else "",
                "dns2":      dns[1] if len(dns) > 1 else "",
                "modo":      "dynamic" if eth.get("DhcpEnable") else "static",
                "mac":       eth.get("PhysicalAddress", ""),
                "fonte":     "RPC2",
            })
            if info["gateway"]:
                return info

    # Passo 2 — CGI (Digest; Basic de fallback)
    if usuario and senhas:
        url = f"http://{ip}:{porta}/cgi-bin/configManager.cgi?action=getConfig&name=Network"
        for senha in senhas:
            for auth_cls in (HTTPDigestAuth, HTTPBasicAuth):
                try:
                    resp = _http.get(url, auth=auth_cls(usuario, senha), timeout=REQ_TIMEOUT)
                except Exception:
                    continue
                if resp.status_code == 404:
                    return info
                if resp.status_code != 200:
                    continue
                kv = _parse_kv_cgi(resp.text)
                iface = kv.get("table.Network.DefaultInterface", "eth0")
                p = f"table.Network.{iface}."
                info.update({
                    "interface": iface,
                    "ip":        kv.get(p + "IPAddress", ""),
                    "mascara":   kv.get(p + "SubnetMask", ""),
                    "gateway":   kv.get(p + "DefaultGateway", ""),
                    "dns1":      kv.get(p + "DnsServers[0]", ""),
                    "dns2":      kv.get(p + "DnsServers[1]", ""),
                    "modo":      "dynamic" if kv.get(p + "DhcpEnable", "").lower() == "true" else "static",
                    "mac":       kv.get(p + "PhysicalAddress", ""),
                    "fonte":     "CGI",
                })
                return info
    return info


def _gateway_onvif(ip, porta, usuario, senha) -> dict:
    info = _gw_vazio()
    try:
        st, txt, _ = ONVIF._soap(ip, porta, ONVIF.PATHS_DEVICE,
                                 '<GetNetworkDefaultGateway xmlns="%s"/>' % ONVIF.NS_DEVICE,
                                 usuario, senha)
    except Exception:
        return info
    if st == 200:
        info["gateway"] = ONVIF._tag1(txt, "IPv4Address")
        info["fonte"]   = "ONVIF"
    return info


def _gateway_dados(dvr, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None) -> dict:
    """
    Nucleo sem print: devolve o dict de rede + 'status' (OK|FALHA) e 'erro'.
    Usado por verificar_gateway e gateway_lote.
    """
    porta = porta_http_dvr(dvr, porta_http)
    if dvr["tipo"] in SERIE_ONVIF:
        porta = porta_http_de(dvr["tipo"], porta)
    out = _gw_vazio()
    out.update({"codigo": dvr["codigo"], "ip_cadastro": dvr["ip"],
                "tipo": dvr["tipo"], "porta": porta, "status": "FALHA",
                "erro": "", "alerta": ""})

    ip, tipo, user = dvr["ip"], dvr["tipo"], dvr["usuario"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]

    ok, motivo = _ping(ip, porta)
    if not ok:
        out["erro"] = f"porta {porta} inacessivel: {motivo}"
        return out

    if tipo in SERIE_ISAPI:
        url = f"http://{ip}:{porta}/ISAPI/System/Network/interfaces"
        auth_obj, senha_ok = _autenticar_url(ip, porta, url, user, senhas, verbose=False)
        if not auth_obj:
            out["erro"] = "autenticacao falhou"; return out
        out.update(_gateway_isapi(ip, porta, auth_obj))
    elif tipo in SERIE_RPC2:
        sid = senha_ok = None
        for s in senhas:
            sid, _ = _rpc2_login(ip, porta, user, s, verbose=False)
            if sid:
                senha_ok = s; break
        fila = ([senha_ok] if senha_ok else []) + [s for s in senhas if s != senha_ok]
        out.update(_gateway_intelbras(ip, porta, sid, usuario=user, senhas=fila))
        if not out["fonte"]:
            out["erro"] = "autenticacao falhou (RPC2 e CGI)" if not sid else "Network nao retornou"
            return out
    elif tipo in SERIE_ONVIF:
        if ONVIF is None:
            out["erro"] = "onvif_tools indisponivel"; return out
        senha_ok, dados = ONVIF.autenticar(ip, porta, user, senhas)
        if not senha_ok:
            out["erro"] = f"autenticacao falhou ({dados.get('erro', '')})"; return out
        out.update(_gateway_onvif(ip, porta, user, senha_ok))
        out["ip"] = out["ip"] or ip
    else:
        out["erro"] = f"tipo '{tipo}' sem suporte"; return out

    if not out["fonte"]:
        out["erro"] = "rede nao retornou"; return out
    out["status"] = "OK"
    out["alerta"] = _gw_alerta(out)
    return out


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def verificar_gateway(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Busca o gateway IPv4 (e IP, mascara, DNS, modo, MAC) do DVR.

    Hikvision/JFL → GET /ISAPI/System/Network/interfaces
    Intelbras     → RPC2 configManager.getConfig Network  (fallback CGI)
    INPEX/Uniview → ONVIF GetNetworkDefaultGateway

    codigo aceita: "482" · "482,409,546" (varios) · "todos" (frota inteira,
    gera CSV — ver gateway_lote).

    Exemplos:
      verificar_gateway("482")
      verificar_gateway("todos")
    """
    cod = str(codigo).strip()
    if cod.lower() in ("todos", "all", "*") or "," in cod:
        lista = None if "," not in cod else [c.strip() for c in cod.split(",") if c.strip()]
        return gateway_lote(lista, porta_http=porta_http, senha_forcada=senha_forcada)

    dvr = carregar_dvr(codigo)
    if not dvr: return
    _titulo(f"GATEWAY IPv4  |  {dvr['codigo']}  |  {dvr['ip']}")
    r = _gateway_dados(dvr, porta_http, senha_forcada)
    print(f"  Tipo       : {r['tipo']}")
    print(f"  Porta HTTP : {r['porta']}")
    if r["status"] != "OK":
        print(f"  FALHA  {r['erro']}"); print(); return r
    print()
    def _nd(v):
        return v if v and v != "0.0.0.0" else "N/D"
    campos = [
        ("Gateway",   _nd(r["gateway"])),
        ("IP",        _nd(r["ip"])),
        ("Mascara",   _nd(r["mascara"])),
        ("DNS 1",     _nd(r["dns1"])),
        ("DNS 2",     _nd(r["dns2"])),
        ("Modo",      r["modo"]      or "N/D"),
        ("MAC",       r["mac"]       or "N/D"),
        ("Interface", r["interface"] or "N/D"),
        ("Fonte",     r["fonte"]),
    ]
    larg = max(len(k) for k, _ in campos)
    for k, v in campos:
        print(f"  {k:<{larg}} : {v}")
    if r["alerta"]:
        print(f"\n  ALERTA  {r['alerta']}")
    print()
    return r


def gateway_lote(codigos=None, workers=16, csv_path=None, porta_http=PORTA_HTTP_PADRAO,
                 senha_forcada=None):
    """
    Coleta o gateway de varios DVRs em paralelo e grava CSV (';', utf-8-sig,
    abre direto no Excel). codigos=None -> todos do saida_bot.json.
    Retorna a lista de dicts.
    """
    import csv, io
    from concurrent.futures import ThreadPoolExecutor, as_completed

    if codigos is None:
        cfg = _carregar_config() or {}
        codigos = [(d.get("codigo_original") or k) for k, d in cfg.get("dvrs", {}).items()]
    codigos = [str(c) for c in codigos]
    total = len(codigos)
    print(f"  Gateway em lote: {total} equipamento(s), {workers} threads...")

    def _um(cod):
        _set_thread_stdout(io.StringIO())      # silencia prints internos
        try:
            dvr = carregar_dvr(cod)
            if not dvr:
                r = _gw_vazio(); r.update({"codigo": cod, "status": "FALHA",
                                           "erro": "codigo nao encontrado"})
                return r
            with ocupar_dvr(dvr["codigo"]):
                return _gateway_dados(dvr, porta_http, senha_forcada)
        except Exception as e:
            r = _gw_vazio(); r.update({"codigo": cod, "status": "FALHA",
                                       "erro": f"{type(e).__name__}: {e}"})
            return r
        finally:
            _encerrar_sessoes_thread()
            _set_thread_stdout(None)

    resultados, feitos = [], 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(_um, c) for c in codigos]):
            resultados.append(fut.result())
            feitos += 1
            if feitos % 50 == 0 or feitos == total:
                print(f"  ... {feitos}/{total}")

    resultados.sort(key=lambda r: str(r.get("codigo", "")))
    if csv_path is None:
        csv_path = os.path.join(_base, f"gateway_dvrs_{datetime.now():%Y%m%d_%H%M}.csv")
    colunas = ["codigo", "ip_cadastro", "tipo", "status", "gateway", "ip", "mascara",
               "dns1", "dns2", "modo", "mac", "interface", "fonte", "alerta", "erro"]
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=colunas, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(resultados)

    ok  = sum(1 for r in resultados if r.get("status") == "OK")
    alr = sum(1 for r in resultados if r.get("alerta"))
    print(f"\n  OK: {ok}   FALHA: {total - ok}   Com alerta: {alr}")
    print(f"  CSV: {csv_path}\n")
    return resultados
