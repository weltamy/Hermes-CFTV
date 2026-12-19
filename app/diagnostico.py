# -*- coding: utf-8 -*-
"""
diagnostico.py

Thread dvr-diagnostico: coleta dados estruturados de cameras, HD e firmware
a cada 2 horas, pulando DVRs OFFLINE.

Tabelas escritas:
  dvr_diagnostico_struct  -- estado atual por DVR (upsert)
  dvr_camera_hist         -- historico de cameras inoperantes (abertura/fechamento)

Uso: importar em app/__init__.py e chamar iniciar_thread_diagnostico().
"""
import os
import json
import sqlite3
import threading
import logging
import time as _time
import traceback as _tb
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

from .database import DB_PATH, BASE_DIR, conectar

logger = logging.getLogger("hermes")

import hermes_config as _hc
from dvr_core.config import PORTA_HTTP_PADRAO, PORTA_FABRICA
from dvr_core import marcas as _marcas

DIAG_INTERVALO   = int(_hc.cfg("rotinas.diagnostico.intervalo_min")) * 60
DIAG_PORTA_HTTP  = PORTA_HTTP_PADRAO
DIAG_WORKERS     = int(_hc.cfg("rotinas.diagnostico.workers"))   # menos que o monitor (coleta mais pesada)

# Statuses que indicam DVR inacessivel -- pular diagnostico
STATUS_PULAR = {
    "OFFLINE", "PING ALTO", "DESCONFIGURADO",
    "ERRO DE HD+OFFLINE", "ERRO DE HD+DESCONFIGURADO",
    "",
}

# Familias sem API de diagnostico profundo. O INPEX esteve aqui de ago a out/2026,
# quando ainda nao se conhecia o LAPI de disco/gravacao; agora tem coleta propria
# (ver os ramos SERIE_ONVIF em _coletar_dvr_body) e saiu da lista.
# Mantido o mecanismo: marca nova sem API entra aqui ate ganhar coleta.
TIPOS_SEM_DIAGNOSTICO = set()

_diag_thread  = None
_diag_lock    = threading.Lock()
_diag_status  = {
    "ultima_rodada":  None,
    "proxima_rodada": None,
    "em_andamento":   False,
    "progresso":      0,
    "total":          0,
    "ultimo_erro":    None,
}

# Cache compartilhado com monitor.py via import circular evitado --
# importa _get_dvr_tools do monitor em tempo de execucao
_dvr_tools_mod = None


# ---------------------------------------------------------------------------
# Loader de dvr_tools (reusa cache do monitor se possivel)
# ---------------------------------------------------------------------------

def _get_mod():
    """Retorna modulo dvr_tools, reusando cache do monitor.py."""
    global _dvr_tools_mod
    if _dvr_tools_mod is not None:
        return _dvr_tools_mod
    try:
        from .monitor import _get_dvr_tools
        _dvr_tools_mod = _get_dvr_tools()
    except Exception as e:
        logger.warning("Diagnostico: falha ao importar _get_dvr_tools do monitor: %s", e)
        _dvr_tools_mod = _carregar_dvr_tools_direto()
    return _dvr_tools_mod


def _carregar_dvr_tools_direto():
    # Sem loader proprio: uma segunda copia do dvr_tools teria travas e cache
    # separados do monitor. Se o import do monitor falhou, nao ha o que fazer.
    logger.error("Diagnostico: dvr_tools indisponivel (import via monitor falhou)")
    return None


# ---------------------------------------------------------------------------
# Coletar dados de um DVR
# ---------------------------------------------------------------------------

def _coletar_dvr(dvr_id, codigo, ip, canais_cadastro, tipo_stream):
    """
    Autentica uma vez via _pre_verificar_acesso e coleta:
      - cameras: ativas, inoperantes, ignoradas
      - gravacao: gravando_hoje, gravando_3dias, canais_desconfig, canais_intermitentes
      - hd: capacidade_gb, livre_gb, uso_pct, status
      - firmware/serial (se ainda nao coletado ou desatualizado)

    Retorna dict com todos os campos de dvr_diagnostico_struct.
    Em caso de falha parcial, preenche o que conseguiu e registra em erro_coleta.

    Nota: descarta prints de dvr_tools para não poluir o stdout de outras threads
    (ex: diagnóstico interativo em andamento simultâneo).
    """
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    resultado = {
        "dvr_id":        dvr_id,
        "codigo":        codigo,
        "verificado_em": agora,
        # cameras
        "canais_total":      canais_cadastro,
        "canais_ativos":     0,
        "canais_ignorados":  0,
        "cameras_sem_sinal": 0,
        # gravacao
        "gravando_hoje":        0,
        "gravando_3dias":       0,
        "canais_desconfig":     "",
        "canais_intermitentes": "",
        # hd
        "hd_capacidade_gb": 0.0,
        "hd_livre_gb":      0.0,
        "hd_uso_pct":       0.0,
        "hd_status":        "",
        # firmware
        "firmware":  "",
        "build_fw":  "",
        "serial":    "",
        # erro
        "erro_coleta": "",
        # hd evento (detectado no _salvar_diagnostico)
        "hd_evento":     "",
        "hd_evento_em":  "",
        "hd_cap_anterior": 0.0,
        # secoes lidas com sucesso nesta coleta; as ausentes mantem o
        # ultimo valor bom do banco (ver _preservar_secoes_nao_coletadas)
        "_secoes_ok": set(),
    }

    mod = _get_mod()
    if mod is None:
        resultado["erro_coleta"] = "dvr_tools indisponivel"
        return resultado

    # Descarta prints de dvr_tools nesta thread (background) para não poluir
    # o stdout de diagnósticos interativos rodando em paralelo.
    import io as _io
    mod._set_thread_stdout(_io.StringIO())

    try:
        trava = (mod.ocupar_dvr(codigo, espera=60) if hasattr(mod, "ocupar_dvr")
                 else __import__("contextlib").nullcontext())
        with trava:
            return _coletar_dvr_body(mod, resultado, codigo, dvr_id)
    finally:
        # global.logout das sessoes RPC2 abertas nesta coleta
        if hasattr(mod, "_encerrar_sessoes_thread"):
            mod._encerrar_sessoes_thread()
        mod._set_thread_stdout(None)


