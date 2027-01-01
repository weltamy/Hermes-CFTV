# -*- coding: utf-8 -*-
"""
checar_config.py -- confere a configuracao de DVRs ISAPI (Hikvision/JFL) e RPC2 (Intelbras, em
checar_config_rpc2.py) contra um DVR GABARITO.
SO LEITURA: nada e escrito no DVR.

Itens: OSD e video (idioma, fonte, data/hora, dia da semana, nome do canal, PAL), gravacao
(streams principal/extra, agenda, modo, deteccao de movimento, sobrescrever HD) e rede/horario
(NTP, fuso, portas, DDNS, Hik-Connect).

Uso (de qualquer pasta; precisa do .env -> rodar no checkout principal):
  python ferramentas/checar_config.py <gabarito> <dvr> [<dvr> ...] [--sem-coletar]

  Coleta cada DVR em instance/config_dvrs/<codigo>/<item>.xml (usuario/senha/chaves mascarados)
  e lista as diferencas. --sem-coletar reaproveita o que ja esta na pasta.
  Ex.: python ferramentas/checar_config.py 101 "102 - A" 205
"""
import json
import os
import re
import sys

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _RAIZ)
os.chdir(_RAIZ)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(_RAIZ, ".env"))
except ImportError:
    pass

import checar_config_rpc2 as rpc2  # noqa: E402  (mesma pasta)
import hermes_config as _hc  # noqa: E402
from agente_exclusoes import canal_especial, excluido  # noqa: E402  (raiz; o que nao se altera sem permissao)

PASTA = os.path.join(_RAIZ, "instance", "config_dvrs")
SENSIVEIS = r"password|verificationCode|secretKey|key|passwd|pwd|encryptKey|userName|serverPassword"

ROTAS_GERAIS = {
    "deviceInfo": "/ISAPI/System/deviceInfo",
    "idioma": "/ISAPI/System/DeviceLanguage",
    "canais": "/ISAPI/System/Video/inputs/channels",
    "streams": "/ISAPI/Streaming/channels",
    "streams_caps": "/ISAPI/Streaming/channels/101/capabilities",   # faixa de bitrate aceita
    "movimento_caps": "/ISAPI/System/Video/inputs/channels/1/motionDetection/capabilities",
    "gravacao_tracks": "/ISAPI/ContentMgmt/record/tracks",
    "storage": "/ISAPI/ContentMgmt/Storage",
    "storage_ext": "/ISAPI/ContentMgmt/Storage/extension",
    "hora": "/ISAPI/System/time",
    "ntp": "/ISAPI/System/time/ntpServers",
    "rede": "/ISAPI/System/Network/interfaces",
    "portas": "/ISAPI/Security/adminAccesses",
    "ddns": "/ISAPI/System/Network/DDNS",
    "p2p_ezviz": "/ISAPI/System/Network/EZVIZ",
    "gatilhos": "/ISAPI/Event/triggers",   # acoes de video loss e excecoes (beep / center)
    "regiao": "/ISAPI/System/DeviceRegionParams?format=json",   # V4.8x: JSON {"region":"BR"}
}
ROTAS_POR_CANAL = {
    "overlays": "/ISAPI/System/Video/inputs/channels/{n}/overlays",
    "movimento": "/ISAPI/System/Video/inputs/channels/{n}/motionDetection",
    "videoloss": "/ISAPI/System/Video/inputs/channels/{n}/videoLoss",
}


# Nome do equipamento (deviceName): "<PREFIXO> - <codigo>"; codigo com letra: hifen vira espaco
# ("48 - A" -> "48 A"). Prefixo por cliente em hermes.toml ([checar_config] prefixo_por_cliente);
# cliente fora da lista: o nome do cliente. Ex.: { "CLIENTE A" = "CA" } -> 101 vira "CA - 101".
PREFIXO_POR_CLIENTE = {str(k).strip().upper(): str(v)
                       for k, v in (_hc.cfg("checar_config.prefixo_por_cliente") or {}).items()}


def nome_padrao(codigo: str, cliente: str) -> str:
    cli = (cliente or "").strip().upper()
    prefixo = PREFIXO_POR_CLIENTE.get(cli, cli)
    return f"{prefixo} - {' '.join(codigo.replace('-', ' ').split())}"


def _cliente(codigo: str) -> str:
    return _do_cadastro(codigo)[0]


def _do_cadastro(codigo: str) -> tuple[str, str]:
    """(cliente, nome da unidade) do cadastro."""
    import sqlite3
    con = sqlite3.connect(f"file:{os.path.join(_RAIZ, 'instance', 'dvrs.db')}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT cliente, nome_local FROM dvrs WHERE codigo = ?", (codigo,)).fetchone()
    finally:
        con.close()
    return (row[0] or "", row[1] or "") if row else ("", "")


