# -*- coding: utf-8 -*-
"""
corrigir_dvr.py -- corrige a configuracao de UM DVR para o padrao do gabarito (o que o checar_config.py acusa).
ESCREVE NO DVR: use so com pedido explicito do operador. Nunca reinicia o DVR.

Uso (precisa do .env -> rodar no checkout principal):
  python ferramentas/corrigir_dvr.py <codigo> <acao> [<acao> ...] [--simular] [--liberado]

  --simular   le o DVR e mostra o que mudaria, sem gravar nada
  --liberado  passa pela lista de exclusao (agente_exclusoes); so se o operador liberou ESTE DVR

Canais: 1 | 1,2,5 | 1-8
  ntp                      dvr.ntp_servidor / ntp_intervalo_min do hermes.toml
  fuso | regiao            dvr.fuso_windows | agente.regiao (so V4.8x)
  p2p-off | ddns-off
  idioma=Portuguese        (pede reinicio)
  semana= data= fonte=     OSD: dia da semana, agente.osd_data, agente.osd_fonte
  fps= codec= audio-off=   stream principal: 15 fps, H.265, sem audio
  vbr= media=              CBR -> VBR (teto 1536; 2048 com H.265+) | media 1536 (so vale com H.265+)
  h265plus=                liga o H.265+ (pede reinicio; depois rode media=, que costuma cair)
  gravacao=                principal por MOTION
  gravacao-evento=         principal por evento (AllEvent): JFL V4.30 e firmwares sem gravacao por movimento
  hora-ntp                 hora manual -> NTP (servidor: acao ntp)
  agenda-24h=              periodo unico do dia (00:02-24:00, 00:00-23:59) vira 00:00-24:00
  videoloss-on= / -off=    com camera: ligado + central / SEM CAMERA: desligado e sem central
  gatilho=diskerror:beep+center | gatilho=diskfull:nenhuma
  nome="CA - 123"        nome do equipamento (ISAPI e Intelbras)
  nome-canal=13:Camera 13  nome de um canal    (ISAPI e Intelbras)

Intelbras (o principal e sempre o perfil "Movimento"): ntp, fuso (dvr.fuso_rpc2), p2p-off, fps=, media= (CBR 1536),
  gravacao=, videoloss-on/off=, nome=, nome-canal=, e so nele: posicao-data= (esquerda) posicao-nome= (direita)
  marca-off= (logo Intelbras, que cobre a data)  codec-ia= (codec de inteligencia; rode antes de media=)

O estado anterior (sem senhas) fica em instance/correcoes/<codigo>/. Sai com codigo 1 se algo falhar.
Sensibilidade do movimento NAO tem acao aqui de proposito (item protegido).
"""
from __future__ import annotations

import copy
import html
import json
import os
import re
import sys
import time
from datetime import datetime
from typing import Callable

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _RAIZ)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hermes_config as _hc  # noqa: E402
from agente_exclusoes import canal_especial, excluido  # noqa: E402
from checar_config import _do_cadastro  # noqa: E402
from checar_config_rpc2 import _mascarar as mascarar_rpc2, texto_na_esquerda  # noqa: E402

PASTA = os.path.join(_RAIZ, "instance", "correcoes")
NTP_SERVIDOR, NTP_INTERVALO_MIN = str(_hc.cfg("dvr.ntp_servidor")), int(_hc.cfg("dvr.ntp_intervalo_min"))
FUSO_WINDOWS = str(_hc.cfg("dvr.fuso_windows") or "").strip()
SENSIVEIS = r"password|verificationCode|secretKey|key|passwd|pwd|encryptKey|userName|serverPassword"
XML = {"Content-Type": "application/xml"}
# Alguns firmwares (V4.70.170) travam com application/xml na gravacao; a interface web manda assim.
FORM = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "X-Requested-With": "XMLHttpRequest"}

_OSD = "/ISAPI/System/Video/inputs/channels/{n}/overlays"
_STREAM = "/ISAPI/Streaming/channels/{n}01"
_EZVIZ = r"<EZVIZ[^>]*>\s*<enabled>([^<]*)"
_DDNS = r"<id>1</id>\s*<enabled>([^<]*)"
# acao -> (rota, regex com 1 grupo = valor a trocar, valor novo). {n} na rota = acao por canal.
CAMPOS: dict[str, tuple[str, str, str]] = {
    "fuso": ("/ISAPI/System/time", r"<windowsZone>([^<]*)", FUSO_WINDOWS),
    "hora-ntp": ("/ISAPI/System/time", r"<timeMode>([^<]*)", "NTP"),
    "p2p-off": ("/ISAPI/System/Network/EZVIZ", _EZVIZ, "false"),
    "semana": (_OSD, r"<displayWeek>([^<]*)", "true"),
    "data": (_OSD, r"<dateStyle>([^<]*)", str(_hc.cfg("agente.osd_data"))),
    "fonte": (_OSD, r"<fontSize[^>]*>([^<]*)", str(_hc.cfg("agente.osd_fonte"))),
    "fps": (_STREAM, r"<maxFrameRate>([^<]*)", "1500"),
    "media": (_STREAM, r"<vbrAverageCap>([^<]*)", "1536"),
    "codec": (_STREAM, r"<videoCodecType>([^<]*)", "H.265"),
    "audio-off": (_STREAM, r"<Audio>.*?<enabled>([^<]*)", "false"),
    "h265plus": (_STREAM, r"<SmartCodec>\s*<enabled>([^<]*)", "true"),
}
SEM_VALOR = {"ntp", "regiao", "ddns-off"} | {a for a, c in CAMPOS.items() if "{n}" not in c[0]}
POR_CANAL = {a for a, c in CAMPOS.items() if "{n}" in c[0]} | {"vbr"} | {
    "gravacao", "gravacao-evento", "agenda-24h", "videoloss-on", "videoloss-off", "posicao-data", "posicao-nome", "marca-off", "codec-ia"}
