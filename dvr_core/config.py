# -*- coding: utf-8 -*-
"""Constantes de acesso aos DVRs, familias de protocolo e porta HTTP por
equipamento. Porta, NTP e fuso vem da configuracao da instalacao
(hermes_config: hermes.toml, secao [dvr])."""
import hermes_config as _hc

HTTP_TIMEOUT  = 8
# Conexao separada da leitura: se o TCP nao conecta em ~4 s (SYN + 2 retransmissoes)
# nao conecta em 8. DVR offline custava 8 s por porta testada; agora ~4 s.
HTTP_CONECTA  = 4
REQ_TIMEOUT   = (HTTP_CONECTA, HTTP_TIMEOUT)   # (conexao, leitura) para requests
# Busca de gravacao ISAPI (ContentMgmt/search): DVR antigo com HD cheio leva 2-7 s
# na janela de HOJE e passa de 8 s logo apos outras buscas (482, 29/10: testar com
# 4 ReadTimeout seguidos). Leitura mais longa SO nessa chamada; conexao igual.
BUSCA_GRAV_TIMEOUT = (HTTP_CONECTA, 15)
NTP_SERVIDOR  = str(_hc.cfg("dvr.ntp_servidor"))
NTP_INTERVALO = int(_hc.cfg("dvr.ntp_intervalo_min"))   # minutos
TZ_ISAPI      = _hc.fuso_isapi()   # ex.: "CST+4:00:00" = UTC-4 (formato ISAPI Hikvision)
# Intelbras/Dahua (RPC2): indice da lista de fusos do firmware (24 = UTC-04:00,
# 0 = UTC+00:00) e o nome gravado em TimeZoneDesc. Ver hermes_config.fuso_rpc2().
TZ_RPC2, TZ_RPC2_DESC, TZ_RPC2_DESCS_ACEITAS = _hc.fuso_rpc2()
SEP           = "─" * 62

# Familias de protocolo: vem do registro de marcas (dvr_core/marcas.py). Marca
# nova de uma familia ja suportada entra pelo [marcas.<chave>] do hermes.toml.
from . import marcas as _marcas
SERIE_ISAPI = _marcas.de_familia("isapi")   # Hikvision, JFL
SERIE_RPC2  = _marcas.de_familia("rpc2")    # Intelbras
SERIE_ONVIF = _marcas.de_familia("onvif")   # INPEX IPX-NVR* (OEM Uniview) — sem API propria

# ── Equipamentos SEM armazenamento local ─────────────────────────────────────
# Camera IP speed dome (ex.: DS-2DE4225IW-DE): fala ISAPI igual a um DVR e abre
# stream, mas nao tem HD nem cartao. O /ISAPI/ContentMgmt/Storage responde 200
# com <hddList size="8"></hddList> VAZIO -> a checagem de HD concluia "nenhum HD
# detectado" e o equipamento vivia em ERRO DE HD. Para esses tipos, HD e
# gravacao 3 dias sao PULADOS (ficam "n/d").
TIPOS_SEM_ARMAZENAMENTO   = ("speed_dome",)
MODELOS_SPEED_DOME        = ("DS-2DE", "DS-2DF", "DS-2SE", "DS-2AE",
                             "DS-2DY", "DS-2TD", "DS-2PT")


def e_speed_dome(modelo="", tipo_equipamento="") -> bool:
    """
    Campo explicito manda; se vier vazio, autodetecta pelo prefixo do modelo.
    Espelha utils.normalizar_tipo_equipamento (painel) para o lado CLI/scripts.
    """
    te = str(tipo_equipamento or "").strip().lower()
    if te:
        return te in TIPOS_SEM_ARMAZENAMENTO
    return str(modelo or "").strip().upper().startswith(MODELOS_SPEED_DOME)

# Porta HTTP: dvr.porta_http_padrao no hermes.toml. Excecao de porta, quando
# houver, e por TIPO DE EQUIPAMENTO (ex.: speed_dome), nao por marca:
# dvr.porta_http_por_tipo_equip = { speed_dome = 80 }.
PORTA_HTTP_PADRAO         = int(_hc.cfg("dvr.porta_http_padrao"))
# Porta de fabrica: equipamento que responde nela e nao na padrao perdeu a
# configuracao (DESCONFIGURADO). Sem efeito quando igual a padrao.
PORTA_FABRICA             = int(_hc.cfg("dvr.porta_fabrica"))
PORTA_HTTP_POR_TIPO_EQUIP = {str(k).lower(): int(v) for k, v in
                             (_hc.cfg("dvr.porta_http_por_tipo_equip") or {}).items()}
PORTA_HTTP_POR_TIPO       = {}    # nenhuma marca exige porta propria hoje


def porta_http_de(tipo, padrao=None, tipo_equipamento="") -> int:
    """
    Porta HTTP correta para o equipamento.
    tipo_equipamento ("dvr" | "speed_dome") manda; a marca e o fallback.
    """
    if padrao is None:
        padrao = PORTA_HTTP_PADRAO
    te = str(tipo_equipamento or "").strip().lower()
    if te in PORTA_HTTP_POR_TIPO_EQUIP:
        return PORTA_HTTP_POR_TIPO_EQUIP[te]
    return PORTA_HTTP_POR_TIPO.get((tipo or "").lower(), padrao)



def porta_http_dvr(dvr, padrao=PORTA_HTTP_PADRAO) -> int:
    """
    Porta HTTP efetiva de UM equipamento (dict de carregar_dvr).
    O campo "Porta HTTP" do cadastro manda quando foi alterado (!= padrao);
    no padrao vale a regra geral (porta recebida + porta_http_de).
    """
    if not dvr:
        return padrao
    try:
        p = int(dvr.get("http_port") or 0)
    except (TypeError, ValueError):
        p = 0
    if p and p != PORTA_HTTP_PADRAO and 1 <= p <= 65535:
        return p
    return porta_http_de(dvr.get("tipo", ""), padrao, dvr.get("tipo_equipamento", ""))
