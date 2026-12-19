# -*- coding: utf-8 -*-
"""
Classificacao do status de monitoramento -- SEM rede, so dados.

monitorar() coleta (ping, auth, HD, relogio, gravacao) e entrega os fatos
para estas funcoes, que decidem status e detalhe. Assim as regras que ja
geraram falso DESCONFIGURADO / PING ALTO sao testaveis sem DVR
(testar/test_status.py). Mesmas regras e textos do monitorar() anterior.
"""

LIMITE_DT_S = 180        # 3 minutos: acima disso e ERRO DE DATA/HORA

from .config import PORTA_FABRICA   # porta de fabrica (DESCONFIGURADO)

# Status validos (para consulta; o monitor do painel tem os seus conjuntos)
ONLINE, OFFLINE, PING_ALTO = "ONLINE", "OFFLINE", "PING ALTO"
DESCONFIGURADO, ERRO_HD, ERRO_DT = "DESCONFIGURADO", "ERRO DE HD", "ERRO DE DATA/HORA"


def _com_hd_anterior(status, status_anterior):
    """OFFLINE/DESCONFIGURADO herdam o ERRO DE HD da rodada anterior
    (ERRO DE HD+OFFLINE / ERRO DE HD+DESCONFIGURADO)."""
    return f"ERRO DE HD+{status}" if "ERRO DE HD" in (status_anterior or "") else status


# ── 1. sem conexao na porta HTTP ─────────────────────────────────────────────
def status_sem_conexao(porta_http, porta_rtsp, dvr_na_porta80, rtsp_ok, status_anterior=""):
    """Porta HTTP nao respondeu (ja com o retry). dvr_na_porta80: a 80 respondeu
    E e o DVR; rtsp_ok: a porta RTSP respondeu. -> (status, detalhe_hd)"""
    if dvr_na_porta80:
        return (_com_hd_anterior(DESCONFIGURADO, status_anterior),
                f"porta {porta_http} sem resposta, DVR respondendo na {PORTA_FABRICA}")
    if rtsp_ok:
        return PING_ALTO, f"porta {porta_http} inacessivel, RTSP {porta_rtsp} ok"
    return (_com_hd_anterior(OFFLINE, status_anterior),
            f"sem resposta em porta {porta_http}, {PORTA_FABRICA} e RTSP")


# ── 2. porta abriu mas nenhuma senha autenticou ──────────────────────────────
def status_falha_auth(porta_http, dvr_identificado, status_anterior=""):
    """dvr_identificado: a assinatura da resposta e do DVR esperado (senha errada).
    Senao outro equipamento assumiu o IP -> OFFLINE. -> (status, detalhe_hd)"""
    if dvr_identificado:
        return PING_ALTO, f"porta {porta_http} ok, DVR identificado mas senha invalida"
    if "ERRO DE HD" in (status_anterior or ""):
        return "ERRO DE HD+OFFLINE", "outro equipamento no IP — DVR offline"
    return OFFLINE, "outro equipamento detectado no IP — DVR offline"


# ── 3. HD ────────────────────────────────────────────────────────────────────
def classificar_hd_isapi(hdds):
    """hdds: [{"nome", "status" (minusculo), "cap_mb"}] lidos do ContentMgmt/Storage.
    -> (erro_hd, detalhe_hd)"""
    com_erro, ok = [], []
    for h in hdds:
        if h["status"] not in ("ok", "normal", ""):
            com_erro.append(f"{h['nome']}({h['status']})")
        elif h["cap_mb"] == 0:
            com_erro.append(f"{h['nome']}(sem capacidade)")
        else:
            ok.append(h["nome"])
    if com_erro:
        return True, "HD com erro: " + ", ".join(com_erro)
    if not ok:
        return True, "nenhum HD detectado"
    return False, "ok (" + ", ".join(ok) + ")"