def _somar_sem_video(resultado, codigo, dados_3d):
    """Canais que a dupla checagem (status + snapshot) tirou do DESCONFIGURADO
    passam a contar como camera sem sinal (so se a secao cameras foi lida)."""
    motivos = dados_3d.get("sem_video_motivo") or {}
    if not motivos:
        return
    logger.info("Diagnostico: %s sem video confirmado (nao desconfigurado): %s", codigo,
                ", ".join(f"Cam {c} ({m})" for c, m in sorted(motivos.items())))
    if "cameras" not in resultado["_secoes_ok"]:
        return
    lista = resultado.get("canais_sem_sinal_lista") or []
    novos = [c for c in sorted(motivos) if c not in lista]
    if not novos:
        return
    resultado["canais_sem_sinal_lista"] = sorted(lista + novos)
    resultado["cameras_sem_sinal"]      = int(resultado["cameras_sem_sinal"]) + len(novos)
    resultado["canais_ativos"]          = max(0, int(resultado["canais_ativos"]) - len(novos))


def _coletar_dvr_body(mod, resultado, codigo, dvr_id):
    erros = []

    # --- Autenticacao unica ------------------------------------------------
    try:
        dvr = mod.carregar_dvr(codigo)
        if not dvr:
            resultado["erro_coleta"] = "codigo nao encontrado no JSON"
            return resultado
    except Exception as e:
        resultado["erro_coleta"] = f"carregar_dvr: {type(e).__name__}"
        return resultado

    # Porta HTTP do cadastro (campo "Porta HTTP"); senao dvr.porta_http_padrao.
    porta_http = mod.porta_http_dvr(dvr, DIAG_PORTA_HTTP)

    try:
        acesso = mod._pre_verificar_acesso(dvr, porta_http)
    except Exception as e:
        resultado["erro_coleta"] = f"_pre_verificar_acesso: {type(e).__name__}"
        return resultado

    if acesso["status"] != "ok":
        resultado["erro_coleta"] = acesso.get("motivo", acesso["status"])
        return resultado

    auth_obj   = acesso.get("auth_obj")
    session_id = acesso.get("session_id")
    senha_ok   = acesso.get("senha_ok", "")
    tipo       = dvr["tipo"]
    canais     = dvr["canais"]
    usuario    = dvr["usuario"]
    # speed_dome / camera IP: sem HD e sem gravacao local (ver dvr_tools)
    sem_arm    = bool(dvr.get("sem_armazenamento"))
    resultado["canais_total"] = canais

    # IP autoritativo: usar dvr["ip"] (do JSON, mesmo usado para autenticar).
    # O parametro `ip` (do banco) pode divergir se o registro nao foi sincronizado;
    # usar IP diferente do auth_obj causaria falha silenciosa.
    ip_dvr = dvr["ip"]

    # Para ISAPI: o auth_obj do _pre_verificar_acesso ja tem o nonce negociado.
    # O nonce Hikvision e valido entre endpoints — reutilizar e correto e eficiente.
    # Se um endpoint retornar 401 (nonce expirado), _novo_auth() cria objeto virgem
    # que fara o handshake Digest completo automaticamente via requests.
    def _novo_auth():
        from requests.auth import HTTPDigestAuth
        return HTTPDigestAuth(usuario, senha_ok)

    def _coletar_hd_isapi_local(ip_t, porta):
        """
        Lê HDs via ISAPI diretamente (sem passar por mod._hd_isapi),
        com logging completo do status HTTP e delay entre tentativas.

        Problema diagnosticado: mod._hd_isapi é caixa preta — quando retorna []
        não sabemos se foi 401, timeout ou XML sem <hdd>. Implementando aqui,
        controlamos cada passo e adicionamos delay de 1s entre auths para evitar
        throttle temporário de firmware Hikvision após nonce inválido.

        Ordem de tentativas:
          1. Digest com auth_obj original (nonce cacheado — caminho rápido)
          2. Digest virgem com delay (novo handshake completo)
          3. Basic com delay (firmwares que só aceitam Basic no /Storage)
        """
        import time as _time
        import xml.etree.ElementTree as _ET
        import requests as _req
        from requests.auth import HTTPDigestAuth as _Digest, HTTPBasicAuth as _Basic

        url = f"http://{ip_t}:{porta}/ISAPI/ContentMgmt/Storage"

        def _xml_iter_l(root, tag):
            for e in root.iter():
                loc = e.tag.split("}")[-1] if "}" in e.tag else e.tag
                if loc.lower() == tag.lower():
                    yield e

        def _xml_val_l(elem, tag):
            for c in elem:
                loc = c.tag.split("}")[-1] if "}" in c.tag else c.tag
                if loc.lower() == tag.lower():
                    return (c.text or "").strip()
            return ""

        def _parse(text):
            root = _ET.fromstring(text)
            out = []
            for hd in _xml_iter_l(root, "hdd"):
                cap_mb = int(_xml_val_l(hd, "capacity") or 0)
                liv_mb = int(_xml_val_l(hd, "freeSpace") or 0)
                if cap_mb > 0:
                    out.append({
                        "cap_gb": round(cap_mb / 1024, 1),
                        "liv_gb": round(liv_mb / 1024, 1),
                        "status": _xml_val_l(hd, "status") or "?",
                        "nome":   _xml_val_l(hd, "hddName") or "hdd1",
                    })
            return out

        # Esquema que o DVR anuncia (cache do dvr_tools, ja preenchido pelo
        # _pre_verificar_acesso na 8080; na 80 faz 1 sonda sem senha). Antes o
        # Basic entrava sempre: em firmware so-Digest ele falha ate com a senha
        # certa e conta para o bloqueio por tentativas.
        esquema = None
        if hasattr(mod, "_esquema_auth"):
            esquema = mod._esquema_auth(ip_t, porta, url)
            if esquema == "timeout":
                return None
        if esquema == "basic":
            auths = [("basic", _Basic(usuario, senha_ok), 0.0)]
        else:
            auths = [
                ("digest_orig",  auth_obj,                   0.0),
                ("digest_novo",  _Digest(usuario, senha_ok), 1.5),
            ]
            if esquema is None:        # esquema desconhecido: Basic por ultimo
                auths.append(("basic", _Basic(usuario, senha_ok), 1.5))

        # Retorno: lista com HDs; [] = o DVR RESPONDEU 200 sem HD com capacidade
        # (resposta definitiva: nao adianta trocar auth nem porta); None = nenhuma
        # resposta util (o chamador tenta a porta 80).
        for label, auth, delay in auths:
            if delay:
                _time.sleep(delay)
            try:
                # keep-alive da thread (mesma sessao TCP do _pre_verificar_acesso;
                # fechada no _encerrar_sessoes_thread do fim da coleta)
                r = getattr(mod, "_http", _req).get(url, auth=auth, timeout=(4, 8))
                if r.status_code == 200:
                    hds = _parse(r.text)
                    if hds:
                        if label != "digest_orig":
                            logger.info("Diagnostico: %s HD ok via %s", codigo, label)
                        return hds
                    logger.debug("Diagnostico: %s HD HTTP 200 sem cap>0 via %s",
                                 codigo, label)
                    return []
                else:
                    logger.debug("Diagnostico: %s HD HTTP %d via %s",
                                 codigo, r.status_code, label)
            except (_req.exceptions.ConnectionError, _req.exceptions.ConnectTimeout) as _e:
                # porta nao conecta: as outras autenticacoes tambem nao vao
                logger.debug("Diagnostico: %s HD sem conexao na %s: %s", codigo, porta, _e)
                return None
            except Exception as _e:
                logger.debug("Diagnostico: %s HD erro %s via %s", codigo, _e, label)

        return None

    # --- Cameras inoperantes -----------------------------------------------
    try:
        if tipo in mod.SERIE_ONVIF:
            # INPEX/Uniview: LAPI ChannelDetailInfos. Status desconhecido NAO
            # vira camera apagada — cai em "ignorados" (ver canais_detalhe).
            cd = mod.ONVIF.canais_detalhe(ip_dvr, porta_http, usuario, senha_ok)
            if not cd["consultou"]:
                raise RuntimeError("ChannelDetailInfos sem resposta")
            ativas           = cd["online"]
            canais_sem_sinal = cd["sem_sinal"]
            if cd["desconhecidos"]:
                logger.info("Diagnostico: %s canais com Status nao mapeado: %s "
                            "(calibrar onvif_tools.CANAL_STATUS_*)",
                            codigo, sorted(set(cd["desconhecidos"])))
        elif tipo in mod.SERIE_ISAPI:
            ativas, inoperantes = mod._grav_videoinput(
                ip_dvr, porta_http, auth_obj, canais, tipo)
            canais_sem_sinal = len(inoperantes)
            # lista 1-based dos canais sem sinal (Topologia pinta cada camera)
            resultado["canais_sem_sinal_lista"] = sorted(int(i["canal"]) for i in inoperantes)
        else:
            ativas, inoperantes = mod._grav_intelbras(
                ip_dvr, porta_http, usuario, dvr["fila_senhas"], canais)
            canais_sem_sinal = len(inoperantes)
            # lista 1-based dos canais sem sinal (Topologia pinta cada camera)
            resultado["canais_sem_sinal_lista"] = sorted(int(i["canal"]) for i in inoperantes)

        ignorados = max(0, canais - ativas - canais_sem_sinal)
        resultado["canais_ativos"]     = ativas
        resultado["canais_ignorados"]  = ignorados
        resultado["cameras_sem_sinal"] = canais_sem_sinal
        resultado["_secoes_ok"].add("cameras")

    except Exception as e:
        erros.append(f"cameras:{type(e).__name__}")

    # --- Gravacao ultimos 3 dias -------------------------------------------
    # Speed dome / camera IP nao grava localmente: nada a consultar (se
    # consultado, a busca volta vazia e o canal apareceria "desconfigurado").
    if sem_arm:
        resultado["canais_desconfig"]     = ""
        resultado["canais_intermitentes"] = ""
        resultado["_secoes_ok"].add("gravacao")
    else:
        try:
            if tipo in mod.SERIE_ONVIF:
                # INPEX/Uniview: LAPI RecordStatus = estado AGORA, por canal.
                # Nao e historico de 3 dias — o firmware nao tem busca de
                # gravacao por canal (o ONVIF Profile G aqui so enxerga o
                # canal 1, mesmo com os 8 gravando). Para o proposito do painel
                # — achar gravador que parou — o estado atual e o sinal certo,
                # entao os dois campos recebem a mesma contagem instantanea.
                gr = mod.ONVIF.gravacao_canais(ip_dvr, porta_http,
                                               usuario, senha_ok)
                if not gr["consultou"]:
                    raise RuntimeError("RecordStatus sem resposta")
                resultado["gravando_3dias"]       = gr["gravando"]
                resultado["gravando_hoje"]        = gr["gravando"]
                resultado["canais_desconfig"]     = ",".join(str(c) for c in gr["parados"])
                # sem historico nao da para distinguir intermitente de parado
                resultado["canais_intermitentes"] = ""
            else:
                dados_3d = mod._gravacao_3dias_dados(
                    ip_dvr, porta_http, tipo, canais, auth_obj, session_id)

                desconfig = dados_3d.get("canais_desconfig", [])
                interm    = dados_3d.get("canais_intermitentes", [])
                ok_canais = dados_3d.get("canais_ok", [])
                resultado["gravando_3dias"]       = len(ok_canais)
                resultado["gravando_hoje"]        = len(ok_canais)
                resultado["canais_desconfig"]     = ",".join(str(c) for c in desconfig)
                resultado["canais_intermitentes"] = ",".join(str(c) for c in interm)
                _somar_sem_video(resultado, codigo, dados_3d)

            resultado["_secoes_ok"].add("gravacao")

        except Exception as e:
            erros.append(f"gravacao:{type(e).__name__}")

    # --- HD ----------------------------------------------------------------
    # Para ISAPI: usa _coletar_hd_isapi_local que controla auth + delay + logging.
    # Tenta a porta do equipamento primeiro, fallback na porta de fabrica.
    try:
        if sem_arm:
            # Informativo, nunca alerta — os relatorios ignoram este valor.
            resultado["hd_status"] = "n/d (sem armazenamento)"
            resultado["_secoes_ok"].add("hd")
        elif tipo in mod.SERIE_ONVIF:
            # INPEX/Uniview: LAPI Storage/Containers/DetailInfos.
            hd = mod.ONVIF.discos(ip_dvr, porta_http, usuario, senha_ok)
            if not hd["consultou"]:
                erros.append("hd:sem_resposta")
            else:
                cap = hd["total_gb"]
                # ATENCAO: RemainCapacity vem 0 num NVR saudavel — o gravador
                # enche o disco e sobrescreve. Entao livre=0 e uso=100% sao o
                # estado NORMAL desta familia, nao alerta. O _detectar_evento_hd
                # trata disso sozinho: sem espaco livre, a heuristica
                # "hd_livre_gb > HD_LIVRE_NOVO_GB => disco trocado" nunca dispara
                # e a troca passa a ser detectada so por mudanca de capacidade,
                # que e o sinal confiavel aqui.
                resultado["hd_capacidade_gb"] = cap
                resultado["hd_livre_confiavel"] = False   # ver _detectar_evento_hd
                resultado["hd_livre_gb"]      = round(
                    sum(d["livre_mb"] for d in hd["discos"]) / 1024.0, 1)
                resultado["hd_uso_pct"]       = round(
                    (cap - resultado["hd_livre_gb"]) / cap * 100, 1) if cap > 0 else 0.0
                # hd_status precisa ser o token curto que _detectar_evento_hd
                # entende ("ok"/"normal" = saudavel), nao a frase do detalhe.
                if hd["erro_hd"]:
                    resultado["hd_status"] = "erro"
                elif "nao mapeado" in hd["detalhe"]:
                    # nem ok nem erro: nao dispara evento e fica visivel no painel
                    resultado["hd_status"] = hd["detalhe"][:60]
                else:
                    resultado["hd_status"] = "ok"
                resultado["_secoes_ok"].add("hd")
                logger.info("Diagnostico: %s HD cap=%.1fGB livre=%.1fGB status=%s",
                            codigo, cap, resultado["hd_livre_gb"],
                            resultado["hd_status"])
        elif tipo in mod.SERIE_ISAPI:
            hds = _coletar_hd_isapi_local(ip_dvr, porta_http)

            # Fallback na porta de fabrica — alguns firmwares so expõem /Storage nela.
            # So quando a porta normal nao deu resposta util (None); 200 sem HD e definitivo.
            if hds is None and porta_http != PORTA_FABRICA:
                hds_alt = _coletar_hd_isapi_local(ip_dvr, PORTA_FABRICA)
                if hds_alt:
                    hds = hds_alt
                    logger.info("Diagnostico: %s HD via porta %d (fallback)", codigo, PORTA_FABRICA)

            if hds:
                cap_total = sum(h.get("cap_gb", 0.0) for h in hds)
                liv_total = sum(h.get("liv_gb", 0.0) for h in hds)
                uso_medio = round(
                    (cap_total - liv_total) / cap_total * 100, 1
                ) if cap_total > 0 else 0.0
                status_hd = "ok"
                for h in hds:
                    s = (h.get("status") or "").lower()
                    if s not in ("ok", "normal", ""):
                        status_hd = s
                        break
                resultado["hd_capacidade_gb"] = round(cap_total, 1)
                resultado["hd_livre_gb"]       = round(liv_total, 1)
                resultado["hd_uso_pct"]        = uso_medio
                resultado["hd_status"]         = status_hd
                resultado["_secoes_ok"].add("hd")
                logger.info("Diagnostico: %s HD cap=%.1fGB livre=%.1fGB status=%s",
                            codigo, cap_total, liv_total, status_hd)
            else:
                erros.append("hd:sem_hd")
                logger.warning("Diagnostico: %s HD sem dados em todas tentativas", codigo)
        else:
            _coletar_hd_intelbras(mod, ip_dvr, session_id, resultado, porta_http)
            if resultado["hd_status"] == "nao detectado":
                # RPC sem devices: falha de leitura ou disco ausente — nao
                # distinguivel aqui. Mantem o ultimo valor bom; o alarme de
                # HD ausente e do monitor (status ERRO DE HD).
                erros.append("hd:nao_detectado")
            else:
                resultado["_secoes_ok"].add("hd")

    except Exception as e:
        erros.append(f"hd:{type(e).__name__}")

    # --- Firmware / Serial ------------------------------------------------
    try:
        serial_atual = _ler_estado_anterior(dvr_id)
        if not serial_atual or not serial_atual.get('serial'):
            if tipo in mod.SERIE_ONVIF:
                # O _pre_verificar_acesso ja trouxe modelo/serial/firmware do
                # ONVIF GetDeviceInformation: reaproveitar evita uma chamada a
                # mais num equipamento que derruba conexao sob rajada.
                oi = acesso.get("onvif_info") or {}
                info = {"serial":   oi.get("serial", ""),
                        "firmware": oi.get("firmware", ""),
                        "fw_data":  ""}
                if not info["serial"]:
                    info = mod.ONVIF.info_dispositivo_lapi(
                        ip_dvr, porta_http, usuario, senha_ok)
                    info["fw_data"] = ""
            elif tipo in mod.SERIE_ISAPI:
                info = mod._serial_isapi(ip_dvr, porta_http, auth_obj)
                if not info.get("serial"):
                    info = mod._serial_isapi(ip_dvr, porta_http, _novo_auth())
            else:
                # Intelbras: o serial vem do CGI magicBox e exige usuario+senha.
                # Sem eles o passo CGI e pulado e o serial volta SEMPRE vazio,
                # o que fazia esta coleta retentar em toda rodada.
                info = mod._serial_intelbras(
                    ip_dvr, porta_http, session_id,
                    usuario=usuario, senha_ok=senha_ok,
                    senhas=dvr["fila_senhas"],
                )

            resultado["firmware"] = str(info.get("firmware") or "")
            resultado["build_fw"] = str(info.get("fw_data")  or "")
            resultado["serial"]   = str(info.get("serial")   or "")
        else:
            resultado["firmware"] = serial_atual["firmware"]
            resultado["build_fw"] = serial_atual["build_fw"]
            resultado["serial"]   = serial_atual["serial"]

    except Exception as e:
        erros.append(f"serial:{type(e).__name__}")

    if erros:
        resultado["erro_coleta"] = "; ".join(erros)

    return resultado