COM_TEXTO = {"idioma", "gatilho", "nome", "nome-canal"}
ACOES_GATILHO = ("beep", "center")
RPC2_POR_CANAL = {"fps", "media", "gravacao", "videoloss-on", "videoloss-off", "posicao-data", "posicao-nome",
                  "marca-off", "codec-ia"}
# Caixas [x1, y1, x2, y2] em 0..8191 lidas de um iMHDX3008, conferidas na imagem
RECT_DATA, RECT_NOME = (124, 202, 4406, 1112), (6120, 7428, 7939, 7866)


class Falha(Exception):
    """Acao recusada, sem efeito ou nao conferida; a mensagem ja serve para a tela."""


# ---------- funcoes puras (testadas em testar/test_corrigir_dvr.py) ----------

def canais_de(texto: str) -> list[int]:
    """'1,3-5' -> [1, 3, 4, 5]"""
    saida: list[int] = []
    for parte in texto.split(","):
        m = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", parte)
        if not m:
            raise ValueError(f"canais invalidos: {texto!r}")
        ini, fim = int(m[1]), int(m[2] or m[1])
        if not 1 <= ini <= fim:
            raise ValueError(f"canais invalidos: {texto!r}")
        saida.extend(range(ini, fim + 1))
    return sorted(set(saida))


def ler_acao(texto: str) -> tuple[str, str]:
    """'fps=1-4' -> ('fps', '1-4'). ValueError se a acao nao existe ou o valor nao serve."""
    nome, sinal, valor = texto.partition("=")
    if nome in SEM_VALOR and not sinal:
        return nome, ""
    if nome in POR_CANAL and valor:
        canais_de(valor)
        return nome, valor
    if nome in COM_TEXTO and valor.strip():
        if nome == "gatilho":
            gatilho, _, acoes = valor.partition(":")
            if not re.fullmatch(r"[A-Za-z]+(-\d+)?", gatilho) or (
                    acoes != "nenhuma" and not set(acoes.split("+")) <= set(ACOES_GATILHO)):
                raise ValueError(f"gatilho invalido: {texto!r} (ex.: gatilho=diskerror:beep+center)")
        if nome == "nome-canal" and not re.fullmatch(r"\d+:.*\S.*", valor):
            raise ValueError(f"nome-canal invalido: {texto!r} (ex.: nome-canal=13:Camera 13)")
        return nome, valor
    raise ValueError(f"acao invalida: {texto!r}")


def canais_da_acao(nome: str, valor: str) -> list[int]:
    if nome in POR_CANAL:
        return canais_de(valor)
    if nome == "gatilho":   # gatilho de canal (videoloss-8, VMD-3...) tambem passa pela trava do canal
        m = re.search(r"-(\d+)$", valor.partition(":")[0])
        return [int(m[1])] if m else []
    return [int(valor.split(":")[0])] if nome == "nome-canal" else []


def trocar_campo(xml: str, padrao: str, novo: str) -> str | None:
    """Troca o grupo 1 da 1a ocorrencia; None se o campo nao existe."""
    m = re.search(padrao, xml, re.S)
    return xml[:m.start(1)] + novo + xml[m.end(1):] if m else None


def acoes_do_gatilho(xml: str) -> list[str]:
    return sorted(set(re.findall(r"<notificationMethod>(beep|center)<", xml)))


def definir_gatilho(xml: str, acoes: list[str]) -> str:
    """Deixa so estas acoes de som/central, sem mexer nas outras (gravar, e-mail...)."""
    if "</EventTriggerNotificationList>" not in xml:
        raise Falha("gatilho sem lista de acoes: resposta inesperada")
    for m in ACOES_GATILHO:
        xml = re.sub(rf"<EventTriggerNotification>\s*<id>{m}</id>.*?</EventTriggerNotification>\s*", "", xml, flags=re.S)
    novas = "".join(f"<EventTriggerNotification>\n<id>{m}</id>\n<notificationMethod>{m}</notificationMethod>\n"
                    "</EventTriggerNotification>\n" for m in acoes)
    return xml.replace("</EventTriggerNotificationList>", novas + "</EventTriggerNotificationList>", 1)