def classificar_hd_rpc2(devices, is_error, total_bytes):
    """devices: params.device do StorageDeviceManager.getDeviceInfos; is_error e
    total_bytes do workDirectory.getInfo (Partitions[].Remain nao serve).
    -> (erro_hd, detalhe_hd)"""
    com_erro, ok = [], []
    for dev in devices:
        nome  = dev.get("Name", "/dev/sda")
        state = (dev.get("State", "") or "").lower()          # campo certo: State
        parts = dev.get("Partitions") or []
        part_s = (parts[0].get("Status", "") if parts else "").lower()
        cap_b  = int(dev.get("Capacity", 0) or 0)
        ok_state = state in ("running", "ok", "normal", "") and \
                   part_s in ("lvavailable", "ok", "normal", "")
        if is_error:
            com_erro.append(f"{nome}(IsError)")
        elif not ok_state and state:
            com_erro.append(f"{nome}({state})")
        elif cap_b == 0 and total_bytes == 0:
            com_erro.append(f"{nome}(sem capacidade)")
        else:
            ok.append(nome)
    if com_erro:
        return True, "HD com erro: " + ", ".join(com_erro)
    if not ok:
        return True, "nenhum HD detectado"
    return False, "ok (" + ", ".join(ok) + ")"


# ── 4. data/hora ─────────────────────────────────────────────────────────────
def classificar_datahora(diff_segundos, diff_formatado, limite=LIMITE_DT_S):
    """-> (erro_dt, detalhe_datetime)"""
    if diff_segundos > limite:
        return True, f"diferenca de {diff_formatado} (limite: {limite // 60}min)"
    return False, f"ok (diff={diff_formatado})"


# ── 5. gravacao 3 dias ───────────────────────────────────────────────────────
def classificar_gravacao(dados_3d):
    """dados_3d: canais_desconfig / canais_intermitentes / canais_ping_alto.
    -> (erro_grav, consulta_falhou, detalhe). detalhe "" = ok."""
    desconfig = dados_3d.get("canais_desconfig", [])
    interm    = dados_3d.get("canais_intermitentes", [])
    ping_alto = dados_3d.get("canais_ping_alto", [])
    if desconfig:
        return True, False, "sem gravacao 3 dias: " + ", ".join(f"Cam {c}" for c in desconfig)
    if ping_alto and not interm:
        # busca falhou inteira: sem evidencia confirmada
        return False, True, "consulta falhou: " + ", ".join(f"Cam {c}" for c in ping_alto)
    if interm:
        return False, False, "intermitente: " + ", ".join(f"Cam {c}" for c in interm)
    return False, False, ""


# ── 6. status final do DVR que autenticou ────────────────────────────────────
def status_final(erro_hd, erro_dt, erro_grav):
    """consulta de gravacao que falhou NAO rebaixa: o DVR respondeu e autenticou,
    entao esta ONLINE (antes virava PING ALTO, que conta como offline, tira o DVR
    do diagnostico e da retencao). O aviso fica em detalhe_gravacao."""
    if erro_hd and erro_dt:
        return "ERRO DE HD+DATA/HORA"
    if erro_hd:
        return ERRO_HD
    if erro_dt:
        return ERRO_DT
    if erro_grav:
        return DESCONFIGURADO
    return ONLINE


# ── ONVIF (INPEX / Uniview) ──────────────────────────────────────────────────
def status_falha_auth_onvif(porta_http, gravador_identificado, erro="", status_anterior=""):
    """Credencial recusada no ONVIF: o gravador com senha errada (PING ALTO) ou
    nao ha servico ONVIF no IP (OFFLINE). -> (status, detalhe_hd)"""
    if gravador_identificado:
        return PING_ALTO, (f"porta {porta_http} ok, ONVIF identificado "
                           f"mas senha invalida ({erro})")
    if "ERRO DE HD" in (status_anterior or ""):
        return "ERRO DE HD+OFFLINE", "sem servico ONVIF no IP — gravador offline"
    return OFFLINE, "sem servico ONVIF no IP — gravador offline"


def gravacao_onvif_parada(consultou, total, gravando):
    """DESCONFIGURADO so quando NENHUM canal grava (RecordStatus agora). Canal
    isolado parado costuma ser camera sem configuracao, nao gravador quebrado."""
    return bool(consultou and total > 0 and gravando == 0)
