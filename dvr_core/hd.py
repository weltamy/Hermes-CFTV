# -*- coding: utf-8 -*-
"""Verificacao de HD: ISAPI (Hik/JFL), RPC2 (Intelbras), ONVIF/LAPI (INPEX).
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
# HD — verificar_hd
# =============================================================================

def _hd_isapi(ip, porta, auth_obj):
    """
    Lê HDs via ISAPI Hikvision/JFL.
    Estrutura XML: <StorageList><hddList><hdd><id>...</id>...</hdd></hddList></StorageList>
    Itera sobre <hdd> (cada disco), nao sobre <hddList> (container).
    """
    url = f"http://{ip}:{porta}/ISAPI/ContentMgmt/Storage"
    try:
        resp = _http.get(url, auth=auth_obj, timeout=REQ_TIMEOUT)
        print(f"  ISAPI Storage  → HTTP {resp.status_code}")
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.text)
        resultado = []
        # Itera sobre <hdd> — cada elemento representa um disco físico
        # <hddList> é o container, <hdd> é o item
        for hd in _xml_iter(root, "hdd"):
            # id é o número do slot (1, 2...), hddName é o label (hdd1, hdd2...)
            id_val  = _xml_val(hd, "id") or ""
            nome    = _xml_val(hd, "hddName") or (f"hdd{id_val}" if id_val else "hdd1")
            status  = _xml_val(hd, "status") or "?"
            tipo    = _xml_val(hd, "hddType") or "?"
            prop    = _xml_val(hd, "property") or "?"
            cap_mb  = int(_xml_val(hd, "capacity") or 0)
            liv_mb  = int(_xml_val(hd, "freeSpace") or 0)
            cap_gb  = round(cap_mb / 1024, 1)
            liv_gb  = round(liv_mb / 1024, 1)
            uso     = round((cap_mb - liv_mb) / cap_mb * 100, 1) if cap_mb > 0 else 0.0
            flag    = "OK " if status.lower() in ("ok", "normal") else "!!!"
            alerta  = "  <<< HD CHEIO" if uso >= 99.9 else ("  <<< QUASE CHEIO" if uso >= 85 else "")
            print(f"\n  [{flag}] {nome}{alerta}")
            print(f"         Tipo  : {tipo}  |  Prop : {prop}")
            print(f"         Status: {status}")
            print(f"         Cap   : {cap_gb} GB  ({cap_mb} MB raw)")
            print(f"         Livre : {liv_gb} GB  ({liv_mb} MB raw)")
            print(f"         Uso   : {uso}%")
            if uso >= 99.9:
                print(f"         ATENCAO: sem espaco — DVR em modo sobrescrita circular")
            resultado.append({"nome": nome, "status": status, "uso_pct": uso,
                               "cap_gb": cap_gb, "liv_gb": liv_gb})
        if not resultado:
            print(f"  AVISO  Nenhum HD retornado — XML pode ter estrutura diferente")
        return resultado
    except Exception as e:
        print(f"  ERRO: {type(e).__name__}: {e}")
        return []


def _hd_intelbras(ip, porta, usuario, senhas):
    """
    Lê HD do Intelbras iMHDX via RPC2.

    Confirmado pelo HAR (10.99.25.215):
    - StorageDeviceManager.getDeviceInfos retorna dados em params.device (não params.infos)
    - Partitions[].Remain sempre vem 0.0 neste firmware
    - Espaço livre real: workDirectory.getInfo → FreeSpace / TotalSpace
    - Status do disco: device[].State ("Running") e Partitions[].Status ("LvAvailable")
    """
    session_id = None
    for senha in senhas:
        sid, _ = _rpc2_login(ip, porta, usuario, senha)
        if sid:
            session_id = sid
            break
    if not session_id:
        print(f"  FALHA  Nenhuma senha autenticou via RPC2")
        return

    print(f"  INFO: Intelbras iMHDX usa JSON-RPC (/RPC2_Login + /RPC2)")

    # Passo 1: informações físicas do disco (capacity, modelo, estado)
    resp = _rpc2_call(ip, porta, session_id, "StorageDeviceManager.getDeviceInfos",
                      {"volume": "InvidualPhysicalVolume"})

    # HAR confirma: dados estão em params.device, não params.infos
    devices = []
    if resp.get("result") is True:
        devices = resp.get("params", {}).get("device", []) or                   resp.get("params", {}).get("infos", [])

    if not devices:
        print(f"  AVISO  Nenhum dispositivo retornado pelo StorageDeviceManager")
        return

    # Passo 2: espaço livre real via workDirectory.getInfo
    # Partitions[].Remain vem sempre 0 neste firmware — usa workDirectory
    r_wd = _rpc2_call(ip, porta, session_id, "workDirectory.factory.instance")
    obj_id = r_wd.get("result") if isinstance(r_wd.get("result"), int) else None

    free_bytes  = 0
    total_bytes = 0
    is_error    = False

    if obj_id is not None:
        r_info = _workdir_getinfo(ip, porta, session_id, obj_id)
        if r_info.get("result") is True:
            info       = r_info.get("params", {}).get("info", {})
            free_bytes  = int(info.get("FreeSpace",  0) or 0)
            total_bytes = int(info.get("TotalSpace", 0) or 0)
            is_error    = bool(info.get("IsError", False))
    else:
        # Fallback: soma Remain das partições (pode ser 0 em firmware antigo)
        for dev in devices:
            total_bytes += int(dev.get("Capacity", 0) or 0)
            for p in dev.get("Partitions", []):
                free_bytes += int(p.get("Remain", 0) or 0)

    for dev in devices:
        nome    = dev.get("Name",   "/dev/sda")
        modelo  = dev.get("Module", "?")
        bus     = dev.get("BUS",    "SATA")
        state   = dev.get("State",  "?")   # "Running" = normal
        cap_b   = int(dev.get("Capacity", 0) or 0)

        # Status derivado do campo State e IsError do workDirectory
        status_ok = state.lower() in ("running", "ok", "normal") and not is_error
        # Usa total/free do workDirectory se disponível, senão do device
        cap_total = total_bytes if total_bytes > 0 else cap_b
        liv_b     = free_bytes

        cap_gb = round(cap_total / 1024 ** 3, 1)
        liv_gb = round(liv_b     / 1024 ** 3, 1)
        uso    = round((cap_total - liv_b) / cap_total * 100, 1) if cap_total > 0 else 0.0

        flag   = "OK " if status_ok else "!!!"
        alerta = "  <<< HD CHEIO" if uso >= 99.9 else ("  <<< QUASE CHEIO" if uso >= 85 else "")

        parts       = dev.get("Partitions", [])
        status_part = parts[0].get("Status", "?") if parts else "?"

        print(f"\n  [{flag}] {nome}{alerta}")
        print(f"         Modelo  : {modelo}  |  Bus: {bus}")
        print(f"         State   : {state}  |  Particao: {status_part}")
        print(f"         Cap     : {cap_gb} GB  ({cap_total} bytes)")
        print(f"         Livre   : {liv_gb} GB")
        print(f"         Uso     : {uso}%")
        print(f"         Partic. : {len(parts)}")
        if is_error:
            print(f"         ATENCAO : IsError=True — verifique o disco")
        elif uso >= 99.9:
            print(f"         ATENCAO : HD cheio — DVR em modo sobrescrita circular")


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def verificar_hd(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Verifica status dos HDs do DVR.

    Exemplos:
      verificar_hd("482")
      verificar_hd("546")
      verificar_hd("4293", senha_forcada="<senha tecnico>")
    """
    dvr = carregar_dvr(codigo)
    if not dvr: return
    porta_http = porta_http_dvr(dvr, porta_http)

    _titulo(f"VERIFICACAO DE HD  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo     : {dvr['modelo']}")
    print(f"  Tipo       : {dvr['tipo']}")
    print(f"  Canais     : {dvr['canais']}")
    print(f"  Usuario    : {dvr['usuario']}")
    print(f"  Porta HTTP : {porta_http}")
    print(f"  Status JSON: {dvr['status']}  |  Ult sucesso: {dvr['ultimo_sucesso'] or 'nunca'}")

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
    senhas = [senha_forcada] if senha_forcada else dvr["fila_senhas"]

    print(f"\n[2/3] Autenticando ({len(senhas)} senha(s)) — Tipo: {tipo}")

    if tipo in SERIE_ONVIF:
        if ONVIF is None:
            print("  FALHA  onvif_tools indisponivel"); return
        senha_ok, _info = ONVIF.autenticar(ip, porta_http, user, senhas)
        if not senha_ok:
            print("  FALHA  Autenticacao falhou"); return
        print(f"  OK  Autenticado ('{_mascara(senha_ok)}')")
        print(f"\n[3/3] Lendo HDs via LAPI (Storage/Containers/DetailInfos)...")
        hd = ONVIF.discos(ip, porta_http, user, senha_ok)
        if not hd["consultou"]:
            print(f"  FALHA  {hd['detalhe']}")
            return
        for d in hd["discos"]:
            rot = ONVIF.HDD_STATUS_ROTULOS.get(d["status"], "NAO MAPEADO")
            print(f"  Disco {d['id']}  {d['fabricante']:<12} "
                  f"{d['total_mb'] / 1024.0:8.1f} GB  "
                  f"livre {d['livre_mb'] / 1024.0:7.1f} GB  "
                  f"status={d['status']} ({rot})")
            if d["formatando"]:
                print(f"           formatando: {d['formatando']}%")
        print(f"\n  Resultado : {hd['detalhe']}")
        print(f"  Erro de HD: {'SIM' if hd['erro_hd'] else 'nao'}")
        # Sem esta nota alguem vai abrir chamado achando que o disco encheu.
        print("  Nota: 'livre 0,0 GB' e o estado NORMAL — o gravador enche o")
        print("        disco e passa a sobrescrever o mais antigo.")
    elif tipo in SERIE_ISAPI:
        url_auth = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_auth, user, senhas)
        if not auth_obj:
            return
        print(f"\n[3/3] Lendo HDs via ISAPI...")
        _hd_isapi(ip, porta_http, auth_obj)
        print(f"\n  Senha valida: '{_mascara(senha_ok)}'")
    else:
        print(f"\n[3/3] Lendo HDs via RPC2 (Intelbras)...")
        _hd_intelbras(ip, porta_http, user, senhas)
    print()
