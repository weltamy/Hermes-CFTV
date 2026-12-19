# -*- coding: utf-8 -*-
"""Acoes que ALTERAM o DVR: reiniciar() e ajustar_datahora() (hora + NTP),
por familia (ISAPI / RPC2). (Fase 3h: recorte mecanico do dvr_tools.)"""
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from .sessao import _com_logout
from .config import (REQ_TIMEOUT, SERIE_ISAPI, NTP_SERVIDOR, NTP_INTERVALO, TZ_ISAPI, porta_http_dvr,
                     TZ_RPC2, TZ_RPC2_DESC, TZ_RPC2_DESCS_ACEITAS)
from .config import PORTA_HTTP_PADRAO, PORTA_FABRICA  # noqa: F401
from .http import _http
from .util import _mascara, _ping, _titulo, _xml_val
from .isapi import _autenticar_url
from .rpc2 import _rpc2_login, _rpc2_call
from .repo import carregar_dvr


# =============================================================================
# REINICIAR — reiniciar
# =============================================================================

def _reboot_isapi(ip, porta, auth_obj) -> dict:
    url = f"http://{ip}:{porta}/ISAPI/System/reboot"
    try:
        resp = _http.put(url, auth=auth_obj, timeout=REQ_TIMEOUT)
        if resp.status_code == 200:
            root = ET.fromstring(resp.text)
            code = _xml_val(root, "statusCode") or _xml_val(root, "StatusCode")
            return {"ok": code == "1", "status_code": code, "raw": resp.text[:200]}
        return {"ok": False, "status_code": str(resp.status_code), "raw": resp.text[:100]}
    except Exception as e:
        return {"ok": False, "status_code": "erro", "raw": str(e)}


def _reboot_intelbras(ip, porta, session_id) -> dict:
    resp = _rpc2_call(ip, porta, session_id, "magicBox.reboot")
    return {"ok": resp.get("result") is True,
            "status_code": "ok" if resp.get("result") else "erro",
            "raw": str(resp)}


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def reiniciar(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Reinicia o DVR remotamente sem pedir confirmação.
    ATENÇÃO: DVR ficará offline por ~60s.

    Exemplos:
      reiniciar("482")
      reiniciar("546")
      reiniciar("809", porta_http=80)
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    _titulo(f"REINICIALIZACAO  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo  : {dvr['modelo']}")
    print(f"  Tipo    : {dvr['tipo']}")
    print(f"  Porta   : {porta_http}")
    print()
    print(f"  ATENCAO: O DVR ficara offline por ~60s.")
    print(f"           Acesso as cameras sera interrompido.")

    ok_http, motivo = _ping(dvr["ip"], porta_http)
    if not ok_http:
        print(f"  FALHA  Porta {porta_http} inacessivel: {motivo}"); return

    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]

    print(f"\n  Enviando comando de reinicializacao...")
    resultado = None

    if tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas, verbose=False)
        if not auth_obj:
            print(f"  FALHA  Autenticacao falhou"); return
        print(f"  Auth OK ('{_mascara(senha_ok)}')")
        resultado = _reboot_isapi(ip, porta_http, auth_obj)
    else:
        for senha in senhas:
            sid, _ = _rpc2_login(ip, porta_http, user, senha)
            if sid:
                print(f"  Auth OK ('{_mascara(senha)}')")
                resultado = _reboot_intelbras(ip, porta_http, sid)
                break

    if not resultado:
        print(f"  FALHA  Autenticacao falhou em todas as senhas"); return

    if resultado["ok"]:
        print(f"\n  OK  Comando enviado com sucesso!")
        print(f"  DVR reiniciando — aguarde ~60s para reconectar")
        print(f"  Hora do comando: {datetime.now().strftime('%H:%M:%S')}")
    else:
        print(f"  FALHA  Comando rejeitado: {resultado['raw']}")
    print()


# =============================================================================
# AJUSTE DE DATA/HORA + NTP — ajustar_datahora
# =============================================================================