def gravacao_motion(xml: str, canais: list[int], modo: str = "MOTION") -> str:
    alvos = {f"{n}01" for n in canais}

    def _bloco(m: re.Match) -> str:
        tid = re.search(r"<id>([^<]*)</id>", m[0])
        if not tid or tid[1] not in alvos:
            return m[0]
        return re.sub(r"(<ActionRecordingMode>)[^<]*", rf"\g<1>{modo}", m[0])
    return re.sub(r"<Track\b.*?</Track>", _bloco, xml, flags=re.S)


_DIAS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def agenda_24h(xml: str, canais: list[int]) -> str:
    """Agenda 00:02-24:00 ou 00:00-23:59: poe 00:00 as 00:00 do dia seguinte. So se o dia tem 1 periodo e ele
    ja vai ate as 23:5x; agenda parcial de verdade e ajuste de tela."""
    alvos = {f"{n}01" for n in canais}
    seguinte = dict(zip(_DIAS, _DIAS[1:] + _DIAS[:1]))
    periodo = re.compile(r"(<ScheduleActionStartTime>\s*<DayOfWeek>)(\w+)(</DayOfWeek>\s*<TimeOfDay>)[^<]*(.*?"
                         r"<ScheduleActionEndTime>\s*<DayOfWeek>)\w+(</DayOfWeek>\s*<TimeOfDay>)[^<]*", re.S)

    def _bloco(m: re.Match) -> str:
        tid = re.search(r"<id>([^<]*)</id>", m[0])
        if not tid or tid[1] not in alvos:
            return m[0]
        dias = re.findall(r"<ScheduleActionStartTime>\s*<DayOfWeek>([^<]*)", m[0])
        fins = re.findall(r"<ScheduleActionEndTime>.*?<TimeOfDay>([^<]*)", m[0], re.S)
        if len(fins) != 7 or sorted(dias) != sorted(_DIAS) or not all(re.match(r"00:00:00|24:00:00|23:5", f) for f in fins):
            raise Falha(f"track {tid[1]}: agenda com mais de um periodo ou fim antes das 24h -- ajustar pela tela")
        return periodo.sub(lambda p: f"{p[1]}{p[2]}{p[3]}00:00:00{p[4]}{seguinte[p[2]]}{p[5]}00:00:00", m[0])
    return re.sub(r"<Track\b.*?</Track>", _bloco, xml, flags=re.S)


def horas_agenda(xml: str) -> dict[str, list[str]]:
    return {re.search(r"<id>([^<]*)</id>", b)[1]: sorted({f"{i[:5]}-{f[:5]}" for i, f in re.findall(
        r"<ScheduleActionStartTime>.*?<TimeOfDay>([^<]*).*?<ScheduleActionEndTime>.*?<TimeOfDay>([^<]*)", b, re.S)})
            for b in re.findall(r"<Track\b.*?</Track>", xml, re.S)}


def modos_gravacao(xml: str) -> dict[str, list[str]]:
    return {re.search(r"<id>([^<]*)</id>", b)[1]: sorted(set(re.findall(r"<ActionRecordingMode>([^<]*)", b)))
            for b in re.findall(r"<Track\b.*?</Track>", xml, re.S)}


def para_vbr(xml: str) -> str:
    # sem H.265+ quem limita e o teto; com ele, a media (e o DVR sobe o teto sozinho)
    teto = 2048 if re.search(r"<SmartCodec>\s*<enabled>true", xml) else 1536
    xml = re.sub(r"(<videoQualityControlType>)[^<]*", r"\1VBR", xml, count=1)
    xml = re.sub(r"<constantBitRate>[^<]*</constantBitRate>", f"<vbrUpperCap>{teto}</vbrUpperCap>", xml, count=1)
    return re.sub(r"(<vbrAverageCap>)[^<]*", r"\g<1>1536", xml, count=1)


def ddns_da_interface(xml: str) -> str | None:
    """Corpo que a tela de um JFL V3.4.1 envia ao desligar, quando o PUT normal da 400. So quando nao ha
    usuario/dominio cadastrado, porque este corpo os apaga; senao None (desligar pela tela)."""
    if re.search(r"<(userName|deviceDomainName)>\s*[^<\s]", xml):
        return None
    provedor = re.search(r"<provider>[^<]*</provider>", xml)
    servidor = re.search(r"<serverAddress>.*?</serverAddress>", xml, re.S)
    return ('<?xml version="1.0" encoding="UTF-8"?><DDNS><id>1</id><enabled>false</enabled>'
            f'{provedor[0] if provedor else ""}{servidor[0] if servidor else ""}<portNo/><deviceDomainName/>'
            "<userName/><password/><countryID>0</countryID></DDNS>")