def _coletar_hd_intelbras(mod, ip, session_id, resultado, porta=DIAG_PORTA_HTTP):
    """
    Extrai capacidade/livre/uso numericamente para DVRs Intelbras via RPC2.
    Escreve diretamente em resultado.
    """
    rpc = mod._rpc2_call

    resp = rpc(ip, porta, session_id,
               "StorageDeviceManager.getDeviceInfos",
               {"volume": "InvidualPhysicalVolume"})
    devices = []
    if resp.get("result") is True:
        devices = (resp.get("params", {}).get("device") or
                   resp.get("params", {}).get("infos") or [])

    if not devices:
        resultado["hd_status"] = "nao detectado"
        return

    # Espaco real via workDirectory
    free_b  = 0
    total_b = 0
    is_err  = False
    r_wd = rpc(ip, porta, session_id, "workDirectory.factory.instance")
    obj_id = r_wd.get("result") if isinstance(r_wd.get("result"), int) else None
    if obj_id is not None:
        r_info = mod._workdir_getinfo(ip, porta, session_id, obj_id)
        if r_info.get("result") is True:
            info    = r_info.get("params", {}).get("info", {})
            free_b  = int(info.get("FreeSpace",  0) or 0)
            total_b = int(info.get("TotalSpace", 0) or 0)
            is_err  = bool(info.get("IsError", False))

    # Fallback: soma capacidade dos devices
    if total_b == 0:
        for dev in devices:
            total_b += int(dev.get("Capacity", 0) or 0)

    cap_gb = round(total_b / 1024 ** 3, 1)
    liv_gb = round(free_b  / 1024 ** 3, 1)
    uso    = round((total_b - free_b) / total_b * 100, 1) if total_b > 0 else 0.0

    # Status
    status_hd = "ok"
    if is_err:
        status_hd = "erro"
    else:
        for dev in devices:
            state = (dev.get("State", "") or "").lower()
            if state and state not in ("running", "ok", "normal"):
                status_hd = state
                break

    resultado["hd_capacidade_gb"] = cap_gb
    resultado["hd_livre_gb"]      = liv_gb
    resultado["hd_uso_pct"]       = uso
    resultado["hd_status"]        = status_hd