def motivo_exclusao(codigo: str, nome_dvr: str | None) -> str | None:
    """Lista de exclusao pelo codigo, pelo nome gravado no DVR e pelo nome da unidade (o DVR de
    uma sede pode ter outro nome gravado: so o cadastro diz que e sede)."""
    return excluido(codigo, f"{nome_dvr or ''} | {_do_cadastro(codigo)[1]}")


# ----------------------------------------------------------------------------- coleta
def _pasta_dvr(codigo):
    return os.path.join(PASTA, codigo.replace(" ", ""))


def _mascarar(txt):
    return re.sub(rf"<({SENSIVEIS})>[^<]*</\1>", r"<\1>***</\1>", txt or "", flags=re.I)


def coletar(codigo):
    """Baixa as rotas do DVR para a pasta dele. Devolve mensagem de erro ou None."""
    from dvr_core.repo import carregar_dvr
    from dvr_core.isapi import _autenticar_url
    from dvr_core.http import _http
    from dvr_core.config import SERIE_ISAPI, SERIE_RPC2
    from dvr_tools import porta_http_dvr

    dvr = carregar_dvr(codigo)
    if not dvr:
        return "dvr nao encontrado"
    ip, porta = dvr["ip"], porta_http_dvr(dvr)
    if dvr["tipo"] in SERIE_RPC2:
        return rpc2.coletar(dvr, porta, _pasta_dvr(codigo))
    if dvr["tipo"] not in SERIE_ISAPI:
        return f"familia {dvr['tipo']} nao suportada (so ISAPI e RPC2)"
    base = f"http://{ip}:{porta}"
    auth, _ = _autenticar_url(ip, porta, base + "/ISAPI/System/deviceInfo",
                              dvr["usuario"], dvr["fila_senhas"], verbose=False)
    if not auth:
        return "autenticacao falhou"
    pasta = _pasta_dvr(codigo)
    os.makedirs(pasta, exist_ok=True)
    if rpc2.eh_rpc2(pasta):   # era Intelbras e foi trocado: a coleta velha faria o checador ler o aparelho antigo
        os.remove(os.path.join(pasta, "Encode.json"))
    sem_resposta = []

    def baixar_todas(rotas):
        for item, url in rotas.items():
            corpo, falhou = _baixar(_http, base + url, auth)
            if falhou:
                sem_resposta.append(item)
            with open(os.path.join(pasta, item + ".xml"), "w", encoding="utf-8") as f:
                f.write(corpo)

    baixar_todas(ROTAS_GERAIS)
    # Quantos canais: o que o DVR informa manda; o cadastro pode estar errado (122 - B: cadastro 4,
    # DVR de 8 -> canais 5-8 sem coleta viravam diferenca falsa, 17/12/2026).
    n_canais = len(re.findall(r"<VideoInputChannel[ >]", _ler(pasta, "canais"))) or int(dvr.get("canais") or 1)
    baixar_todas({f"{item}_{n}": url.format(n=n)
                  for n in range(1, n_canais + 1) for item, url in ROTAS_POR_CANAL.items()})
    return f"parcial, sem resposta em: {', '.join(sem_resposta)}" if sem_resposta else None


TENTATIVAS = 3


def _baixar(http, url, auth):
    """(corpo mascarado, falhou). 403/404 = o modelo nao tem a rota (vazio, nao e falha).
    Erro de rede, 5xx ou 200 vazio: tenta de novo -- o 4199 (gabarito) perdia leituras soltas
    e o arquivo vazio virava diferenca falsa (16/12/2026)."""
    for _ in range(TENTATIVAS):
        try:
            r = http.get(url, auth=auth, timeout=10)
        except Exception:
            continue
        if r.status_code in (403, 404):
            return "", False
        if r.status_code == 200 and r.text.strip():
            return _mascarar(r.text), False
    return "", True


# ----------------------------------------------------------------------------- leitura
def _ler(pasta, item):
    p = os.path.join(pasta, item + ".xml")
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8") as f:
        return re.sub(r' xmlns="[^"]*"', "", f.read())


def _regiao(texto):
    """DeviceRegionParams (JSON): "BR"; sem region mas resposta OK = "(nao definida)" (943 de fabrica);
    rota inexistente (firmware antigo) = (n/a)."""
    m = re.search(r'"region"\s*:\s*"([^"]*)"', texto or "")
    if m:
        return m.group(1)
    return "(nao definida)" if '"statusString"' in (texto or "") else rpc2.NA


def _v(xml, tag, padrao=None):
    m = re.search(rf"<{tag}(?:\s[^>]*)?>(.*?)</{tag}>", xml or "", re.S)
    return m.group(1).strip() if m else padrao


def _sub(xml, tag):
    m = re.search(rf"<{tag}[ >].*?</{tag}>", xml or "", re.S)
    return m.group(0) if m else ""