def mascarar(texto: str) -> str:
    return re.sub(rf"(?i)<({SENSIVEIS})(\s[^>]*)?>[^<]*</\1>", r"<\1>***</\1>", texto)


def motivo_bloqueio(codigo: str, nome_atual: str | None, canais: list[int], liberado: bool,
                    unidade: str = "") -> str | None:
    """Por que nao pode alterar, ou None. Sem o nome atual nao da para aplicar a regra do nome (SEDE): bloqueia."""
    if liberado:
        return None
    if not nome_atual:
        return "nome do DVR nao lido: nao da para conferir a lista de exclusao"
    motivo = excluido(codigo, f"{nome_atual} | {unidade}")   # SEDE pode estar so no nome da unidade
    if motivo:
        return motivo
    for n in canais:
        if canal_especial(codigo, n):
            return f"canal {n}: {canal_especial(codigo, n)}"
    return None


# ---------- acesso ao DVR ----------

class Dvr:
    """GET/PUT com copia do estado anterior e conferencia. simular=True nunca grava."""

    def __init__(self, codigo: str, http, base: str, auth, simular: bool) -> None:
        self.codigo, self.http, self.base, self.auth, self.simular = codigo, http, base, auth, simular

    def ler(self, rota: str) -> str:
        r = self.http.get(self.base + rota, auth=self.auth, timeout=20)
        if r.status_code != 200 or not r.text.strip():
            raise Falha(f"leitura HTTP {r.status_code} -- nada feito")
        return r.text

    def guardar(self, rotulo: str, texto: str) -> None:
        guardar_anterior(self.codigo, rotulo, texto)

    def enviar(self, rota: str, corpo: str, cabecalho: dict[str, str]):
        return self.http.put(self.base + rota, data=corpo.encode("utf-8"), auth=self.auth, timeout=30, headers=cabecalho)

    def mudar(self, rotulo: str, rota: str, editar: Callable[[str], str | None], ver: Callable[[str], object],
              cabecalho: dict[str, str] = XML, reserva: Callable[[str], str | None] | None = None) -> None:
        """Le, edita, grava, rele e confere que ver(relido) == ver(pedido)."""
        antes = self.ler(rota)
        novo = editar(antes)
        if novo is None:
            raise Falha("campo nao existe neste firmware -- nada feito")
        if novo == antes or ver(novo) == ver(antes):
            print(f"{rotulo}: ja estava certo ({ver(antes)})")
            return
        if self.simular:
            print(f"{rotulo}: SIMULADO {ver(antes)} -> {ver(novo)}")
            return
        self.guardar(rotulo, antes)
        try:
            r = self.enviar(rota, novo, cabecalho)
        except OSError as exc:
            raise Falha(f"PUT sem resposta ({exc.__class__.__name__}): PODE TER MUDADO, confira") from exc
        if r.status_code == 400 and reserva and (outro := reserva(antes)):
            r = self.enviar(rota, outro, FORM)
        estado = "/".join(re.findall(r"<(?:statusString|subStatusCode)>([^<]*)", r.text)) or "sem detalhe"
        if r.status_code != 200:
            raise Falha(f"PUT {r.status_code} {estado}")
        time.sleep(1)
        try:
            agora = ver(self.ler(rota))
        except (Falha, OSError) as exc:
            raise Falha(f"PUT 200 {estado}, mas nao deu para reler: PODE TER MUDADO, confira") from exc
        if agora != ver(novo):
            raise Falha(f"PUT 200 {estado}, mas o DVR ficou com {agora} (pedido {ver(novo)})")
        print(f"{rotulo}: {ver(antes)} -> {agora} | {estado}")


def guardar_anterior(codigo: str, rotulo: str, texto: str) -> None:
    pasta = os.path.join(PASTA, codigo.replace(" ", ""))
    os.makedirs(pasta, exist_ok=True)
    arquivo = f"{datetime.now():%Y%m%d_%H%M%S}_{re.sub(r'[^A-Za-z0-9_-]', '_', rotulo)}.txt"
    with open(os.path.join(pasta, arquivo), "w", encoding="utf-8") as f:
        f.write(mascarar(texto))


def _valor(padrao: str) -> Callable[[str], str | None]:
    def _ler(xml: str) -> str | None:
        m = re.search(padrao, xml, re.S)
        return m[1] if m else None
    return _ler


def _nome(xml: str, tag: str, novo: str) -> str | None:
    return trocar_campo(xml, rf"<{tag}>(.*?)</{tag}>", html.escape(novo, quote=False))


def _ntp(xml: str) -> str | None:
    abre = re.search(r"<NTPServer(?!List)[^>]*>", xml)
    return abre and ('<?xml version="1.0" encoding="UTF-8"?>\n' + abre[0] + "<id>1</id>"
                     + ("<addressingFormatType>ipaddress</addressingFormatType>"
                        f"<ipAddress>{NTP_SERVIDOR}</ipAddress>" if re.fullmatch(r"[\d.]+", NTP_SERVIDOR) else
                        "<addressingFormatType>hostname</addressingFormatType>"
                        f"<hostName>{html.escape(NTP_SERVIDOR)}</hostName>") + "<portNo>123</portNo>"
                     f"<synchronizeInterval>{NTP_INTERVALO_MIN}</synchronizeInterval></NTPServer>")