def _ler_estado_anterior(dvr_id):
    """
    Retorna dict com o estado anterior do dvr_diagnostico_struct,
    ou None se ainda nao foi coletado.
    Usado para:
      - Evitar recoleta de serial/firmware ja conhecido
      - Detectar transicao de hd_status (erro -> ok)
      - Comparar hd_capacidade_gb (disco diferente = troca fisica)
    """
    try:
        con = conectar(timeout=5)
        con.row_factory = sqlite3.Row
        row = con.execute(
            """SELECT firmware, build_fw, serial,
                      hd_status, hd_capacidade_gb, hd_livre_gb,
                      hd_evento, hd_evento_em
               FROM dvr_diagnostico_struct WHERE dvr_id = ?""",
            (dvr_id,)
        ).fetchone()
        con.close()
        if row:
            return {
                "firmware":       row["firmware"]       or "",
                "build_fw":       row["build_fw"]       or "",
                "serial":         row["serial"]         or "",
                "hd_status":      row["hd_status"]      or "",
                "hd_capacidade_gb": float(row["hd_capacidade_gb"] or 0),
                "hd_livre_gb":    float(row["hd_livre_gb"]    or 0),
                "hd_evento":      row["hd_evento"]      or "",
                "hd_evento_em":   row["hd_evento_em"]   or "",
            }
    except Exception as e:
        # None = "primeira leitura": evento de HD/serial pode ser recalculado errado.
        logger.warning("Diagnostico: estado anterior ilegivel dvr_id=%s (%s: %s)",
                       dvr_id, type(e).__name__, e)
    return None


