# -*- coding: utf-8 -*-
"""
checar_config_rpc2.py -- parte Intelbras/Dahua (RPC2) do ferramentas/checar_config.py.
SO LEITURA. Coleta `configManager.getConfig` em <pasta>/<Nome>.json (mascarado) e traduz para os
MESMOS itens do ISAPI, para comparar com o gabarito Hikvision. Mapeamento validado no 163 - A
(MHDX 3004-C, 4.001.00IB000.0.R) em 14/12/2026.
"""
import json
import os
import re

CONFIGS = ["General", "Locales", "Language", "VideoWidget", "ChannelTitle", "Encode", "Record", "RecordMode",
           "MotionDetect", "NTP", "Web", "RTSP", "DDNS", "T2UServer", "VideoStandard",
           "LossDetect", "StorageFailure", "StorageNotExist", "StorageLowSpace", "NetAbort", "IPConflict",
           "AICoding"]   # AICoding = "Codec de inteligencia" da tela de Codificacao (1 Enable por canal)
METODOS = ["magicBox.getSoftwareVersion", "magicBox.getDeviceType"]

# Campo sem equivalente na familia: nao entra na comparacao (ver comparar() no checar_config.py)
NA = "(n/a)"
_SENSIVEL = re.compile(r"pass|pwd|user|key|secret|uuid", re.I)
_IDIOMA = {"Portugal": "Portuguese", "Portuguese": "Portuguese", "English": "English"}
# TimeZoneDesc do Dahua -> mesmo texto do Hikvision (offset invertido: CST+4 = UTC-4)
_FUSO = {"Georgetown": "CST+4:00:00", "Manaus": "CST+4:00:00", "La Paz": "CST+4:00:00",
         "Brasilia": "CST+3:00:00"}
# TimeSection: "<mascara> HH:MM:SS-HH:MM:SS"; bit 1 = regular, 2 = movimento, 4 = alarme
_MODO_BIT = ((1, "CMR"), (2, "MOTION"), (4, "ALARM"))


# ---------------------------------------------------------------- regras comuns (ISAPI e RPC2)
# Padrao da instalacao (14/12/2026): data "internacional" = ordem DIA MES ANO (separador nao importa;
# Hikvision vem de fabrica no padrao EUA MM-DD-YYYY); data/hora no canto SUPERIOR ESQUERDO e nome
# do canal no canto INFERIOR DIREITO (Intelbras vem diferente de fabrica); fonte 64x64 (so Hikvision).
def ordem_data(formato: str | None) -> str | None:
    """'DD-MM-YYYY' / 'dd/MM/yyyy' -> 'DD MM YYYY'; 'MM-DD-YYYY' -> 'MM DD YYYY'."""
    if not formato:
        return None
    partes = re.findall(r"[DMY]+", formato.upper())
    return " ".join(partes) or formato


# Regras fixas: valem ACIMA do gabarito (o checador compara com PADRAO, nao com o DVR gabarito).
PADRAO = "padrao"
BITRATE_PADRAO = 1536          # kbps do stream principal (14/12/2026), ou o mais proximo aceito


def bitrate_esperado(minimo: int | None = None, maximo: int | None = None) -> int:
    """1536, ou o limite mais proximo quando o DVR nao aceita 1536 (Hik: faixa min..max)."""
    alvo = BITRATE_PADRAO
    if maximo is not None:
        alvo = min(alvo, maximo)
    if minimo is not None:
        alvo = max(alvo, minimo)
    return alvo


def regra_bitrate(atual, esperado: int) -> str:
    try:
        ok = int(atual) == esperado
    except (TypeError, ValueError):
        ok = False
    return PADRAO if ok else f"{atual} (padrao {esperado})"


# Stream principal (16/12/2026, vale para Hikvision e JFL): o que importa e taxa de
# quadros 15 fps (ou a mais proxima que o modelo aceitar), bitrate 1536 e codificacao H.265 se o
# modelo tiver, senao H.264. Resolucao NAO e cobrada (depende da camera / NTSC).
FPS_PADRAO = 15


def fps_esperado(opcoes: list[int] | None = None) -> int:
    """15, ou o valor aceito mais proximo (empate: o menor). opcoes em fps inteiros (0 = full fora)."""
    validas = [o for o in (opcoes or []) if o > 0]
    if not validas or FPS_PADRAO in validas:
        return FPS_PADRAO
    return min(validas, key=lambda o: (abs(o - FPS_PADRAO), o))


