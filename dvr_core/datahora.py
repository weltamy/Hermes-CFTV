# -*- coding: utf-8 -*-
"""Leitura e analise da data/hora do DVR (ISAPI / RPC2).
(Fase 3c: recorte mecanico do dvr_tools.)"""
from datetime import datetime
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
# DATA/HORA — verificar_datetime
# =============================================================================

def _datetime_hikvision(ip, porta, auth_obj):
    import re as _re
    for url in [f"http://{ip}:{porta}/ISAPI/System/time",
                f"http://{ip}:{porta}/ISAPI/System/status",
                f"http://{ip}:{porta}/ISAPI/System/deviceInfo"]:
        try:
            resp = _http.get(url, auth=auth_obj, timeout=REQ_TIMEOUT)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.text)
            local_time = (_xml_val(root, "localTime") or _xml_val(root, "LocalTime") or
                          _xml_val(root, "currentTime") or _xml_val(root, "systemTime"))
            if not local_time:
                for e in root.iter():
                    tag = e.tag.split("}")[-1].lower() if "}" in e.tag else e.tag.lower()
                    if tag == "localtime" and e.text and len(e.text.strip()) >= 10:
                        local_time = e.text.strip(); break
            if not local_time:
                continue
            timezone  = _xml_val(root, "timeZone") or ""
            ts = _re.sub(r"[+-]\d{2}:\d{2}\s*$", "", local_time.strip())
            ts = ts.replace("T", " ").replace("Z", "").strip()[:19]
            return {"datetime_str": ts, "timezone": timezone, "raw": local_time}, None
        except Exception:
            continue
    return None, "endpoint_nao_encontrado"


def _datetime_intelbras(ip, porta, session_id):
    resp = _rpc2_call(ip, porta, session_id, "global.getCurrentTime")
    if resp.get("result") is True:
        ts = resp.get("params", {}).get("time", "")
        if ts and len(str(ts)) >= 10:
            return {"datetime_str": str(ts)[:19], "timezone": "", "raw": str(ts)}, None
    return None, "nenhum_metodo_retornou_data"


def _analisar_datetime(dvr_dt: dict) -> dict:
    dvr_str = (dvr_dt or {}).get("datetime_str", "")
    if not dvr_str:
        return {"ok": False, "status": "erro", "erro": "sem data/hora",
                "dvr_datetime": "N/D", "local_datetime": "N/D",
                "diff_segundos": -1, "diff_formatado": "N/D"}
    dvr_dt_obj = None
    for fmt in ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S"]:
        try:
            dvr_dt_obj = datetime.strptime(dvr_str[:19], fmt); break
        except ValueError:
            pass
    if not dvr_dt_obj:
        return {"ok": False, "status": "erro", "erro": f"formato: {dvr_str}",
                "dvr_datetime": dvr_str, "local_datetime": "N/D",
                "diff_segundos": -1, "diff_formatado": "N/D"}
    agora  = datetime.now()
    diff   = abs((agora - dvr_dt_obj).total_seconds())
    status = "ok" if diff <= 300 else ("aviso" if diff <= 3600 else "erro")
    return {"ok": status == "ok", "status": status,
            "dvr_datetime": dvr_str,
            "local_datetime": agora.strftime("%Y-%m-%d %H:%M:%S"),
            "diff_segundos": int(diff),
            "diff_formatado": _formatar_diff(diff)}


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def verificar_datetime(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Verifica data/hora do DVR e compara com o horário local.
    Tolerância: <5min=OK · 5-60min=AVISO · >60min=ERRO

    Exemplos:
      verificar_datetime("482")
      verificar_datetime("546")
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    _titulo(f"VERIFICACAO DATA/HORA  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo  : {dvr['modelo']}")
    print(f"  Tipo    : {dvr['tipo']}")
    print(f"  Horario local: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    ok_http, motivo = _ping(dvr["ip"], porta_http)
    if not ok_http:
        print(f"  FALHA  Porta {porta_http} inacessivel: {motivo}"); return

    ip     = dvr["ip"]
    tipo   = dvr["tipo"]
    user   = dvr["usuario"]
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]
    dvr_dt = None

    if tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas, verbose=False)
        if not auth_obj:
            print(f"  FALHA  Autenticacao falhou")
            return
        print(f"  Auth OK ('{_mascara(senha_ok)}')")
        dvr_dt, _ = _datetime_hikvision(ip, porta_http, auth_obj)
    else:
        for senha in senhas:
            session_id, _ = _rpc2_login(ip, porta_http, user, senha)
            if session_id:
                print(f"  Auth OK ('{_mascara(senha)}')")
                dvr_dt, _ = _datetime_intelbras(ip, porta_http, session_id)
                break

    if not dvr_dt:
        print(f"  FALHA  Nao foi possivel obter data/hora")
        return

    analise = _analisar_datetime(dvr_dt)
    print(f"\n  Horario DVR   : {analise.get('dvr_datetime','N/D')}")
    print(f"  Horario local : {analise.get('local_datetime','N/D')}")
    print(f"  Diferenca     : {analise.get('diff_formatado','N/D')}")

    status = analise.get("status", "erro")
    diff   = analise.get("diff_formatado", "N/D")
    if status == "ok":
        print(f"  Status        : OK  Relogio sincronizado (diff={diff})")
    elif status == "aviso":
        print(f"  Status        : AVISO  Diferenca de {diff} — verifique NTP")
    else:
        print(f"  Status        : ERRO  Diferenca de {diff} — relogio desajustado!")
        print(f"  IMPACTO: timestamps de gravacao incorretos")

    if dvr_dt.get("timezone"):
        print(f"  Timezone      : {dvr_dt['timezone']}")
    print()