# Alias para compatibilidade com chamadas existentes
def _ler_serial_banco(dvr_id):
    estado = _ler_estado_anterior(dvr_id)
    if estado and estado["serial"]:
        return estado
    return None


# ---------------------------------------------------------------------------
# Deteccao de evento de HD (troca vs recuperacao temporaria)
# ---------------------------------------------------------------------------

# Limiar de espaco livre para considerar HD novo (disco cheio tem ~0 GB livre)
HD_LIVRE_NOVO_GB = 50.0

# Tolerancia de capacidade para considerar o mesmo disco fisico (+-5%)
HD_CAP_TOLERANCIA = 0.05


def _detectar_evento_hd(anterior, resultado):
    """
    Compara o estado anterior de HD com o atual e retorna
    (hd_evento, hd_evento_em, hd_cap_anterior).

    Logica:
      1. Se hd_status era erro e agora e ok:
           - hd_livre_gb > HD_LIVRE_NOVO_GB  OU  capacidade mudou  => 'trocado'
           - Caso contrario                                          => 'recuperado'
      2. Se hd_status era ok e capacidade mudou significativamente:
           => 'trocado'  (substituicao sem ter passado por estado de erro)
         Mudanca de capacidade so vale como troca com o disco vazio
         (livre > HD_LIVRE_NOVO_GB); cheio = um dos HDs sumiu/voltou.
      3. Manter evento anterior se ainda dentro da janela de 7 dias.
      4. Limpar apos 7 dias (evento ja expirou).
    """
    agora = resultado["verificado_em"]

    # Sem estado anterior: primeira coleta, nada a detectar
    if anterior is None:
        return "", "", resultado["hd_capacidade_gb"]

    status_ant = (anterior.get("hd_status") or "").lower()
    status_now = (resultado["hd_status"] or "").lower()
    cap_ant    = float(anterior.get("hd_capacidade_gb") or 0)
    cap_now    = float(resultado["hd_capacidade_gb"]    or 0)
    liv_now    = float(resultado["hd_livre_gb"]         or 0)
    ev_ant     = anterior.get("hd_evento")   or ""
    ev_em_ant  = anterior.get("hd_evento_em") or ""

    STATUS_ERRO = {"erro", "error", "abnormal", "unformatted", "sleeping"}
    era_erro = any(e in status_ant for e in STATUS_ERRO) and status_ant not in ("ok","normal","")
    e_ok_now = status_now in ("ok", "normal")

    # ── Detectar mudanca de capacidade (troca fisica) ──────────────────
    cap_mudou = (
        cap_ant > 0 and cap_now > 0 and
        abs(cap_now - cap_ant) / cap_ant > HD_CAP_TOLERANCIA
    )
    # Disco novo chega vazio. Capacidade mudou com o disco cheio = um dos HDs
    # sumiu ou voltou (DVR com 2 HDs), nao troca. INPEX nao informa o livre
    # (hd_livre_confiavel=False): la a capacidade e o unico sinal.
    livre_confiavel = resultado.get("hd_livre_confiavel", True)
    troca_por_cap = cap_mudou and (liv_now > HD_LIVRE_NOVO_GB or not livre_confiavel)
    if cap_mudou and not troca_por_cap:
        logger.warning("Diagnostico: %s capacidade de HD %.0fGB -> %.0fGB com %.0fGB livre"
                       " (HD sumiu/voltou, nao conta como troca)",
                       resultado.get("codigo", "?"), cap_ant, cap_now, liv_now)

    # ── Caso 1: saiu de erro e voltou ok ──────────────────────────────
    if era_erro and e_ok_now:
        if troca_por_cap or liv_now > HD_LIVRE_NOVO_GB:
            return "trocado", agora, cap_now
        else:
            return "recuperado", agora, cap_now

    # ── Caso 2: estava ok, capacidade mudou (troca sem erro previo) ───
    if not era_erro and e_ok_now and troca_por_cap:
        return "trocado", agora, cap_now

    # ── Manter ou expirar evento anterior ────────────────────────────
    if ev_ant and ev_em_ant:
        try:
            fmt    = "%Y-%m-%d %H:%M:%S"
            dt_ev  = datetime.strptime(ev_em_ant, fmt)
            dt_now = datetime.strptime(agora,     fmt)
            dias   = (dt_now - dt_ev).days
            if (dt_now - dt_ev).total_seconds() / 86400 < 7.0:
                return ev_ant, ev_em_ant, cap_ant if cap_ant else cap_now
        except Exception:
            pass

    # Sem evento
    return "", "", cap_now