def regra_fps(atual, esperado: int) -> str:
    return PADRAO if str(atual) == str(esperado) else f"{atual} (padrao {esperado})"


def codec_esperado(opcoes: list[str] | None = None) -> str:
    """H.265 se o modelo tiver (ou se nao da para saber), senao H.264."""
    return "H.265" if not opcoes or "H.265" in opcoes else "H.264"


def regra_codec(atual, esperado: str) -> str:
    return PADRAO if atual == esperado else f"{atual} (padrao {esperado})"


def regra_tipo_taxa(atual, esperado: str = "VBR") -> str:
    """Hikvision: VBR (16/12/2026: taxa variavel ate 1536 economiza HD).
    Intelbras: CBR (18/12/2026: com o codec de inteligencia o DVR nao oferece VBR)."""
    return PADRAO if (atual or "").upper() == esperado else f"{atual} (padrao {esperado})"


def regra_codec_ia(tabela_ai, i: int) -> str:
    """Intelbras: "Codec de inteligencia" ligado em todo canal com Encode (18/12/2026).
    Modelo sem a config AICoding: (n/a)."""
    if not isinstance(tabela_ai, list):
        return NA
    item = tabela_ai[i] if i < len(tabela_ai) else None
    return PADRAO if (item or {}).get("Enable") else "desligado (padrao ligado)"


def regra_nome_canal(nome: str | None, n: int) -> str:
    """Padrao: 'Camera NN' (2 digitos) ou 'SEM CAMERA'."""
    if (nome or "").strip() in (f"Camera {n:02d}", "SEM CAMERA"):
        return PADRAO
    return f"'{nome}' (padrao 'Camera {n:02d}' ou 'SEM CAMERA')"


# Video loss e excecoes (15/12/2026). Acoes consideradas: "som" (beep/buzzer) e "central"
# (notificar central de vigilancia). Outras acoes (e-mail, log, gravar) nao sao cobradas.
#  - Canal com camera (operante ou nao, nome != SEM CAMERA): video loss LIGADO + notificar central.
#  - Canal "SEM CAMERA": video loss DESLIGADO.
#  - Excecoes: erro de HD = som + central; falha de gravacao/captura = so central; as demais sem
#    som e sem central.
EXCECAO_PADRAO = {"hd_erro": {"som", "central"}, "hd_ausente": {"som", "central"},
                  "gravacao_falha": {"central"}}


# Sensibilidade do movimento (16/12/2026): padrao 100%, mas pode ser reduzida de proposito
# (camera com muito movimento ou interferencia gravando quase continuo). So VERIFICA, nunca altera:
# 50..100 passa; abaixo de 50 gera ALERTA.
SENSIB_MINIMA = 50


def regra_sensib(valor) -> str | None:
    if valor is None or valor == NA:
        return valor
    try:
        n = int(valor)
    except (TypeError, ValueError):
        return str(valor)
    return PADRAO if n >= SENSIB_MINIMA else f"{n} (ALERTA: abaixo de {SENSIB_MINIMA}%)"


def regra_videoloss(nome_canal: str | None, ligado: bool | None, central: bool | None) -> str:
    """central=None: a familia nao tem "notificar central" (Intelbras) -> so confere ligado/desligado."""
    sem_camera = (nome_canal or "").strip().upper() == "SEM CAMERA"
    if sem_camera:   # SEM CAMERA: video loss desligado E sem notificar central
        if not ligado and not central:
            return PADRAO
        achado = "+".join(x for x, v in (("ligado", ligado), ("central", central)) if v)
        return f"{achado} (padrao: desligado e sem central, canal SEM CAMERA)"
    if central is None:
        return PADRAO if ligado else "desligado (padrao: ligado)"
    if ligado and central:
        return PADRAO
    estado = "desligado" if not ligado else "ligado sem notificar central"
    return f"{estado} (padrao: ligado + notificar central)"


def regra_excecao(tipo: str, acoes: set, tem_central: bool = True) -> str:
    """tem_central=False (Intelbras: nao existe "notificar central") -> so confere o som."""
    consideradas = {"som", "central"} if tem_central else {"som"}
    acoes = set(acoes) & consideradas
    esperado = EXCECAO_PADRAO.get(tipo, set()) & consideradas
    if acoes == esperado:
        return PADRAO
    fmt = lambda s: "+".join(sorted(s)) or "nenhuma"  # noqa: E731
    return f"{fmt(acoes)} (padrao {fmt(esperado)})"