def _video_loss(dvr: Dvr, n: int, ligar: bool) -> None:
    rota, enabled = f"/ISAPI/System/Video/inputs/channels/{n}/videoLoss", r"<enabled>(\w+)"
    dvr.mudar(f"videoloss_{n}", rota, lambda x: trocar_campo(x, enabled, str(ligar).lower()), _valor(enabled))

    def _central(xml: str) -> str:
        outras = [a for a in acoes_do_gatilho(xml) if a != "center"]
        return definir_gatilho(xml, outras + ["center"] if ligar else outras)
    dvr.mudar(f"videoloss_{n}_central", f"/ISAPI/Event/triggers/videoloss-{n}", _central, acoes_do_gatilho)


def cada_canal(canais: list[int], fazer: Callable[[int], None]) -> None:
    """Canal recusado nao impede os outros (ja houve DVR que recusou 1-3 e aceitou 4-6). Sem rede (OSError) para tudo."""
    falhas = []
    for n in canais:
        try:
            fazer(n)
        except Falha as exc:
            falhas.append(f"canal {n}: {exc}" if n else str(exc))
        except OSError as exc:   # nao perde o que ja falhou antes
            falhas.append(f"canal {n}: sem rede ({exc.__class__.__name__}), parou aqui")
            break
    if falhas:
        raise Falha(" ; ".join(falhas))


def idioma_do_menu(dvr: Dvr, pedido: str) -> str:
    """Portugues escrito como o firmware lista (ha `BrazilianPortugues`). Lista sem portugues: nada e gravado."""
    try:
        opt = re.search(r'<language[^>]*\bopt="([^"]*)"', dvr.ler("/ISAPI/System/DeviceLanguage/capabilities"))
    except Falha:
        opt = None
    opcoes = [o.strip() for o in opt[1].split(",")] if opt else []
    if not opcoes or pedido in opcoes or not pedido.startswith("Portug"):
        return pedido
    achado = next((o for o in opcoes if "portug" in o.lower()), None)
    if not achado:
        raise Falha(f"o firmware nao oferece portugues ({', '.join(opcoes[:6])}) -- nada feito")
    return achado


def aplicar_isapi(dvr: Dvr, nome: str, valor: str) -> None:
    """Executa uma acao; em lista de canais, tenta todos e junta as falhas."""
    if nome in ("gravacao", "gravacao-evento"):   # PUT na lista inteira, como a interface: alguns V4.83 recusam /tracks/<n>01
        canais = canais_de(valor)

        def _modos(xml: str) -> dict[str, list[str]]:
            todos = modos_gravacao(xml)
            sem = [n for n in canais if not todos.get(f"{n}01")]
            if sem:
                raise Falha(f"canais {sem} sem gravacao configurada no DVR")
            return {f"{n}01": todos[f"{n}01"] for n in canais}
        dvr.mudar("gravacao", "/ISAPI/ContentMgmt/record/tracks", lambda x: gravacao_motion(
            x, canais, "MOTION" if nome == "gravacao" else "AllEvent"), _modos, FORM)
    elif nome == "agenda-24h":
        canais = canais_de(valor)
        dvr.mudar("agenda_24h", "/ISAPI/ContentMgmt/record/tracks", lambda x: agenda_24h(x, canais),
                  lambda x: {f"{n}01": horas_agenda(x)[f"{n}01"] for n in canais}, FORM)
    elif nome == "fuso" and not FUSO_WINDOWS:
        raise Falha("dvr.fuso_windows vazio no hermes.toml -- nada feito")
    elif nome in CAMPOS:
        rota, padrao, novo = CAMPOS[nome]
        cada_canal(canais_da_acao(nome, valor) or [0], lambda n: dvr.mudar(
            f"{nome}_{n}" if n else nome, rota.format(n=n), lambda x: trocar_campo(x, padrao, novo), _valor(padrao)))
    elif nome == "vbr":
        # confere so o tipo: sem H.265+ o DVR fixa a media e recalcula o teto
        cada_canal(canais_de(valor), lambda n: dvr.mudar(
            f"vbr_{n}", _STREAM.format(n=n), lambda x: para_vbr(x) if "<videoQualityControlType>" in x else None,
            _valor(r"<videoQualityControlType>([^<]*)")))
    elif nome in ("videoloss-on", "videoloss-off"):
        cada_canal(canais_de(valor), lambda n: _video_loss(dvr, n, nome == "videoloss-on"))
    elif nome == "ntp":
        dvr.mudar("ntp", "/ISAPI/System/time/ntpServers/1", _ntp,
                  lambda x: re.findall(r"<(?:ipAddress|hostName|synchronizeInterval)>([^<]*)", x))
    elif nome == "ddns-off":
        dvr.mudar("ddns", "/ISAPI/System/Network/DDNS/1", lambda x: trocar_campo(x, _DDNS, "false"), _valor(_DDNS),
                  reserva=ddns_da_interface)
    elif nome == "regiao":   # so JSON; DVR de fabrica responde sem "region"
        dvr.mudar("regiao", "/ISAPI/System/DeviceRegionParams?format=json", lambda _: json.dumps({"region": str(_hc.cfg("agente.regiao"))}, separators=(",", ":")),
                  _valor(r'"region"\s*:\s*"([^"]*)"'), {"Content-Type": "application/json"})
    elif nome == "idioma":
        padrao = r"<language>([^<]*)"
        novo = idioma_do_menu(dvr, valor)
        dvr.mudar("idioma", "/ISAPI/System/DeviceLanguage", lambda x: trocar_campo(x, padrao, novo), _valor(padrao))
    elif nome == "gatilho":
        gatilho, _, texto = valor.partition(":")
        acoes = [] if texto == "nenhuma" else texto.split("+")
        dvr.mudar(f"gatilho_{gatilho}", f"/ISAPI/Event/triggers/{gatilho}", lambda x: definir_gatilho(x, acoes),
                  acoes_do_gatilho)
    elif nome == "nome":
        dvr.mudar("nome", "/ISAPI/System/deviceInfo", lambda x: _nome(x, "deviceName", valor),
                  _valor(r"<deviceName>(.*?)</deviceName>"))
    elif nome != "nome-canal":
        raise Falha("acao so existe para Intelbras")
    else:
        n, _, novo = valor.partition(":")
        dvr.mudar(f"nome_canal_{n}", f"/ISAPI/System/Video/inputs/channels/{n}", lambda x: _nome(x, "name", novo),
                  _valor(r"<name>(.*?)</name>"))