# ---------------------------------------------------------------------------
# Salvar resultado + historico de cameras
# ---------------------------------------------------------------------------

_CAMPOS_POR_SECAO = {
    "cameras":  ("canais_ativos", "canais_ignorados", "cameras_sem_sinal"),
    "gravacao": ("gravando_hoje", "gravando_3dias",
                 "canais_desconfig", "canais_intermitentes"),
    "hd":       ("hd_capacidade_gb", "hd_livre_gb", "hd_uso_pct", "hd_status"),
}


def _preservar_secoes_nao_coletadas(con, resultado):
    """
    Coleta que falha (auth, timeout, HD sem resposta) nao pode gravar zeros
    por cima do ultimo valor bom: o relatorio mostraria 0 GB, a retencao
    leria hd_uso_pct=0 ("Em formacao") e a deteccao de troca de HD perderia
    a referencia. Copia do banco os campos das secoes nao lidas.
    """
    ok = resultado.get("_secoes_ok")
    if ok is None:
        return
    faltam = [s for s in _CAMPOS_POR_SECAO if s not in ok]
    if not faltam:
        return
    row = con.execute("SELECT * FROM dvr_diagnostico_struct WHERE dvr_id = ?",
                      (resultado["dvr_id"],)).fetchone()
    if not row:
        return
    for secao in faltam:
        for campo in _CAMPOS_POR_SECAO[secao]:
            resultado[campo] = row[campo]