def _bloco(xml, tag, ident):
    for b in re.findall(rf"<{tag}[ >].*?</{tag}>", xml or "", re.S):
        if _v(b, "id") == str(ident):
            return b
    return ""


def _geral(pasta):
    # JFL (deviceInfo model "DHD-..."): varias configuracoes nao mudam pela interface web, como o
    # idioma -> nao cobrado (16/12/2026).
    jfl = _eh_jfl(pasta)
    sem_idioma = _modelo_firmware(pasta) in IDIOMA_FIXO
    idioma = _v(_ler(pasta, "idioma"), "language", "(sem rota)")
    # BrazilianPortuguese = Portuguese (17/12/2026): o firmware novo so muda o rotulo
    idioma = "Portuguese" if idioma in ("BrazilianPortuguese", "BrazilianPortugues") else idioma
    c = {"idioma": rpc2.NA if jfl or sem_idioma else idioma}
    hora, ntp = _ler(pasta, "hora"), _ler(pasta, "ntp")
    c["hora.modo"] = _v(hora, "timeMode")
    c["hora.fuso"] = _v(hora, "timeZone")
    # Tela de hora do V4.8x (18/12/2026): Regiao "Brasil" = DeviceRegionParams {"region":"BR"};
    # fuso "Manaus" = windowsZone "SA Western Standard Time". Firmware sem os campos: (n/a).
    c["hora.fuso_cidade"] = _v(hora, "windowsZone") or rpc2.NA
    c["regiao"] = _regiao(_ler(pasta, "regiao"))
    c["ntp.servidor"] = _v(ntp, "ipAddress") or _v(ntp, "hostName")
    c["ntp.porta"] = _v(ntp, "portNo")
    c["ntp.intervalo_min"] = _v(ntp, "synchronizeInterval")
    for b in re.findall(r"<AdminAccessProtocol[ >].*?</AdminAccessProtocol>", _ler(pasta, "portas"), re.S):
        ligada = "on" if _v(b, "enabled", "true") == "true" else "off"
        c[f"porta.{_v(b, 'protocol')}"] = f"{_v(b, 'portNo')} ({ligada})"
    c.setdefault("porta.WebSocket", rpc2.NA)   # V3.4 nao tem WebSocket
    c["ddns"] = _v(_ler(pasta, "ddns"), "enabled")
    c["p2p"] = _v(_ler(pasta, "p2p_ezviz"), "enabled")          # Hik-Connect
    c["hd.modo"] = _v(_ler(pasta, "storage"), "workMode")
    c["hd.sobrescrever"] = _v(_ler(pasta, "storage_ext"), "LoopEnable")
    for evento, acoes in _gatilhos(pasta).items():
        if evento[1] is None and evento[0] in _EXCECAO_ISAPI:   # excecao = gatilho sem canal
            tipo = _EXCECAO_ISAPI[evento[0]]
            c[f"excecao.{tipo}"] = rpc2.regra_excecao(tipo, acoes)
    return c


# eventType ISAPI -> chave comum (mesmas chaves do RPC2). Acao: beep = som, center = central.
_EXCECAO_ISAPI = {"diskerror": "hd_erro", "recordingfailure": "gravacao_falha", "diskfull": "disco_cheio",
                  "nicbroken": "rede_desconectada", "ipconflict": "ip_conflito", "illaccess": "acesso_ilegal",
                  "badvideo": "video_anormal", "resolutionmismatch": "resolucao_incompativel"}
_ACAO_ISAPI = {"beep": "som", "center": "central"}


def _gatilhos(pasta):
    """{(eventType, canal|None): {"som", "central", ...}} de /ISAPI/Event/triggers."""
    saida = {}
    for b in re.findall(r"<EventTrigger[ >].*?</EventTrigger>", _ler(pasta, "gatilhos"), re.S):
        tipo = _v(b, "eventType")
        if not tipo:
            continue
        canal = _v(b, "videoInputChannelID") or _v(b, "dynVideoInputChannelID")
        acoes = {_ACAO_ISAPI.get(m, m) for m in re.findall(r"<notificationMethod>([^<]*)<", b)}
        saida[(tipo, int(canal) if canal and canal.isdigit() else None)] = acoes
    return saida


def _agenda(track):
    if _v(track, "Enable") != "true":
        return "off"
    acoes = re.findall(r"<ScheduleAction>.*?<TimeOfDay>([\d:]+)</TimeOfDay>.*?<TimeOfDay>([\d:]+)</TimeOfDay>"
                       r".*?<Record>(\w+)</Record>.*?<ActionRecordingMode>(\w+)</ActionRecordingMode>",
                       track, re.S)
    dia_todo = bool(acoes) and all(a[0] == a[1] == "00:00:00" and a[2] == "true" for a in acoes)
    modos = "/".join(sorted({a[3] for a in acoes}))
    return f"ON {len(acoes)} blocos {'24h' if dia_todo else 'PARCIAL'} {modos}"