def diferencas(a, b, caminho: str = "") -> list[str]:
    """Caminhos em que duas tabelas diferem (sem valores: ha senha em algumas)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in sorted(a.keys() | b.keys()) for d in diferencas(a.get(k), b.get(k), f"{caminho}.{k}")]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for k, (x, y) in enumerate(zip(a, b)) for d in diferencas(x, y, f"{caminho}[{k}]")]
    return [] if a == b else [caminho or "tabela"]


def _item(tabela, n: int) -> dict:
    if not isinstance(tabela, list) or not 1 <= n <= len(tabela) or not isinstance(tabela[n - 1], dict):
        raise Falha(f"canal {n} nao existe nesta configuracao do DVR")
    return tabela[n - 1]


def _perfil_movimento(canal: dict) -> dict:
    """MainFormat[1] = "Tipo: Movimento" da tela: e o perfil que grava (o checador le o mesmo)."""
    formatos = canal.get("MainFormat") or []
    if len(formatos) < 2 or not isinstance(formatos[1], dict) or "Video" not in formatos[1]:
        raise Falha("DVR sem o perfil de movimento no stream principal -- ajustar pela tela")
    return formatos[1]["Video"]


def agenda_movimento(gravacao: dict) -> None:
    """Dias da semana (7 primeiras linhas; a 8a e feriado): so o 1o periodo ativo, por movimento (mascara 2)."""
    dias = gravacao.get("TimeSection") or []
    if len(dias) < 7 or not all(d and d[0].endswith((" 00:00:00-24:00:00", " 00:00:00-23:59:59")) for d in dias[:7]):
        raise Falha("agenda nao e de 24 h no 1o periodo -- ajustar pela tela")
    for dia in dias[:7]:
        dia[:] = [f"{2 if k == 0 else 0} {s.split(' ', 1)[1]}" for k, s in enumerate(dia)]


def _mudancas_rpc2(nome: str, valor: str) -> list[tuple[str, str, Callable, Callable]]:
    """Acao -> [(rotulo, config, editar(copia da tabela), ver(tabela))]."""
    if nome == "nome":
        return [("nome", "General", lambda t: t.update(MachineName=valor), lambda t: t.get("MachineName"))]
    if nome == "nome-canal":
        n, _, novo = valor.partition(":")
        return [(f"nome_canal_{n}", "ChannelTitle", lambda t: _item(t, int(n)).update(Name=novo),
                 lambda t: _item(t, int(n)).get("Name"))]
    if nome == "ntp":
        def _ntp_rpc2(t: dict) -> None:
            t.update(Enable=True, Address=NTP_SERVIDOR, Port=123, UpdatePeriod=NTP_INTERVALO_MIN)
            for s in t.get("ServerList") or []:
                s.update(Address=NTP_SERVIDOR, Port=123)
        return [("ntp", "NTP", _ntp_rpc2, lambda t: [t.get("Enable"), t.get("Address"), t.get("UpdatePeriod")])]
    if nome == "fuso":
        indice, cidade, _ = _hc.fuso_rpc2()   # sem cidade conhecida: so o indice
        novo_fuso = {"TimeZone": indice, **({"TimeZoneDesc": cidade} if cidade else {})}
        return [("fuso", "NTP", lambda t: t.update(novo_fuso),
                 lambda t: [t.get("TimeZone"), t.get("TimeZoneDesc")])]
    if nome == "p2p-off":
        return [("p2p", "T2UServer", lambda t: [s.update(Enable=False) for s in t],
                 lambda t: [s.get("Enable") for s in t])]
    if nome not in RPC2_POR_CANAL:
        raise Falha("acao nao existe para Intelbras")
    campos_video = {"fps": {"FPS": 15, "GOP": 30}, "media": {"BitRateControl": "CBR", "BitRate": 1536}}
    saida = []
    for n in canais_de(valor):
        if nome in campos_video:
            novos = campos_video[nome]
            saida.append((f"{nome}_{n}", "Encode", lambda t, n=n: _perfil_movimento(_item(t, n)).update(novos),
                          lambda t, n=n: {k: _perfil_movimento(_item(t, n)).get(k) for k in novos}))
        elif nome == "gravacao":
            saida.append((f"gravacao_{n}_modo", "RecordMode", lambda t, n=n: _item(t, n).update(Mode=0),
                          lambda t, n=n: _item(t, n).get("Mode")))
            saida.append((f"gravacao_{n}", "Record", lambda t, n=n: agenda_movimento(_item(t, n)),
                          lambda t, n=n: sorted({s for d in _item(t, n)["TimeSection"][:7] for s in d if s[:2] != "0 "})))
        elif nome in ("videoloss-on", "videoloss-off"):
            saida.append((f"videoloss_{n}", "LossDetect",
                          lambda t, n=n: _item(t, n).update(Enable=nome == "videoloss-on"),
                          lambda t, n=n: _item(t, n).get("Enable")))
        elif nome == "codec-ia":   # "Codec de inteligencia" da tela; modelo sem AICoding falha sem gravar
            saida.append((f"codec_ia_{n}", "AICoding", lambda t, n=n: _item(t, n).update(Enable=True),
                          lambda t, n=n: _item(t, n).get("Enable")))
        elif nome == "marca-off":   # logo Intelbras no canto da data
            saida.append((f"marca_{n}", "VideoWidget",
                          lambda t, n=n: _item(t, n)["PictureTitle"].update(EncodeBlend=False),
                          lambda t, n=n: _item(t, n)["PictureTitle"].get("EncodeBlend")))
        else:
            campo, certo = (("TimeTitle", RECT_DATA) if nome == "posicao-data" else ("ChannelTitle", RECT_NOME))

            def _mover(t: list, n: int = n) -> None:
                titulo = _item(t, n)[campo]
                x1, y1, x2, y2 = titulo["Rect"]
                lado_ok = texto_na_esquerda([x1, y1, x2, y2]) == (campo == "TimeTitle")
                altura_ok = ((y1 + y2) / 2 < 4096) == (campo == "TimeTitle")
                if not (lado_ok and altura_ok):   # so mexe se estiver no canto errado
                    titulo["Rect"] = list(certo)
            saida.append((f"{nome}_{n}", "VideoWidget", _mover, lambda t, n=n: _item(t, n)[campo]["Rect"]))
    return saida


def aplicar_rpc2(codigo: str, chamar: Callable[[str, dict], dict], simular: bool, nome: str, valor: str) -> None:
    """Intelbras: le a tabela, troca so o pedido, devolve INTEIRA e rele. Para no 1o canal que falhar."""
    for rotulo, config, editar, ver in _mudancas_rpc2(nome, valor):
        def _tabela():
            t = (chamar("configManager.getConfig", {"name": config}).get("params") or {}).get("table")
            if not t:
                raise Falha(f"{config} nao lido")
            return t
        antes = _tabela()
        nova = copy.deepcopy(antes)
        editar(nova)
        if nova == antes:
            print(f"{rotulo}: ja estava certo ({ver(antes)})")
            continue
        if simular:
            print(f"{rotulo}: SIMULADO {ver(antes)} -> {ver(nova)}")
            continue
        guardar_anterior(codigo, rotulo, json.dumps(mascarar_rpc2(antes), ensure_ascii=False))
        r = chamar("configManager.setConfig", {"name": config, "table": nova})
        if not r.get("result"):
            raise Falha(f"{rotulo}: setConfig recusado: {r.get('error')}")
        time.sleep(1)
        try:
            agora = _tabela()
        except (Falha, OSError, ValueError) as exc:
            raise Falha(f"{rotulo}: setConfig aceito, mas nao deu para reler: PODE TER MUDADO, confira") from exc
        if ver(agora) != ver(nova):
            raise Falha(f"{rotulo}: setConfig aceito, mas o DVR ficou com {ver(agora)} (pedido {ver(nova)})")
        opcoes = (r.get("params") or {}).get("options")
        print(f"{rotulo}: {ver(antes)} -> {ver(agora)} | OK{f' {opcoes}' if opcoes else ''}")
        extras = diferencas(nova, agora)
        if extras:
            print(f"  AVISO: o DVR mudou tambem {len(extras)} campo(s): {', '.join(extras[:6])}")


# ---------- linha de comando ----------

def executar(acoes: list[tuple[str, str]], aplicar: Callable[[str, str], None]) -> int:
    falhas = 0
    for nome, valor in acoes:
        try:
            aplicar(nome, valor)
        except (Falha, OSError, ValueError) as exc:   # erros do requests sao OSError; a msg dele pode trazer URL
            falhas += 1
            print(f"{nome}={valor}: FALHOU {exc if not isinstance(exc, OSError) else exc.__class__.__name__}")
    return falhas


def _corrigir(codigo: str, acoes: list[tuple[str, str]], simular: bool, liberado: bool) -> int:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(_RAIZ, ".env"))
    from dvr_core.config import SERIE_ISAPI, SERIE_RPC2
    from dvr_core.http import _http
    from dvr_core.isapi import _autenticar_url
    from dvr_core.repo import carregar_dvr
    from dvr_core.rpc2 import _rpc2_login, _rpc2_logout
    from dvr_tools import porta_http_dvr

    cad = carregar_dvr(codigo)
    if not cad:
        print(f"{codigo}: nao existe no cadastro")
        return 1
    ip, porta = cad["ip"], porta_http_dvr(cad)
    base = f"http://{ip}:{porta}"
    unidade = _do_cadastro(codigo)[1]
    canais = [n for nome, valor in acoes for n in canais_da_acao(nome, valor)]

    def _bloqueado(nome_atual: str | None) -> bool:
        motivo = motivo_bloqueio(codigo, nome_atual, canais, liberado or simular, unidade)
        if motivo:
            print(f"{codigo}: BLOQUEADO, nada alterado -- {motivo}")
        return bool(motivo)

    if cad["tipo"] in SERIE_ISAPI:
        info = "/ISAPI/System/deviceInfo"
        auth, _ = _autenticar_url(ip, porta, base + info, cad["usuario"], cad["fila_senhas"], verbose=False)
        if not auth:
            print(f"{codigo}: autenticacao falhou")
            return 1
        dvr = Dvr(codigo, _http, base, auth, simular)
        if _bloqueado(_valor(r"<deviceName>([^<]*)")(dvr.ler(info))):
            return 1
        return executar(acoes, lambda nome, valor: aplicar_isapi(dvr, nome, valor))

    if cad["tipo"] not in SERIE_RPC2:
        print(f"{codigo}: tipo {cad['tipo']} nao suportado")
        return 1
    sid = next((s for s, _ in (_rpc2_login(ip, porta, cad["usuario"], senha, verbose=False)
                               for senha in cad["fila_senhas"]) if s), None)
    if not sid:
        print(f"{codigo}: login RPC2 falhou")
        return 1

    def _chamar(metodo: str, params: dict) -> dict:   # direto, sem o memo de ChannelTitle do _rpc2_call
        return _http.post(base + "/RPC2", json={"method": metodo, "params": params, "id": 20, "session": sid},
                          timeout=15).json()
    try:
        geral = (_chamar("configManager.getConfig", {"name": "General"}).get("params") or {}).get("table") or {}
        if _bloqueado(geral.get("MachineName")):
            return 1
        return executar(acoes, lambda nome, valor: aplicar_rpc2(codigo, _chamar, simular, nome, valor))
    finally:
        _rpc2_logout(ip, porta, sid)


def travar(codigo: str):
    """Um processo por DVR: devolve o arquivo travado (solto ao sair) ou False se outro esta corrigindo."""
    from dvr_core.trava import travar as _travar
    return _travar(os.path.join(PASTA, codigo.replace(" ", ""), "em_uso.lock")) or False

def main(argv: list[str]) -> int:
    opcoes = {a for a in argv if a.startswith("--")}
    resto = [a for a in argv if not a.startswith("--")]
    if len(resto) < 2 or opcoes - {"--simular", "--liberado"}:
        print(__doc__)
        return 2
    try:
        acoes = [ler_acao(a) for a in resto[1:]]   # valida tudo antes de tocar no DVR
    except ValueError as exc:
        print(f"{exc}\nNada alterado.")
        return 2
    trava = None if "--simular" in opcoes else travar(resto[0])
    if trava is False:
        print(f"{resto[0]}: FALHOU outra correcao em andamento neste DVR")
        return 1
    try:
        return 1 if _corrigir(resto[0], acoes, "--simular" in opcoes, "--liberado" in opcoes) else 0
    except (Falha, OSError) as exc:
        print(f"{resto[0]}: {exc if isinstance(exc, Falha) else 'sem resposta (' + exc.__class__.__name__ + ')'}")
        return 1


if __name__ == "__main__":
    os.chdir(_RAIZ)
    sys.exit(main(sys.argv[1:]))