def _salvar_diagnostico(resultado):
    """
    1. Upsert em dvr_diagnostico_struct (sempre 1 linha por DVR).
    2. Detecta mudancas em cameras_sem_sinal e atualiza dvr_camera_hist:
       - Nova camera inoperante  -> INSERT (dt_inicio, status_atend='pendente')
       - Camera voltou (era inop, agora ok) -> UPDATE SET dt_fim, duracao_horas
    """
    dvr_id  = resultado["dvr_id"]
    agora   = resultado["verificado_em"]
    codigo  = resultado["codigo"]

    try:
        con = conectar(timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=10000")
        con.row_factory = sqlite3.Row

        # ── 0. Secoes nao coletadas mantem o ultimo valor bom ───────────────
        _preservar_secoes_nao_coletadas(con, resultado)

        # ── 0b. Ler estado anterior para detectar evento de HD ───────────────
        anterior = _ler_estado_anterior(dvr_id)
        hd_evento, hd_evento_em, hd_cap_ant = _detectar_evento_hd(anterior, resultado)
        if hd_evento:
            logger.info(
                "Diagnostico: %s HD evento=%s (cap_ant=%.0fGB cap_now=%.0fGB livre=%.0fGB)",
                codigo, hd_evento,
                anterior.get("hd_capacidade_gb", 0) if anterior else 0,
                resultado["hd_capacidade_gb"],
                resultado["hd_livre_gb"],
            )

        # ── 1. Upsert dvr_diagnostico_struct ─────────────────────────────────
        con.execute("""
            INSERT INTO dvr_diagnostico_struct
                (dvr_id, codigo, verificado_em,
                 canais_total, canais_ativos, canais_ignorados, cameras_sem_sinal,
                 gravando_hoje, gravando_3dias, canais_desconfig, canais_intermitentes,
                 hd_capacidade_gb, hd_livre_gb, hd_uso_pct, hd_status,
                 firmware, build_fw, serial, erro_coleta,
                 hd_evento, hd_evento_em, hd_cap_anterior)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(dvr_id) DO UPDATE SET
                verificado_em        = excluded.verificado_em,
                canais_total         = excluded.canais_total,
                canais_ativos        = excluded.canais_ativos,
                canais_ignorados     = excluded.canais_ignorados,
                cameras_sem_sinal    = excluded.cameras_sem_sinal,
                gravando_hoje        = excluded.gravando_hoje,
                gravando_3dias       = excluded.gravando_3dias,
                canais_desconfig     = excluded.canais_desconfig,
                canais_intermitentes = excluded.canais_intermitentes,
                hd_capacidade_gb     = excluded.hd_capacidade_gb,
                hd_livre_gb          = excluded.hd_livre_gb,
                hd_uso_pct           = excluded.hd_uso_pct,
                hd_status            = excluded.hd_status,
                firmware  = CASE WHEN excluded.firmware  != '' THEN excluded.firmware  ELSE firmware  END,
                build_fw  = CASE WHEN excluded.build_fw  != '' THEN excluded.build_fw  ELSE build_fw  END,
                serial    = CASE WHEN excluded.serial    != '' THEN excluded.serial    ELSE serial    END,
                erro_coleta    = excluded.erro_coleta,
                hd_evento      = excluded.hd_evento,
                hd_evento_em   = excluded.hd_evento_em,
                hd_cap_anterior = excluded.hd_cap_anterior
        """, (
            dvr_id, codigo, agora,
            resultado["canais_total"],
            resultado["canais_ativos"],
            resultado["canais_ignorados"],
            resultado["cameras_sem_sinal"],
            resultado["gravando_hoje"],
            resultado["gravando_3dias"],
            resultado["canais_desconfig"],
            resultado["canais_intermitentes"],
            resultado["hd_capacidade_gb"],
            resultado["hd_livre_gb"],
            resultado["hd_uso_pct"],
            resultado["hd_status"],
            resultado["firmware"],
            resultado["build_fw"],
            resultado["serial"],
            resultado["erro_coleta"],
            hd_evento,
            hd_evento_em,
            hd_cap_ant,
        ))

        # ── 1b. Quais canais estao sem sinal (so se a secao cameras foi lida;
        #        ONVIF nao preenche a lista e mantem o valor anterior) ─────────
        if ("canais_sem_sinal_lista" in resultado
                and "cameras" in (resultado.get("_secoes_ok") or ())):
            try:
                con.execute("UPDATE dvr_diagnostico_struct SET canais_sem_sinal_json = ?"
                            " WHERE dvr_id = ?",
                            (json.dumps(resultado["canais_sem_sinal_lista"]), dvr_id))
            except sqlite3.OperationalError as e:   # coluna ainda nao migrada
                logger.debug("Diagnostico: %s canais_sem_sinal_json: %s", codigo, e)

        # ── 2. Historico de cameras ───────────────────────────────────────────
        _atualizar_camera_hist(con, dvr_id, codigo, resultado, agora)

        # ── 3. Ranking: incrementa hd_troca_count quando HD foi trocado ──────
        # So no ciclo em que a troca foi detectada: _detectar_evento_hd mantem
        # o evento por 7 dias (hd_evento_em antigo) e cada ciclo somava +1.
        if hd_evento == "trocado" and hd_evento_em == agora:
            con.execute(
                "INSERT INTO dvr_ranking_eventos (dvr_id) VALUES (?) ON CONFLICT(dvr_id) DO NOTHING",
                (dvr_id,)
            )
            con.execute(
                """
                UPDATE dvr_ranking_eventos
                   SET hd_troca_count     = hd_troca_count + 1,
                       ultima_hd_troca_em = ?
                 WHERE dvr_id = ?
                """,
                (agora, dvr_id)
            )

        con.commit()
        con.close()

    except Exception as e:
        logger.warning("Diagnostico: falha ao salvar dvr_id=%s: %s", dvr_id, e)


# Camera que volta e cai de novo dentro desta janela reabre o mesmo episodio
# (32% dos episodios duravam < 3 h = 1 ciclo de diagnostico).
CAMERA_HIST_REABRIR_H = 6


def _atualizar_camera_hist(con, dvr_id, codigo, resultado, agora):
    """
    Historico de cameras inoperantes (Relatorios > Cameras).
    POR CANAL quando a coleta traz canais_sem_sinal_lista (ISAPI/Intelbras):
      - canal sem sinal sem registro aberto -> abre (ou reabre o episodio
        fechado ha < CAMERA_HIST_REABRIR_H)
      - registro aberto de canal que voltou -> fecha
      - registros antigos canal=0 (versao por contagem) viram o canal real,
        mantendo o dt_inicio mais antigo; os que sobram sao fechados.
    Sem lista (ONVIF): por contagem, fechando o excedente mais recente.
    """
    sem_sinal_atual = int(resultado.get("cameras_sem_sinal", 0))
    erro_coleta     = resultado.get("erro_coleta", "")

    # Se houve erro na coleta de cameras, nao alterar historico
    if "cameras:" in erro_coleta:
        return
    # Valores copiados do banco (coleta falhou) nao sao leitura nova
    secoes_ok = resultado.get("_secoes_ok")
    if secoes_ok is not None and "cameras" not in secoes_ok:
        return
    # Leitura vazia (nenhum canal com nem sem sinal): nao e evidencia.
    # So 0 ativas NAO basta: e o caso "todas as cameras caidas" (antes congelava).
    if int(resultado.get("canais_ativos", 0)) == 0 and sem_sinal_atual == 0:
        return

    abertos = con.execute(
        "SELECT id, canal, dt_inicio FROM dvr_camera_hist "
        "WHERE dvr_id = ? AND dt_fim IS NULL ORDER BY dt_inicio, id",
        (dvr_id,)
    ).fetchall()

    lista = resultado.get("canais_sem_sinal_lista")
    if lista is None:
        _camera_hist_por_contagem(con, dvr_id, codigo, sem_sinal_atual, abertos, agora)
        return

    sem_sinal = {int(c) for c in lista}
    por_canal = {r["canal"]: r for r in abertos if r["canal"]}
    legado    = [r for r in abertos if not r["canal"]]      # canal=0, mais antigo primeiro

    for canal in sorted(sem_sinal - set(por_canal)):
        if legado:
            r = legado.pop(0)
            con.execute("UPDATE dvr_camera_hist SET canal = ? WHERE id = ?", (canal, r["id"]))
            logger.info("Diagnostico: %s hist_id=%d canal 0 -> Cam %d", codigo, r["id"], canal)
        elif not _camera_hist_reabrir(con, dvr_id, codigo, canal, agora):
            con.execute(
                """INSERT INTO dvr_camera_hist
                   (dvr_id, codigo, canal, dt_inicio, status_atend)
                   VALUES (?, ?, ?, ?, 'pendente')""",
                (dvr_id, codigo, canal, agora))
            logger.info("Diagnostico: %s Cam %d inoperante registrada", codigo, canal)

    for canal, r in por_canal.items():
        if canal not in sem_sinal:
            _camera_hist_fechar(con, codigo, r, agora)
    for r in legado:                       # canal=0 sem camera correspondente
        _camera_hist_fechar(con, codigo, r, agora)


def _camera_hist_fechar(con, codigo, r, agora):
    duracao = _calcular_duracao_horas(r["dt_inicio"], agora)
    con.execute("UPDATE dvr_camera_hist SET dt_fim = ?, duracao_horas = ? WHERE id = ?",
                (agora, duracao, r["id"]))
    logger.info("Diagnostico: %s hist_id=%d Cam %s fechado (%.1fh)",
                codigo, r["id"], r["canal"], duracao)


def _camera_hist_reabrir(con, dvr_id, codigo, canal, agora) -> bool:
    """Reabre o episodio do canal fechado ha menos de CAMERA_HIST_REABRIR_H."""
    try:
        limite = (datetime.strptime(agora, "%Y-%m-%d %H:%M:%S")
                  - timedelta(hours=CAMERA_HIST_REABRIR_H)).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    r = con.execute(
        "SELECT id FROM dvr_camera_hist WHERE dvr_id = ? AND canal = ? "
        "AND dt_fim IS NOT NULL AND dt_fim >= ? ORDER BY dt_fim DESC LIMIT 1",
        (dvr_id, canal, limite)).fetchone()
    if not r:
        return False
    con.execute("UPDATE dvr_camera_hist SET dt_fim = NULL, duracao_horas = NULL WHERE id = ?",
                (r["id"],))
    logger.info("Diagnostico: %s Cam %d caiu de novo: hist_id=%d reaberto", codigo, canal, r["id"])
    return True


def _camera_hist_por_contagem(con, dvr_id, codigo, sem_sinal_atual, abertos, agora):
    """ONVIF nao informa QUAIS canais: abre canal=0 pela contagem e fecha o
    excedente mais recente quando a contagem cai (antes so fechava em 0)."""
    n_abertos = len(abertos)
    if sem_sinal_atual > n_abertos:
        for _ in range(sem_sinal_atual - n_abertos):
            con.execute(
                """INSERT INTO dvr_camera_hist
                   (dvr_id, codigo, canal, dt_inicio, status_atend)
                   VALUES (?, ?, 0, ?, 'pendente')""",
                (dvr_id, codigo, agora))
            logger.info("Diagnostico: %s nova camera inoperante registrada", codigo)
    elif sem_sinal_atual < n_abertos:
        for r in list(abertos)[sem_sinal_atual:]:
            _camera_hist_fechar(con, codigo, r, agora)


def _calcular_duracao_horas(dt_inicio_str, dt_fim_str):
    """Retorna duracao em horas entre duas strings '%Y-%m-%d %H:%M:%S'."""
    try:
        fmt   = "%Y-%m-%d %H:%M:%S"
        inicio = datetime.strptime(dt_inicio_str, fmt)
        fim    = datetime.strptime(dt_fim_str,    fmt)
        return round((fim - inicio).total_seconds() / 3600, 2)
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# Loop principal
# ---------------------------------------------------------------------------

def _rodar_diagnostico():
    global _diag_status

    with _diag_lock:
        if _diag_status["em_andamento"]:
            logger.info("Diagnostico: rodada ja em andamento, pulando.")
            return
        _diag_status["em_andamento"] = True

    logger.info("Diagnostico: iniciando rodada...")
    inicio = datetime.now()

    try:
        con = conectar(timeout=10)
        con.row_factory = sqlite3.Row

        # Carrega DVRs ativos cujo status NAO e offline/inacessivel
        rows = con.execute("""
            SELECT d.id, d.codigo, d.ip, d.canais, d.tipo_stream,
                   COALESCE(m.status, '') AS mon_status
            FROM dvrs d
            LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
            WHERE d.ativo = 1
            ORDER BY d.id
        """).fetchall()
        con.close()

        # Filtra DVRs acessiveis e com API de diagnostico
        elegiveis = [
            r for r in rows
            if r["mon_status"] not in STATUS_PULAR
            and (r["tipo_stream"] or "").lower() not in TIPOS_SEM_DIAGNOSTICO
        ]

        total_ativos = len(rows)
        total_diag   = len(elegiveis)
        total_sem_api = sum(
            1 for r in rows
            if (r["tipo_stream"] or "").lower() in TIPOS_SEM_DIAGNOSTICO
        )
        if total_sem_api:
            logger.info(
                "Diagnostico: %d DVR(s) fora da rodada por falta de API "
                "de diagnostico (tipos: %s)",
                total_sem_api, ", ".join(sorted(TIPOS_SEM_DIAGNOSTICO))
            )

        _diag_status.update({
            "total":          total_diag,
            "progresso":      0,
            "ultima_rodada":  inicio.strftime("%d/%m/%Y %H:%M:%S"),
            "ultimo_erro":    None,
        })

        logger.info(
            "Diagnostico: %d/%d DVRs elegiveis (pulando %d offline/inacessiveis)",
            total_diag, total_ativos, total_ativos - total_diag
        )

        def coletar(row):
            return _coletar_dvr(
                row["id"], row["codigo"], row["ip"],
                int(row["canais"] or 8), row["tipo_stream"] or _marcas.PADRAO
            )

        with ThreadPoolExecutor(max_workers=DIAG_WORKERS) as pool:
            futuros = {pool.submit(coletar, r): r for r in elegiveis}
            done = 0
            for fut in as_completed(futuros):
                try:
                    res = fut.result()
                    _salvar_diagnostico(res)
                    if res.get("erro_coleta"):
                        logger.debug(
                            "Diagnostico: %s coleta parcial — %s",
                            res["codigo"], res["erro_coleta"]
                        )
                except Exception as e:
                    row = futuros[fut]
                    logger.warning(
                        "Diagnostico: erro inesperado em %s: %s", row["codigo"], e
                    )
                done += 1
                _diag_status["progresso"] = done

        duracao = (datetime.now() - inicio).total_seconds()
        logger.info(
            "Diagnostico: rodada concluida -- %d DVRs em %.1fs",
            total_diag, duracao
        )

    except Exception as e:
        _diag_status["ultimo_erro"] = str(e)
        logger.exception("Diagnostico: erro na rodada: %s", e)
    finally:
        _diag_status["em_andamento"] = False


def _loop_diagnostico():
    # Aguarda 5 minutos apos o startup para nao competir com o monitor inicial
    logger.info("Diagnostico: aguardando 5min antes da primeira coleta...")
    _time.sleep(5 * 60)
    while True:
        proxima = datetime.fromtimestamp(
            datetime.now().timestamp() + DIAG_INTERVALO
        ).strftime("%H:%M:%S")
        _diag_status["proxima_rodada"] = proxima
        _rodar_diagnostico()
        _time.sleep(DIAG_INTERVALO)


# ---------------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------------

def iniciar_thread_diagnostico():
    """Inicia a thread dvr-diagnostico. Chamar em create_app()."""
    global _diag_thread
    if _diag_thread and _diag_thread.is_alive():
        return
    _diag_thread = threading.Thread(
        target=_loop_diagnostico, name="dvr-diagnostico", daemon=True
    )
    _diag_thread.start()
    logger.info("Diagnostico: thread iniciada.")


def status_diagnostico() -> dict:
    """Retorna snapshot do estado atual da thread de diagnóstico."""
    return dict(_diag_status)


def forcar_rodada():
    """Dispara uma rodada imediata em background (não bloqueia)."""
    t = threading.Thread(target=_rodar_diagnostico, daemon=True)
    t.start()