# Limitacoes de menu por modelo + firmware (conferidas na interface):
# IDIOMA_FIXO: sem opcao de trocar o idioma (o capabilities pode listar Portuguese mesmo assim) ->
#   idioma nao e cobrado (V4.30.201, V4.26.130 e V4.26.011 nem tem rota, mas ja vem em portugues;
#   iDS-7204HQHI-M1/FA V4.75.013 e de regiao asiatica, capabilities sem Portuguese).
#   Fora da lista de proposito: DS-7204HGHI-K1/CVBS V4.83.612 asiatico -> atualizar para V4.83.614 resolve.
# SEM_GRAV_MOVIMENTO: so gravacao continua e por evento -> AllEvent conta como MOTION.
#   Os JFL (DHD-*) inteiros ja entram nessa regra por _eh_jfl.
IDIOMA_FIXO = {("DS-7208HGHI-K1/CVBS", "V4.71.410"), ("DS-7216HGHI-K1/CVBS", "V4.30.100"),
               ("DS-7204HGHI-K1/CVBS", "V4.70.170"), ("DS-7204HGHI-K1/CVBS", "V4.30.201"),
               ("DS-7204HGHI-K1/CVBS", "V4.30.203"), ("DS-7208HGHI-K1/CVBS", "V4.70.170"),
               ("DS-7208HGHI-K1/CVBS", "V4.30.201"), ("iDS-7204HQHI-M1/S", "V4.26.130"),
               ("iDS-7208HGHI-M1/CVBS", "V4.71.411"), ("iDS-7204HQHI-M1/FA", "V4.75.013"),
               ("DS-7204HGHI-K1/CVBS", "V4.71.410"), ("iDS-7204HQHI-M1/S", "V4.26.011")}
SEM_GRAV_MOVIMENTO = {("DS-7216HGHI-K1/CVBS", "V4.30.100"), ("DS-7204HGHI-K1/CVBS", "V4.30.201"),
                      ("DS-7204HGHI-K1/CVBS", "V4.30.203"), ("DS-7208HGHI-K1/CVBS", "V4.30.201")}


# Firmware V3.x da a fonte do OSD como numero e o capabilities nao lista opcoes: "2" e o maior
# tamanho (conferido na tela de um JFL DHD-2108N V3.4.89) -> conta como 64*64.
FONTE_V3_MAIOR = "2"


def _fonte_osd(pasta, valor):
    firmware = _modelo_firmware(pasta)[1] or ""
    return "64*64" if firmware.upper().startswith("V3.") and valor == FONTE_V3_MAIOR else valor


def _modelo_firmware(pasta):
    """(model, 'V4.30.100') do deviceInfo, sem o build."""
    info = _ler(pasta, "deviceInfo")
    return _v(info, "model"), ((_v(info, "firmwareVersion") or "").split() or [None])[0]


def _eh_jfl(pasta):
    """JFL = deviceInfo model "DHD-..." (firmware Hikvision com limitacoes de menu)."""
    return (_v(_ler(pasta, "deviceInfo"), "model") or "").upper().startswith("DHD-")


def _sensib_0a100(pasta, valor):
    """Firmware V3.4 usa sensibilidade 0..5 (max do capabilities); converte para 0..100."""
    m = re.search(r'<sensitivityLevel[^>]*\bmax="(\d+)"', _ler(pasta, "movimento_caps"))
    if not (valor and valor.isdigit() and m) or int(m.group(1)) in (0, 100):
        return valor
    return str(round(int(valor) * 100 / int(m.group(1))))