def quadrante(x: float, y: float, largura: float, altura: float, y_de_baixo: bool) -> str:
    """Canto da tela de um ponto (centro do texto). y_de_baixo: origem embaixo (Hikvision)."""
    em_cima = (y > altura / 2) if y_de_baixo else (y < altura / 2)
    return f"{'sup' if em_cima else 'inf'}-{'esq' if x < largura / 2 else 'dir'}"


def _mascarar(obj):
    if isinstance(obj, dict):
        return {k: ("***" if _SENSIVEL.search(k) and isinstance(v, (str, int)) else _mascarar(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mascarar(x) for x in obj]
    return obj


def coletar(dvr: dict, porta: int, pasta: str) -> str | None:
    """Baixa as configs RPC2. Devolve mensagem de erro ou None."""
    from dvr_core.http import _http
    from dvr_core.rpc2 import _rpc2_login, _rpc2_logout

    ip = dvr["ip"]
    sid = None
    for senha in dvr["fila_senhas"]:
        sid, _ = _rpc2_login(ip, porta, dvr["usuario"], senha, verbose=False)
        if sid:
            break
    if not sid:
        return "login RPC2 falhou"
    os.makedirs(pasta, exist_ok=True)
    chamadas = ([("configManager.getConfig", {"name": n}, n) for n in CONFIGS]
                + [(m, None, m) for m in METODOS])
    try:
        # POST direto: o _rpc2_call memoriza ChannelTitle e nao serve para leitura em lote
        for i, (metodo, params, nome) in enumerate(chamadas):
            try:
                r = _http.post(f"http://{ip}:{porta}/RPC2",
                               json={"method": metodo, "params": params, "id": 200 + i, "session": sid},
                               headers={"Content-Type": "application/json"}, timeout=10)
                dados = r.json() if r.ok else {}
            except Exception:
                dados = {}
            with open(os.path.join(pasta, nome + ".json"), "w", encoding="utf-8") as f:
                json.dump(_mascarar(dados), f, ensure_ascii=False)
    finally:
        _rpc2_logout(ip, porta, sid)
    return None


def _tabela(pasta: str, nome: str):
    p = os.path.join(pasta, nome + ".json")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        dados = json.load(f)
    if not dados.get("result"):
        return None
    params = dados.get("params") or {}
    return params.get("table", params)


def _txt(valor) -> str | None:
    if valor is None:
        return None
    return str(valor).lower() if isinstance(valor, bool) else str(valor)


_DIA_INTEIRO = (" 00:00:00-24:00:00", " 00:00:00-23:59:59")


def _agenda(modo: dict | None, record: dict | None) -> str:
    m = (modo or {}).get("Mode")
    if m == 2 or record is None:
        return "off"
    if m == 1:
        return "ON manual (sempre grava)"
    dias = (record.get("TimeSection") or [])[:7]          # a 8a linha e o feriado
    modos, dia_todo = set(), bool(dias)
    for secoes in dias:
        ativas = [s for s in secoes if not s.startswith("0 ")]
        # dia inteiro: MHDX 3004-C grava 24:00:00, iMHDX3108 grava 23:59:59 (1025 - H, 18/12/2026)
        dia_todo = dia_todo and any(s.endswith(_DIA_INTEIRO) for s in ativas)
        for s in ativas:
            mascara = int(s.split(" ", 1)[0])
            modos.update(nome for bit, nome in _MODO_BIT if mascara & bit)
    return f"ON {len(dias)} blocos {'24h' if dia_todo else 'PARCIAL'} {'/'.join(sorted(modos))}"


def _stream(fmt: dict | None, principal: bool) -> dict:
    vid = (fmt or {}).get("Video") or {}
    c = {
        "codec": vid.get("Compression"),
        "resolucao": NA,                    # resolucao nao e cobrada (16/12)
        "fps": _txt(vid.get("FPS")),
        "h265plus": NA,                     # sem campo equivalente no Encode
    }
    if principal:   # regras fixas do principal: codec, fps e bitrate (Intelbras nao informa opcoes)
        c["codec"] = regra_codec(c["codec"], codec_esperado())
        c["fps"] = regra_fps(c["fps"], fps_esperado())
        c["tipo_taxa"] = regra_tipo_taxa(vid.get("BitRateControl"), "CBR")
        c["bitrate"] = regra_bitrate(vid.get("BitRate"), bitrate_esperado())
    else:
        c["taxa"] = f"{vid.get('BitRateControl')} {vid.get('BitRate')}"
    return c


def _porta(cfg: dict) -> str | None:
    if not cfg:
        return None
    return f"{cfg.get('Port')} ({'on' if cfg.get('Enable', True) else 'off'})"


def _geral(pasta: str) -> dict:
    ntp = _tabela(pasta, "NTP") or {}
    idioma = _tabela(pasta, "Language")
    return {
        "idioma": _IDIOMA.get(idioma, idioma or "(sem rota)"),
        "hora.modo": "NTP" if ntp.get("Enable") else "manual",
        "hora.fuso": _FUSO.get(ntp.get("TimeZoneDesc"), ntp.get("TimeZoneDesc")),
        "hora.fuso_cidade": NA, "regiao": NA,   # regiao e fuso por cidade sao do Hikvision V4.8x
        "ntp.servidor": ntp.get("Address"),
        "ntp.porta": _txt(ntp.get("Port")),
        "ntp.intervalo_min": _txt(ntp.get("UpdatePeriod")),
        "porta.HTTP": _porta(_tabela(pasta, "Web") or {}),
        "porta.RTSP": _porta(_tabela(pasta, "RTSP") or {}),
        "porta.HTTPS": NA, "porta.DEV_MANAGE": NA, "porta.WebSocket": NA,
        "ddns": _txt(any(d.get("Enable") for d in _tabela(pasta, "DDNS") or [])),
        "p2p": _txt(any(p.get("Enable") for p in _tabela(pasta, "T2UServer") or [])),
        "hd.modo": NA, "hd.sobrescrever": NA,
        **_excecoes(pasta),
    }


# Excecao RPC2 -> chave comum. Intelbras nao tem falha de gravacao (RecordFailure nao existe no
# MHDX 3004-C); "sem HD" e evento separado (StorageNotExist) e segue a regra do erro de HD.
_EXCECAO_RPC2 = {"StorageFailure": "hd_erro", "StorageNotExist": "hd_ausente",
                 "StorageLowSpace": "disco_cheio", "NetAbort": "rede_desconectada",
                 "IPConflict": "ip_conflito"}


def _acoes_rpc2(cfg: dict | None) -> set:
    """Evento desligado = nenhuma acao. BeepEnable = som. Intelbras NAO tem "notificar central"
    (conferido na tela em 15/12/2026; MessageEnable nao e isso): central nao e cobrada."""
    if not cfg or not cfg.get("Enable"):
        return set()
    return {"som"} if (cfg.get("EventHandler") or {}).get("BeepEnable") else set()


def _excecoes(pasta: str) -> dict:
    c = {}
    for config, tipo in _EXCECAO_RPC2.items():
        cfg = _tabela(pasta, config)
        if isinstance(cfg, list):
            cfg = cfg[0] if cfg else None
        if cfg is not None:
            c[f"excecao.{tipo}"] = regra_excecao(tipo, _acoes_rpc2(cfg), tem_central=False)
    c.setdefault("excecao.gravacao_falha", NA)
    return c


def _osd_data(formato: str) -> tuple:
    """'dd/MM/yyyy HH:mm:ss' -> ('DD MM YYYY', '24hour')."""
    data, _, hora = (formato or "").partition(" ")
    return ordem_data(data), ("24hour" if "HH" in hora else "12hour" if hora else None)


def regra_marca_dagua(widget: dict) -> str:
    """Logo "Intelbras" no canto superior esquerdo: cobre a data (iMHDX3008) -> desligado."""
    ligada = (widget.get("PictureTitle") or {}).get("EncodeBlend")
    return "ligada, cobre a data (padrao desligada)" if ligada else PADRAO


def texto_na_esquerda(rect: list) -> bool:
    """Caixa larga que comeca na borda esquerda mostra o texto na ESQUERDA, mesmo com o centro a direita
    (visto num iMHDX3008: nome em [186, .., 8192] apareceu a esquerda; data em [3910, .., 8192], a direita)."""
    return rect[0] < 2048 or (rect[0] + rect[2]) / 2 < 4096


def _posicao(titulo: dict) -> str | None:
    """VideoWidget Rect [x1, y1, x2, y2] em 0..8191, origem em cima -> canto da tela."""
    rect = (titulo or {}).get("Rect") or []
    if len(rect) != 4:
        return None
    return quadrante(0 if texto_na_esquerda(rect) else 8191, (rect[1] + rect[3]) / 2, 8192, 8192, y_de_baixo=False)


def _canal(i: int, enc: dict, tabelas: dict, data_hora: tuple) -> dict:
    pega = lambda nome: (tabelas[nome][i] if i < len(tabelas[nome]) else {})  # noqa: E731
    widget, mv = pega("VideoWidget"), pega("MotionDetect")
    janela = (mv.get("MotionDetectWindow") or [{}])[0]
    # MainFormat = [Geral, MD (movimento), Alarme]. A gravacao e por MOTION, entao vale o perfil MD:
    # "Tipo: Movimento" na tela (18/12/2026). Modelo sem o perfil MD usa o Geral.
    formatos = enc.get("MainFormat") or [{}]
    principal = formatos[1] if len(formatos) > 1 and isinstance(formatos[1], dict) else formatos[0]
    c = {
        "padrao_video": tabelas["VideoStandard"],
        "osd.fonte": NA,                    # Intelbras nao expoe tamanho de fonte
        "osd.data": data_hora[0], "osd.hora": data_hora[1],
        "osd.dia_semana": NA,               # Intelbras nao tem opcao de dia da semana (18/12/2026)
        "osd.data_ligada": _txt((widget.get("TimeTitle") or {}).get("EncodeBlend")),
        "osd.nome_ligado": _txt((widget.get("ChannelTitle") or {}).get("EncodeBlend")),
        "osd.data_posicao": _posicao(widget.get("TimeTitle")),
        "osd.nome_posicao": _posicao(widget.get("ChannelTitle")),
        "osd.marca_dagua": regra_marca_dagua(widget),
        "movimento": _txt(mv.get("Enable")),
        "movimento.sensib": regra_sensib(_txt(janela.get("Sensitive"))),
        "principal.audio": _txt(principal.get("AudioEnable")),
        "grav_principal": _agenda(pega("RecordMode") or None, pega("Record") or None),
        "grav_extra": NA,                   # gravacao do extra nao e separada no RPC2
    }
    titulos = tabelas["ChannelTitle"]
    nome = (titulos[i] or {}).get("Name") if i < len(titulos) else None
    c["nome"] = regra_nome_canal(nome, i + 1)
    perda = pega("LossDetect")
    c["videoloss"] = regra_videoloss(nome, bool(perda.get("Enable")), None) if perda else None
    c.update({f"principal.{k}": v for k, v in _stream(principal, True).items()})
    c["principal.codec_ia"] = regra_codec_ia(tabelas["AICoding"], i)
    c.update({f"extra.{k}": v for k, v in _stream((enc.get("ExtraFormat") or [None])[0], False).items()})
    return c


def extrair(pasta: str) -> dict:
    tabelas = {n: (_tabela(pasta, n) or []) for n in
               ("VideoWidget", "ChannelTitle", "Encode", "MotionDetect", "RecordMode", "Record", "LossDetect")}
    tabelas["AICoding"] = _tabela(pasta, "AICoding")   # None = modelo sem codec de inteligencia
    tabelas["VideoStandard"] = _tabela(pasta, "VideoStandard")
    data_hora = _osd_data((_tabela(pasta, "Locales") or {}).get("TimeFormat"))
    # Encode traz null para entradas sem uso e um canal virtual no fim (indice 38 no MHDX 3004-C):
    # os canais reais sao os do RecordMode (1 por canal gravavel).
    n_reais = len(tabelas["RecordMode"]) or len(tabelas["VideoWidget"])
    canais = {i + 1: _canal(i, enc, tabelas, data_hora)
              for i, enc in enumerate(tabelas["Encode"][:n_reais]) if isinstance(enc, dict)}
    return {"geral": _geral(pasta), "canais": canais}


def nome_e_firmware(pasta: str) -> tuple:
    geral = _tabela(pasta, "General") or {}
    p = os.path.join(pasta, "magicBox.getSoftwareVersion.json")
    versao = {}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            versao = (json.load(f).get("params") or {}).get("version") or {}
    return geral.get("MachineName"), f"{versao.get('Version')} {str(versao.get('BuildDate', ''))[:10]}"


def eh_rpc2(pasta: str) -> bool:
    return os.path.exists(os.path.join(pasta, "Encode.json"))