def _ajustar_datetime_isapi(ip, porta, auth_obj) -> dict:
    NS      = 'xmlns="http://www.hikvision.com/ver20/XMLSchema"'
    url_time = f"http://{ip}:{porta}/ISAPI/System/time"
    url_ntp  = f"http://{ip}:{porta}/ISAPI/System/time/ntpServers"
    resultados = {}

    def put_xml(url, xml):
        try:
            r = _http.put(url, data=xml.encode("utf-8"), auth=auth_obj,
                             headers={"Content-Type": "application/xml"},
                             timeout=REQ_TIMEOUT)
            try:
                root = ET.fromstring(r.text)
                code = _xml_val(root, "statusCode")
            except Exception:
                code = str(r.status_code)
            return {"ok": code == "1", "http": r.status_code, "code": code}
        except Exception as e:
            return {"ok": False, "erro": str(e)}

    r1 = put_xml(url_time,
                 f'<?xml version="1.0" encoding="UTF-8"?>'
                 f'<Time {NS} version="2.0">'
                 f'<timeMode>manual</timeMode>'
                 f'<timeZone>{TZ_ISAPI}</timeZone>'
                 f'</Time>')
    resultados["set_manual"] = r1
    if r1["ok"]: time.sleep(1)

    ts = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    r2 = put_xml(url_time,
                 f'<?xml version="1.0" encoding="UTF-8"?>'
                 f'<Time {NS} version="2.0">'
                 f'<timeMode>manual</timeMode>'
                 f'<localTime>{ts}</localTime>'
                 f'<timeZone>{TZ_ISAPI}</timeZone>'
                 f'</Time>')
    resultados["set_hora"] = {**r2, "hora": ts}
    if r2["ok"]: time.sleep(1)

    r3 = put_xml(url_ntp,
                 f'<?xml version="1.0" encoding="UTF-8"?>'
                 f'<NTPServerList {NS}>'
                 f'<NTPServer>'
                 f'<id>1</id>'
                 f'<addressingFormatType>ipaddress</addressingFormatType>'
                 f'<ipAddress>{NTP_SERVIDOR}</ipAddress>'
                 f'<portNo>123</portNo>'
                 f'<synchronizeInterval>{NTP_INTERVALO}</synchronizeInterval>'
                 f'</NTPServer>'
                 f'</NTPServerList>')
    resultados["set_ntp"] = r3

    r4 = put_xml(url_time,
                 f'<?xml version="1.0" encoding="UTF-8"?>'
                 f'<Time {NS} version="2.0">'
                 f'<timeMode>NTP</timeMode>'
                 f'<timeZone>{TZ_ISAPI}</timeZone>'
                 f'</Time>')
    resultados["ativar_ntp"] = r4
    return resultados


ESPERA_FUSO_S = 8   # alguns firmwares levam segundos para aplicar o fuso novo


def _tabela_ntp_rpc2(atual: dict | None) -> dict:
    """Tabela NTP para o setConfig: parte da atual e troca servidor/periodo/fuso.
    Mandar so Enable/Address/Port/UpdatePeriod fazia o firmware zerar o TimeZone
    (0 = UTC+00:00). Mantem o TimeZoneDesc se ja for um nome aceito do mesmo fuso;
    sem nome conhecido para o fuso, nao mexe no TimeZoneDesc."""
    tabela = dict(atual) if isinstance(atual, dict) else {}
    tabela.update({"Enable": True, "Address": NTP_SERVIDOR, "Port": 123,
                   "UpdatePeriod": NTP_INTERVALO, "TimeZone": TZ_RPC2})
    if TZ_RPC2_DESC and tabela.get("TimeZoneDesc") not in TZ_RPC2_DESCS_ACEITAS:
        tabela["TimeZoneDesc"] = TZ_RPC2_DESC
    return tabela


def _ler_tabela_rpc2(ip, porta, session_id, nome) -> dict | None:
    r = _rpc2_call(ip, porta, session_id, "configManager.getConfig", {"name": nome})
    tabela = r.get("params", {}).get("table") if r.get("result") is True else None
    return tabela if isinstance(tabela, dict) else None