def _opcoes_stream(pasta):
    """Codecs e fps (inteiros) que o stream 101 aceita, do capabilities. ([], []) se nao houver."""
    caps = _ler(pasta, "streams_caps")
    video = caps[caps.find("<Video>"):caps.find("</Video>")]
    cod = re.search(r'<videoCodecType[^>]*\bopt="([^"]*)"', video)
    fps = re.search(r'<maxFrameRate[^>]*\bopt="([^"]*)"', video)
    codecs = cod.group(1).split(",") if cod else []
    fps_opcoes = [int(f) // 100 for f in fps.group(1).split(",") if f.isdigit() and int(f) >= 100] if fps else []
    return codecs, fps_opcoes


def _bitrate_esperado_isapi(pasta, tipo):
    """1536 ou o mais proximo dentro da faixa min..max do capabilities do stream 101."""
    caps = _ler(pasta, "streams_caps")
    tag = "vbrUpperCap" if tipo == "VBR" else "constantBitRate"
    m = re.search(rf'<{tag}[^>]*\bmin="(\d+)"[^>]*\bmax="(\d+)"', caps)
    return rpc2.bitrate_esperado(int(m.group(1)), int(m.group(2))) if m else rpc2.bitrate_esperado()


def _posicao_isapi(overlays, bloco):
    """positionX/Y do overlay (tela normalizada, origem EMBAIXO) -> canto da tela. O ponto e o
    inicio do texto: 4199 data (16, 544) = sup-esq; nome (512, 64) = inf-dir."""
    x, y = _v(bloco, "positionX"), _v(bloco, "positionY")
    if not (x and y):
        return None
    largura = float(_v(overlays, "normalizedScreenWidth") or 704)
    altura = float(_v(overlays, "normalizedScreenHeight") or 576)
    return rpc2.quadrante(float(x), float(y), largura, altura, y_de_baixo=True)


def _movimento(canal, mv):
    """Deteccao desligada em canal SEM CAMERA e sem sinal nao e diferenca."""
    sem_camera = (_v(canal, "name") or "").strip().upper() == "SEM CAMERA"
    if sem_camera and "NO VIDEO" in (_v(canal, "resDesc") or "").upper():
        return rpc2.NA
    return _v(mv, "enabled")


def _canal(pasta, n, canais, streams, tracks):
    c = {}
    ov, mv = _ler(pasta, f"overlays_{n}"), _ler(pasta, f"movimento_{n}")
    canal = _bloco(canais, "VideoInputChannel", n)
    c["padrao_video"] = _v(canal, "videoFormat")
    sem_movimento = _eh_jfl(pasta) or _modelo_firmware(pasta) in SEM_GRAV_MOVIMENTO
    c["nome"] = rpc2.regra_nome_canal(_v(canal, "name"), n)
    perda = _ler(pasta, f"videoloss_{n}")
    c["videoloss"] = rpc2.regra_videoloss(
        _v(canal, "name"), _v(perda, "enabled") == "true",
        "central" in _gatilhos(pasta).get(("videoloss", n), set())) if perda else None
    c["osd.fonte"] = _fonte_osd(pasta, _v(ov, "fontSize"))
    c["osd.data"] = rpc2.ordem_data(_v(ov, "dateStyle"))      # so a ordem: DD MM YYYY
    c["osd.hora"] = _v(ov, "timeStyle")
    c["osd.dia_semana"] = _v(ov, "displayWeek")
    data_ov, nome_ov = _sub(ov, "DateTimeOverlay"), _sub(ov, "channelNameOverlay")
    c["osd.data_ligada"] = _v(data_ov, "enabled")
    c["osd.nome_ligado"] = _v(nome_ov, "enabled")
    c["osd.data_posicao"] = _posicao_isapi(ov, data_ov)
    c["osd.nome_posicao"] = _posicao_isapi(ov, nome_ov)
    c["movimento"] = _movimento(canal, mv)
    c["movimento.sensib"] = rpc2.regra_sensib(_sensib_0a100(pasta, _v(mv, "sensitivityLevel")))
    for sufixo, nome in (("01", "principal"), ("02", "extra")):
        s = _bloco(streams, "StreamingChannel", f"{n}{sufixo}")
        vid = _sub(s, "Video")
        c[f"{nome}.codec"] = _v(vid, "videoCodecType")
        c[f"{nome}.resolucao"] = rpc2.NA   # resolucao nao e cobrada (depende da camera / NTSC)
        tipo = _v(vid, "videoQualityControlType")
        # Com H.265+ (SmartCodec) a tela mostra "Max. Average Bitrate" = vbrAverageCap; o
        # vbrUpperCap (2284 no 4199) e so o teto de pico. Sem SmartCodec vale o vbrUpperCap.
        smart = _v(_sub(s, "SmartCodec"), "enabled") == "true"
        valor = (((smart and _v(vid, "vbrAverageCap")) or _v(vid, "vbrUpperCap")) if tipo == "VBR"
                 else _v(vid, "constantBitRate"))
        if nome == "principal":   # tipo vem do gabarito; o valor segue a regra fixa (1536)
            c[f"{nome}.tipo_taxa"] = rpc2.regra_tipo_taxa(tipo)
            c[f"{nome}.bitrate"] = rpc2.regra_bitrate(valor, _bitrate_esperado_isapi(pasta, tipo))
        else:
            c[f"{nome}.taxa"] = f"{tipo} {valor}"
        fps = _v(vid, "maxFrameRate")
        # maxFrameRate 0 = "Full Frame" (maximo do padrao de video)
        c[f"{nome}.fps"] = ("full" if fps == "0" else str(int(fps) // 100)) if fps and fps.isdigit() else fps
        if nome == "principal":   # regras fixas: 15 fps (ou o mais proximo) e o melhor codec do modelo
            codecs, fps_opcoes = _opcoes_stream(pasta)
            c[f"{nome}.fps"] = rpc2.regra_fps(c[f"{nome}.fps"], rpc2.fps_esperado(fps_opcoes))
            c[f"{nome}.codec"] = rpc2.regra_codec(c[f"{nome}.codec"], rpc2.codec_esperado(codecs))
        c[f"{nome}.h265plus"] = _v(_sub(s, "SmartCodec"), "enabled")
        if nome == "principal":   # audio do extra varia por canal no gabarito: nao compara
            # canal sem entrada de audio nao tem bloco <Audio>: conta como desligado
            c[f"{nome}.audio"] = _v(_sub(s, "Audio"), "enabled") or "false"
        c[f"grav_{nome}"] = _agenda(_bloco(tracks, "Track", f"{n}{sufixo}"))
        if sem_movimento:   # so continuo e evento: evento = movimento (16-17/12/2026)
            c[f"grav_{nome}"] = c[f"grav_{nome}"].replace("AllEvent", "MOTION")
    return c


def extrair(codigo):
    """{"geral": {...}, "canais": {n: {...}}} a partir da pasta coletada."""
    pasta = _pasta_dvr(codigo)
    if rpc2.eh_rpc2(pasta):
        return _marcar_canais_especiais(codigo, rpc2.extrair(pasta))
    canais = _ler(pasta, "canais")
    streams, tracks = _ler(pasta, "streams"), _ler(pasta, "gravacao_tracks")
    n_canais = len(re.findall(r"<VideoInputChannel[ >]", canais))
    por_canal = {n: _canal(pasta, n, canais, streams, tracks) for n in range(1, n_canais + 1)}
    sem_stream = _canais_sem_stream(streams, por_canal)
    return {**_marcar_canais_especiais(codigo, {
        "geral": _geral(pasta),
        "canais": {n: _sem_itens_de_video(c) if n in sem_stream else c for n, c in por_canal.items()}}),
        "sem_stream": sem_stream}


# Entrada que o DVR lista mas nao oferece: um JFL V4.30.202 mostra 8 entradas e so tem
# stream nas 4 primeiras; overlays/motionDetection das outras dao 403 -> tudo None = diferenca falsa.
# Nome, video loss e agenda de gravacao desses canais continuam cobrados.
_ITENS_DE_VIDEO = ("osd.", "movimento", "principal.", "extra.")


def _canais_sem_stream(streams: str, canais) -> list[int]:
    """Canais fora da lista de streams do DVR. Lista vazia (leitura falhou) nao isenta nenhum canal."""
    com_stream = {int(i) // 100 for i in re.findall(r"<StreamingChannel[^>]*>\s*<id>(\d+)</id>", streams)}
    return [n for n in canais if n not in com_stream] if com_stream else []


def _sem_itens_de_video(canal: dict) -> dict:
    return {k: rpc2.NA if k.startswith(_ITENS_DE_VIDEO) else v for k, v in canal.items()}


def _marcar_canais_especiais(codigo, dados):
    """Canal da lista de exclusao (ajuste tecnico): nome nao e cobrado; o motivo vai em "especiais"."""
    especiais = {}
    canais = {}
    for n, c in dados["canais"].items():
        motivo = canal_especial(codigo, n)
        if motivo:
            especiais[n] = motivo
            c = {**c, "nome": rpc2.NA}
        canais[n] = c
    return {**dados, "canais": canais, "especiais": especiais}


# ----------------------------------------------------------------------------- comparacao
REGRAS_FIXAS = {"nome", "principal.bitrate", "principal.fps", "principal.codec", "principal.tipo_taxa", "videoloss",
                "movimento.sensib", "principal.codec_ia", "osd.marca_dagua"}   # os 2 ultimos: so Intelbras (o gabarito nao tem)   # + todo "excecao.*" (geral)
# Itens livres (qualquer valor passa). SDK_OVER_TLS (8443): porta nova do V4.84, pode ficar ligada
# (16/12/2026).
# padrao_video (PAL/NTSC): o DVR segue a camera; so se altera se der erro na saida para a TV
# (16/12/2026).
NAO_COBRADOS = {"porta.SDK_OVER_TLS", "padrao_video"}
# Stream extra: nao e alterado (16/12/2026) -> nenhum item "extra.*" e cobrado. A agenda de
# gravacao do extra (grav_extra) continua.
NAO_COBRADOS_PREFIXO = ("extra.",)
def comparar(ref, alvo):
    """Lista (item, esperado, achado). Cada canal do alvo e comparado com o CANAL 1 do gabarito.
    Item sem equivalente na familia (rpc2.NA) fica de fora."""
    def difere(a, b):
        return a != b and rpc2.NA not in (a, b)

    def esperado_geral(k):   # excecoes sao regra fixa (padrao), nao vem do gabarito
        if k in NAO_COBRADOS:
            return rpc2.NA
        if k.startswith("excecao."):   # excecao que a familia nao tem = (n/a)
            return rpc2.PADRAO if k in alvo["geral"] else rpc2.NA
        return ref["geral"].get(k)

    difs = [(k, esperado_geral(k), alvo["geral"].get(k))
            for k in sorted(set(ref["geral"]) | set(alvo["geral"]))
            if difere(esperado_geral(k), alvo["geral"].get(k))]
    # Regras fixas (nome do canal, bitrate principal) valem acima do gabarito: esperado = "padrao"
    modelo = {k: (rpc2.NA if k in NAO_COBRADOS or k.startswith(NAO_COBRADOS_PREFIXO)
                  else rpc2.PADRAO if k in REGRAS_FIXAS else v)
              for k, v in ref["canais"].get(1, {}).items()}
    for n, cfg in alvo["canais"].items():
        esperado = lambda k: modelo.get(k, rpc2.PADRAO if k in REGRAS_FIXAS else None)  # noqa: E731
        difs += [(f"c{n}.{k}", esperado(k), cfg.get(k))
                 for k in sorted(set(modelo) | set(cfg)) if difere(esperado(k), cfg.get(k))]
    return difs


def _resumo(difs):
    """Agrupa a mesma diferenca repetida em varios canais: 'cN (canais 1,2,3)'."""
    grupos = {}
    for item, esperado, achado in difs:
        m = re.match(r"c(\d+)\.(.*)", item)
        chave = (f"cN.{m.group(2)}" if m else item, esperado, achado)
        grupos.setdefault(chave, []).append(m.group(1) if m else None)
    for (item, esperado, achado), canais in grupos.items():
        onde = f" (canais {','.join(canais)})" if canais[0] else ""
        marca = "ALR" if "ALERTA" in str(achado) else "DIF"   # alerta: so avisar, nunca alterar
        print(f"  {marca}  {item:<24} esperado={esperado!s:<24} achado={achado}{onde}")


def _nome_e_firmware(pasta):
    if rpc2.eh_rpc2(pasta):
        return rpc2.nome_e_firmware(pasta)
    info = _ler(pasta, "deviceInfo")
    return _v(info, "deviceName"), f"{_v(info, 'firmwareVersion')} {_v(info, 'firmwareReleasedDate')}"


ORIGEM_LOG = "agente"
OBS_LOG = "Checador de configuracao: lido do DVR"

# ----------------------------------------------------------------------------- cadastro x DVR
# O relatorio de equipamentos (dvrs.modelo + dvr_diagnostico_struct firmware/build_fw/serial) pode estar
# velho: o diagnostico roda 1x por dia e so le o firmware na 1a vez, e o DVR pode ter sido trocado (outro
# firmware, outro modelo, ate outra marca). Antes de mudar qualquer configuracao vale o que o DVR responde
# NA HORA; a divergencia ja corrige o cadastro (18/12/2026).
def equipamento_ao_vivo(pasta):
    """{"modelo", "firmware", "build_fw", "serial"} lidos da coleta que acabou de rodar (serial None no
    Intelbras: a coleta RPC2 nao le o serial)."""
    if rpc2.eh_rpc2(pasta):
        def _json(nome):
            p = os.path.join(pasta, f"magicBox.{nome}.json")
            if not os.path.exists(p):
                return {}
            with open(p, encoding="utf-8") as f:
                return json.load(f).get("params") or {}
        versao = _json("getSoftwareVersion").get("version") or {}
        return {"modelo": (_json("getDeviceType").get("type") or "").replace(" ", "") or None,
                "firmware": versao.get("Version"), "build_fw": str(versao.get("BuildDate") or "")[:10] or None,
                "serial": None}
    info = _ler(pasta, "deviceInfo")
    return {"modelo": _v(info, "model"), "firmware": _v(info, "firmwareVersion"),
            "build_fw": _v(info, "firmwareReleasedDate"), "serial": _v(info, "serialNumber")}


def conferir_cadastro(codigo, pasta, banco=None):
    """Compara modelo/firmware/build/serial do DVR com o cadastro e atualiza o que divergir.
    Cada campo gravado aparece em /logs-aprendizado com origem "agente".
    Devolve a lista de (campo, cadastro, dvr) que mudou. Campo que o DVR nao informou nao e mexido."""
    import sqlite3
    from app.utils import registrar_log_aprendizado
    vivo = equipamento_ao_vivo(pasta)
    con = sqlite3.connect(banco or os.path.join(_RAIZ, "instance", "dvrs.db"), timeout=15)
    try:
        linha = con.execute("""SELECT d.id, d.modelo, d.modelo_detectado, s.firmware, s.build_fw, s.serial,
                                      s.dvr_id IS NOT NULL
                               FROM dvrs d LEFT JOIN dvr_diagnostico_struct s ON s.dvr_id = d.id
                               WHERE d.codigo = ?""", (codigo,)).fetchone()
        if not linha:
            return [("cadastro", "nao encontrado", codigo)]
        dvr_id, modelo, modelo_det, fw, build, serial, tem_diag = linha
        mudou = []
        if vivo["modelo"] and vivo["modelo"] != modelo:
            mudou.append(("modelo", modelo, vivo["modelo"]))
        if vivo["modelo"] and vivo["modelo"] != modelo_det:
            mudou.append(("modelo_detectado", modelo_det, vivo["modelo"]))
        diag = [(c, atual, vivo[c]) for c, atual in (("firmware", fw), ("build_fw", build), ("serial", serial))
                if vivo[c] and vivo[c] != atual]
        if diag and not tem_diag:
            mudou.append(("diagnostico", "sem linha ainda", "firmware nao gravado (o diagnostico cria)"))
            diag = []
        mudou += diag
        campos_dvr = [(c, novo) for c, _, novo in mudou if c in ("modelo", "modelo_detectado")]
        if campos_dvr:
            con.execute(f"UPDATE dvrs SET {', '.join(c + ' = ?' for c, _ in campos_dvr)} WHERE id = ?",
                        [n for _, n in campos_dvr] + [dvr_id])
        if diag:
            con.execute(f"UPDATE dvr_diagnostico_struct SET {', '.join(c + ' = ?' for c, _, _ in diag)} "
                        f"WHERE dvr_id = ?", [n for _, _, n in diag] + [dvr_id])
        for campo, antes, novo in mudou:   # so o que foi gravado; "diagnostico" e aviso
            if campo != "diagnostico":
                registrar_log_aprendizado(con, dvr_id, codigo, campo, antes, novo, ORIGEM_LOG, OBS_LOG)
        con.commit()
        return mudou
    finally:
        con.close()


def _mostrar_cadastro(codigo, mudou):
    if not mudou:
        print(f"cadastro {codigo}: modelo e firmware conferem com o DVR")
        return
    troca = any(c == "serial" for c, _, _ in mudou)
    aviso = "  (SERIAL MUDOU: DVR trocado)" if troca else ""
    print(f"cadastro {codigo}: ATUALIZADO pelo DVR{aviso}")
    for campo, antes, depois in mudou:
        print(f"  {campo:<17} {antes!s:<34} -> {depois}")


def main(argv):
    coleta = "--sem-coletar" not in argv
    codigos = [a for a in argv if not a.startswith("--")]
    if len(codigos) < 2:
        print(__doc__)
        return 1
    falhou = set()   # coleta sem dados (ex. autenticacao): nao compara -- dados velhos/vazios = diferenca falsa
    for codigo in codigos if coleta else []:
        erro = coletar(codigo)
        print(f"coleta {codigo}: {erro or 'ok'}")
        if erro and not erro.startswith("parcial"):
            falhou.add(codigo)
            if erro == "autenticacao falhou":
                print(f"  (DVR trocado por outra marca? sondar: python sondar_dvr.py <ip> -u <usuario> -s <senha>)")
            continue
        _mostrar_cadastro(codigo, conferir_cadastro(codigo, _pasta_dvr(codigo)))
    if codigos[0] in falhou:
        print(f"gabarito {codigos[0]} sem coleta: nada comparado")
        return 1
    ref = extrair(codigos[0])
    if not ref["canais"]:
        print(f"gabarito {codigos[0]} sem dados coletados")
        return 1
    for codigo in codigos[1:]:
        if codigo in falhou:
            print(f"\n=== {codigo}: coleta falhou -- nao comparado")
            continue
        alvo = extrair(codigo)
        difs = comparar(ref, alvo)
        exc = motivo_exclusao(codigo, _nome_e_firmware(_pasta_dvr(codigo))[0])
        aviso = "  [EXCLUIDO: so informar, nao alterar sem permissao]" if exc else ""
        print(f"\n=== {codigo} ({len(alvo['canais'])} canais) x gabarito {codigos[0]}: {len(difs)} diferenca(s){aviso}")
        _resumo(difs)
        for n, motivo in sorted(alvo.get("especiais", {}).items()):
            print(f"  EXC  canal {n}: {motivo}")
        if alvo.get("sem_stream"):
            print(f"  INF  canais {','.join(map(str, alvo['sem_stream']))}: o DVR nao tem stream neles "
                  "(video, OSD e movimento nao cobrados)")
    print("\n--- nome do equipamento (regra propria, nao vem do gabarito)")
    for codigo in (c for c in codigos if c not in falhou):
        atual, firmware = _nome_e_firmware(_pasta_dvr(codigo))
        esperado = nome_padrao(codigo, _cliente(codigo))
        motivo = motivo_exclusao(codigo, atual)
        if motivo:   # lista de exclusao: so informa, nunca cobra nem sugere renomear
            print(f"  EXC  {codigo:<10} atual={atual!s:<22} (nao alterar sem permissao: {motivo})")
            continue
        marca = "ok " if atual == esperado else "DIF"
        print(f"  {marca}  {codigo:<10} atual={atual!s:<22} esperado={esperado}  | firmware {firmware}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
