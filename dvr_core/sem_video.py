# -*- coding: utf-8 -*-
"""Dupla checagem dos canais que iam virar DESCONFIGURADO (sem gravacao 3 dias).

Caso que motivou (DVR 460, DS-7208HGHI-K1, 09/12/2026): canal sem camera
mostrava a tela "sem video" (fundo cinza 16 + logo HIKVISION), mas o DVR
seguia informando resDesc "960*1080 P30" e chanStatus signal=0. Sem gravacao
por movimento numa tela parada -> o Hermes acusava DESCONFIGURADO em vez de
camera inoperante.

Checagens (basta UMA confirmar sem video):
  1. status do canal: /ISAPI/System/workingstatus/chanStatus  (signal 1 = sem sinal)
  2. snapshot:        /ISAPI/Streaming/channels/{c}01/picture -> tela_sem_video()
Falha de rede/leitura nunca confirma: o canal continua DESCONFIGURADO.
"""
import io
import json

from .config import REQ_TIMEOUT
from .http import _http

# Assinatura do placeholder Hikvision, calibrada em 09/12 com o DVR 460:
# placeholder 94,7% dos pixels no cinza 16 (+-6) e 3,4% de vermelho no centro;
# cameras reais 8-22% na moda e 0% de vermelho no centro.
FRAC_FUNDO_MIN   = 0.85   # fracao de pixels no tom dominante
FUNDO_TOM_MIN    = 8      # preto puro (0-7) = camera escura, nao placeholder
FUNDO_TOM_MAX    = 40
FUNDO_TOLERANCIA = 6
VERMELHO_MIN     = 0.01   # fracao de vermelho na faixa central (logo "HIK")
_MINIATURA       = (176, 144)


def _eh_vermelho(px) -> bool:
    r, g, b = px
    return r > 120 and r > g + 60 and r > b + 60


def tela_sem_video(jpeg: bytes):
    """True = tela "sem video" do DVR; False = imagem de camera (ou escura sem
    logo, que nao confirma nada); None = imagem ilegivel."""
    if not jpeg:
        return None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(jpeg)).convert("RGB")
        im.thumbnail(_MINIATURA)
    except Exception:
        return None
    w, h = im.size
    hist = im.convert("L").histogram()
    moda = max(range(256), key=lambda i: hist[i])
    if not FUNDO_TOM_MIN <= moda <= FUNDO_TOM_MAX:
        return False
    faixa = hist[max(0, moda - FUNDO_TOLERANCIA):moda + FUNDO_TOLERANCIA + 1]
    if sum(faixa) / float(w * h) < FRAC_FUNDO_MIN:
        return False
    centro = list(im.crop((int(w * .2), int(h * .35), int(w * .8), int(h * .65))).getdata())
    vermelho = sum(1 for px in centro if _eh_vermelho(px)) / float(len(centro) or 1)
    return vermelho >= VERMELHO_MIN


def sinal_por_canal(texto: str) -> dict:
    """chanStatus JSON -> {canal: tem_sinal}. Canal sem o campo fica de fora."""
    try:
        lista = json.loads(texto)["ChanStatusList"]["ChanStatus"]
    except Exception:
        return {}
    out = {}
    for item in lista or []:
        if isinstance(item, dict) and "chanNo" in item and "signal" in item:
            out[int(item["chanNo"])] = int(item["signal"]) == 0
    return out


def decidir(sinal, tela):
    """sinal: True/False/None (status do canal); tela: True/False/None (snapshot).
    -> motivo da confirmacao de sem video, ou None (continua DESCONFIGURADO)."""
    pelo_status   = sinal is False
    pelo_snapshot = tela is True
    if pelo_status and pelo_snapshot:
        return "status+snapshot"
    if pelo_status:
        return "status"
    if pelo_snapshot:
        return "snapshot"
    return None


def confirmar_sem_video_isapi(ip, porta, auth_obj, canais, http=None) -> dict:
    """Dupla checagem dos canais suspeitos. -> {canal: motivo} so dos confirmados."""
    if not canais:
        return {}
    http = http or _http
    base = f"http://{ip}:{porta}"
    sinais = {}
    try:
        r = http.get(f"{base}/ISAPI/System/workingstatus/chanStatus?format=json",
                     auth=auth_obj, timeout=REQ_TIMEOUT)
        if r.status_code == 200:
            sinais = sinal_por_canal(r.text)
    except Exception:
        pass
    confirmados = {}
    for canal in canais:
        tela = None
        try:
            r = http.get(f"{base}/ISAPI/Streaming/channels/{canal}01/picture",
                         auth=auth_obj, timeout=REQ_TIMEOUT)
            if r.status_code == 200:
                tela = tela_sem_video(r.content)
        except Exception:
            pass
        motivo = decidir(sinais.get(canal), tela)
        if motivo:
            confirmados[canal] = motivo
    return confirmados