def _ajustar_datetime_intelbras(ip, porta, session_id) -> dict:
    resultados = {}

    r_hora = _rpc2_call(ip, porta, session_id, "global.getCurrentTime")
    offset_segundos = 0
    if r_hora.get("result") is True:
        hora_dvr_str = r_hora.get("params", {}).get("time", "")
        if hora_dvr_str:
            try:
                dvr_dt = datetime.strptime(hora_dvr_str[:19], "%Y-%m-%d %H:%M:%S")
                agora  = datetime.now()
                offset_segundos = int((dvr_dt - agora).total_seconds())
                print(f"  Hora DVR    : {hora_dvr_str}")
                print(f"  Hora local  : {agora.strftime('%Y-%m-%d %H:%M:%S')}")
                print(f"  Offset DVR  : {offset_segundos:+d}s ({offset_segundos // 3600:+d}h)")
            except Exception:
                pass

    resultados["offset_dvr"] = {"segundos": offset_segundos}

    # 0) Fuso + NTP ANTES da hora: com o DVR em UTC+00:00 a troca de fuso
    #    move o relogio algumas horas depois de gravado e a verificacao /
    #    compensacao abaixo mediam a hora errada.
    ntp_lido = _ler_tabela_rpc2(ip, porta, session_id, "NTP")
    fuso_mudou = (ntp_lido or {}).get("TimeZone") != TZ_RPC2
    r_ntp = _rpc2_call(ip, porta, session_id, "configManager.setConfig", {
        "name": "NTP", "table": _tabela_ntp_rpc2(ntp_lido)
    })
    ok_ntp = r_ntp.get("result") is True
    resultados["set_ntp"] = {"ok": ok_ntp, "resp": "OK" if ok_ntp else str(r_ntp.get("error", ""))}

    if not ok_ntp and r_ntp.get("error", {}).get("code") == 285278249:
        r_lntp = _rpc2_call(ip, porta, session_id, "configManager.setConfig", {
            "name": "LocalNTP",
            "table": _tabela_ntp_rpc2(_ler_tabela_rpc2(ip, porta, session_id, "LocalNTP"))
        })
        resultados["set_ntp_local"] = {"ok": r_lntp.get("result") is True,
                                        "resp": "OK" if r_lntp.get("result") else str(r_lntp.get("error", ""))}
    ntp_ok = ok_ntp or resultados.get("set_ntp_local", {}).get("ok")
    if ntp_ok and fuso_mudou:
        print(f"  Fuso trocado (indice {TZ_RPC2}) — aguardando {ESPERA_FUSO_S}s o DVR aplicar")
        time.sleep(ESPERA_FUSO_S)

    def _enviar_hora(ts):
        try:
            r_raw = _http.post(f"http://{ip}:{porta}/RPC2",
                                  json={"method": "global.setCurrentTime",
                                        "params": {"localTime": ts},
                                        "id": 10, "session": session_id},
                                  headers={"Content-Type": "application/json"},
                                  timeout=15)
            return r_raw.json().get("result") is True
        except Exception as e:
            errmsg = str(e).lower()
            return any(k in errmsg for k in ["timed", "reset", "connect", "eof", "closed"])

    def _ler_diff():
        time.sleep(3)
        r_check = _rpc2_call(ip, porta, session_id, "global.getCurrentTime")
        if r_check.get("result") is True:
            txt = r_check.get("params", {}).get("time", "")
            if txt:
                try:
                    dt = datetime.strptime(txt[:19], "%Y-%m-%d %H:%M:%S")
                    return txt, int((dt - datetime.now()).total_seconds())
                except Exception:
                    pass
        return "", None

    # 1) Hora REAL. Antes enviava agora - offset: com deriva de relogio
    #    (DVR 10:00 as 09:00) mandava 08:00 e o erro dobrava.
    ts_enviar = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"  Hora a enviar: {ts_enviar}  (hora real)")
    ok_time = _enviar_hora(ts_enviar)
    nova_hora, novo_diff = ("", None)
    if ok_time:
        nova_hora, novo_diff = _ler_diff()
        # 2) Firmware que desloca a hora ao gravar (fuso): o diff continua
        #    alto. Reenvia compensado e desfaz se piorar.
        if novo_diff is not None and abs(novo_diff) > 60:
            ts_comp = (datetime.now() - timedelta(seconds=novo_diff)).strftime("%Y-%m-%d %H:%M:%S")
            print(f"  DVR deslocou {novo_diff:+d}s ao gravar — reenviando compensado: {ts_comp}")
            diff_antes = novo_diff
            if _enviar_hora(ts_comp):
                h2, d2 = _ler_diff()
                if d2 is not None and abs(d2) <= abs(diff_antes):
                    ts_enviar, nova_hora, novo_diff = ts_comp, h2, d2
                else:
                    print(f"  Compensacao piorou — voltando para a hora real")
                    ts_enviar = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    _enviar_hora(ts_enviar)
                    nova_hora, novo_diff = _ler_diff()
    resultados["set_time"] = {"ok": ok_time, "hora_enviada": ts_enviar}
    if nova_hora and novo_diff is not None:
        resultados["verificacao"] = {"hora_dvr": nova_hora,
                                      "diff_segundos": abs(novo_diff),
                                      "ok": abs(novo_diff) <= 60}
        print(f"  Verificacao : DVR={nova_hora}  diff={abs(novo_diff)}s")

    return resultados


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def ajustar_datahora(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Ajusta data/hora do DVR para o horário atual e configura NTP.

    NTP servidor : 216.239.35.0
    NTP intervalo: 6 minutos

    Hikvision/JFL → PUT /ISAPI/System/time + ntpServers
    Intelbras     → global.setCurrentTime + configManager.setConfig(NTP)

    Exemplos:
      ajustar_datahora("482")
      ajustar_datahora("809")
      ajustar_datahora("409", senha_forcada="<senha tecnico>")
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    _titulo(f"AJUSTE DATA/HORA  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo     : {dvr['modelo']}")
    print(f"  Tipo       : {dvr['tipo']}")
    print(f"  Porta      : {porta_http}")
    print(f"  NTP        : {NTP_SERVIDOR}  (intervalo {NTP_INTERVALO}min)")
    print(f"  Hora local : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    ok_http, motivo = _ping(dvr["ip"], porta_http)
    if not ok_http:
        print(f"  FALHA  Porta {porta_http} inacessivel: {motivo}"); return

    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]

    if tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas, verbose=False)
        if not auth_obj:
            print(f"  FALHA  Autenticacao falhou"); return
        print(f"  Auth OK ('{_mascara(senha_ok)}')")
        print()
        resultado = _ajustar_datetime_isapi(ip, porta_http, auth_obj)

        r_manual = resultado.get("set_manual", {})
        r_hora   = resultado.get("set_hora", {})
        r_ntp    = resultado.get("set_ntp", {})
        r_ativar = resultado.get("ativar_ntp", {})

        tag1 = "OK  " if r_manual.get("ok") else "AVISO"
        val1 = "ativado" if r_manual.get("ok") else f"HTTP {r_manual.get('http')} code={r_manual.get('code')}"
        print(f"  {tag1} Modo manual: {val1}")

        tag2 = "OK  " if r_hora.get("ok") else "AVISO"
        val2 = r_hora.get("hora","") if r_hora.get("ok") else f"HTTP {r_hora.get('http')} code={r_hora.get('code')}"
        print(f"  {tag2} Hora sincronizada: {val2}")

        if r_ntp.get("ok"):
            print(f"  OK   Servidor NTP: {NTP_SERVIDOR} porta=123 intervalo={NTP_INTERVALO}min")
        else:
            print(f"  AVISO Config NTP: HTTP {r_ntp.get('http')} code={r_ntp.get('code')}")

        tag4 = "OK  " if r_ativar.get("ok") else "AVISO"
        val4 = f"ativado — DVR sincronizara a cada {NTP_INTERVALO}min" if r_ativar.get("ok") else f"HTTP {r_ativar.get('http')} code={r_ativar.get('code')}"
        print(f"  {tag4} Modo NTP: {val4}")

    else:
        session_id = None
        for senha in senhas:
            sid, _ = _rpc2_login(ip, porta_http, user, senha)
            if sid:
                session_id = sid
                print(f"  Auth OK ('{_mascara(senha)}')")
                break
        if not session_id:
            print(f"  FALHA  Autenticacao falhou"); return

        print()
        resultado = _ajustar_datetime_intelbras(ip, porta_http, session_id)
        r_time  = resultado.get("set_time", {})
        r_ntp   = resultado.get("set_ntp", {})
        r_lntp  = resultado.get("set_ntp_local", {})
        r_check = resultado.get("verificacao", {})

        if r_time.get("ok"):
            print(f"  OK   Hora enviada: {r_time.get('hora_enviada','')}")
            if r_check:
                ok_v = r_check.get("ok")
                print(f"  {'OK  ' if ok_v else 'AVISO'} Verificacao: DVR={r_check.get('hora_dvr','')}  diff={r_check.get('diff_segundos',0)}s")
        else:
            print(f"  AVISO  Ajuste de hora falhou")

        if r_ntp.get("ok"):
            print(f"  OK   NTP configurado: {NTP_SERVIDOR}  intervalo={NTP_INTERVALO}min")
        elif r_lntp and r_lntp.get("ok"):
            print(f"  OK   NTP (LocalNTP) configurado: {NTP_SERVIDOR}  intervalo={NTP_INTERVALO}min")
        else:
            ntp_msg = r_ntp.get("resp", "")
            if "285278249" in str(ntp_msg) or "Authority" in str(ntp_msg):
                print(f"  AVISO  Config NTP requer usuario admin — hora ajustada manualmente")
            else:
                print(f"  AVISO  Config NTP: {ntp_msg}")
    print()
