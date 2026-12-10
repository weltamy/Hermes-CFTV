# -*- coding: utf-8 -*-
"""Constantes de acesso aos DVRs, familias de protocolo e porta HTTP por
equipamento (ver CLAUDE.md, regra 1: 8080; excecao por tipo_equipamento)."""

HTTP_TIMEOUT  = 8
# Conexao separada da leitura: se o TCP nao conecta em ~4 s (SYN + 2 retransmissoes)
# nao conecta em 8. DVR offline custava 8 s por porta testada; agora ~4 s.
HTTP_CONECTA  = 4
REQ_TIMEOUT   = (HTTP_CONECTA, HTTP_TIMEOUT)   # (conexao, leitura) para requests
# Busca de gravacao ISAPI (ContentMgmt/search): DVR antigo com HD cheio leva 2-7 s
# na janela de HOJE e passa de 8 s logo apos outras buscas (482, 29/10: testar com
# 4 ReadTimeout seguidos). Leitura mais longa SO nessa chamada; conexao igual.
BUSCA_GRAV_TIMEOUT = (HTTP_CONECTA, 15)
NTP_SERVIDOR  = "216.239.35.0"
NTP_INTERVALO = 6        # minutos
TZ_ISAPI      = "CST+4:00:00"   # Manaus UTC-4 (formato ISAPI Hikvision)
SEP           = "─" * 62

SERIE_ISAPI = ("hikvision", "jfl")
SERIE_RPC2  = ("intelbras",)
SERIE_ONVIF = ("inpex",)          # INPEX IPX-NVR* (OEM Uniview) — sem API propria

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

# Porta HTTP. A convencao geral do Hermes e 8080 (ver CLAUDE.md nº1).
#
# HISTORICO (nao refazer): houve aqui um {"inpex": 80}, porque o primeiro
# IPX-NVR3008DP so atendia na 80. Os INPEX foram padronizados na 8080 em
# out/2026 e o ONVIF e o LAPI acompanharam a troca, entao esse mapa por MARCA
# deixou de existir — mante-lo faria toda a frota INPEX aparecer OFFLINE.
#
# Quem realmente foge da 8080 e a camera speed dome, e isso e caracteristica do
# TIPO DE EQUIPAMENTO, nao da marca. Por isso a chave e tipo_equipamento.
# A speed dome da rede atende na 80. NAO foi ativada aqui de proposito: nao ha
# evidencia de que ela esteja sendo monitorada errado hoje, e mudar a porta no
# caminho quente do monitor sem confirmar quebraria o que ja funciona.
# Para ativar, quando confirmado:  {"speed_dome": 80}
PORTA_HTTP_POR_TIPO_EQUIP = {}
PORTA_HTTP_POR_TIPO       = {}    # nenhuma marca exige porta propria hoje


def porta_http_de(tipo, padrao=8080, tipo_equipamento="") -> int:
    """
    Porta HTTP correta para o equipamento.
    tipo_equipamento ("dvr" | "speed_dome") manda; a marca e o fallback.
    """
    te = str(tipo_equipamento or "").strip().lower()
    if te in PORTA_HTTP_POR_TIPO_EQUIP:
        return PORTA_HTTP_POR_TIPO_EQUIP[te]
    return PORTA_HTTP_POR_TIPO.get((tipo or "").lower(), padrao)


PORTA_HTTP_PADRAO = 8080


def porta_http_dvr(dvr, padrao=PORTA_HTTP_PADRAO) -> int:
    """
    Porta HTTP efetiva de UM equipamento (dict de carregar_dvr).
    O campo "Porta HTTP" do cadastro manda quando foi alterado (!= 8080);
    no padrao 8080 vale a regra geral (porta recebida + porta_http_de).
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
