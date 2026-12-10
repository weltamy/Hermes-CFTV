# -*- coding: utf-8 -*-
"""
canal_pb.py -- detecta canal PRETO E BRANCO (camera presa no infravermelho) e a
barra preta lateral que costuma vir junto. Puro Pillow: sem Flask, sem rede.

O problema: a camera analogica entra em modo noturno (IR, P/B) em ambiente
escuro e "perde a tecnologia" -- fica P/B de dia, muitas vezes com uma faixa
preta na borda esquerda (imagem deslocada). Solucao em campo: reiniciar o DVR
e fixar a tecnologia/modo cor na camera. Este modulo so IDENTIFICA.

Metricas (imagem reduzida a 160x90, em YCbCr):
  croma      -- media da distancia de (Cb,Cr) ao neutro (128,128), so nos
                pixels de luminancia media (16 < Y < 235: no preto e no
                estourado a cor nao e confiavel). Colorido ~8-30, P/B ~0-3.
  croma_rel  -- o mesmo, mas medido contra a COR MEDIA da imagem. Tira a
                tonalidade uniforme (P/B esverdeado/arroxeado do cabo
                analogico) que engana o `croma`.
  frac_cor   -- fracao dos pixels com croma_rel > 6 (manchas de cor).
  brilho / contraste -- media e desvio de Y (detectam sem video / tela preta).
  frac_escuro -- fracao de pixels pretos: tela "NO VIDEO"/logo e ruido escuro.
  barra_esq / barra_dir -- largura (fracao 0-1) da faixa escura e UNIFORME
                colada na borda.

Classes: "pb", "cor", "sem_video" (preto/chapado: nao da para julgar a cor).
Os limiares saem do APRENDIZADO (ferramentas/varrer_pb.py --calibrar), gravados
em instance/pb_limiares.json; sem o arquivo valem os LIMIARES_PADRAO.
"""
import json
import os

from PIL import Image

_RAIZ = os.path.dirname(os.path.abspath(__file__))
ARQ_LIMIARES = os.path.join(_RAIZ, "instance", "pb_limiares.json")

LIMIARES_PADRAO = {
    # 1a varredura (03/12, 40 DVRs, 12h): P/B real <= 0,3; colorido >= 1,6
    "croma_rel_max": 1.0,     # abaixo disto (e frac_cor baixa) = P/B
    "frac_cor_max": 0.02,
    "contraste_min": 6.0,     # abaixo = imagem chapada (sem video)
    "brilho_min": 18.0,       # abaixo = preta (sem video / camera apagada)
    "escuro_max": 0.70,       # acima = tela preta com logo/aviso ou ruido escuro
    "barra_min": 0.03,        # faixa lateral >= 3% da largura conta como barra
}

_W, _H = 160, 90
_Y_MIN, _Y_MAX = 16, 235
_COR_PIXEL = 6.0              # croma_rel acima disto = pixel "colorido"
_ESCURO_Y = 40                # pixel "escuro" para frac_escuro
_BARRA_Y_MAX = 45             # pixel "preto" da barra (o preto analogico fica ~25-35)
_BARRA_FRAC = 0.85            # coluna da barra: >= 85% dos pixels pretos (o OSD
                              # de data/nome costuma passar por cima da faixa)
_BARRA_DEGRAU = 20            # a imagem logo depois da faixa e >= 20 mais clara:
                              # a barra do defeito tem borda NITIDA (29 -> 100);
                              # sombra em degrade na parede nao tem


def carregar_limiares(caminho=None):
    lim = dict(LIMIARES_PADRAO)
    try:
        with open(caminho or ARQ_LIMIARES, encoding="utf-8") as f:
            lim.update({k: float(v) for k, v in json.load(f).get("limiares", {}).items()
                        if k in LIMIARES_PADRAO})
    except (OSError, ValueError):
        pass
    return lim


def _largura_barra(colunas, medias):
    """colunas: fracao de pixels pretos de cada coluna, a partir da borda;
    medias: Y medio das mesmas colunas. Conta as colunas pretas seguidas e
    exige o degrau de brilho logo depois; devolve a fracao da largura."""
    n = 0
    for frac in colunas:
        if frac >= _BARRA_FRAC:
            n += 1
        else:
            break
    if n == 0 or n >= _W - 4:
        return n / float(_W)
    dentro = sum(medias[:n]) / n
    depois = sum(medias[n + 1:n + 4]) / 3.0     # pula 1 coluna (borda borrada)
    return n / float(_W) if depois - dentro >= _BARRA_DEGRAU else 0.0


def analisar(img):
    """img: PIL.Image (ou caminho). Devolve dict de metricas (floats)."""
    if not isinstance(img, Image.Image):
        with Image.open(img) as im:
            return analisar(im.copy())
    im = img.convert("RGB").resize((_W, _H), Image.BILINEAR)
    ycc = im.convert("YCbCr")
    ys, cbs, crs = (list(b.getdata()) for b in ycc.split())

    n = len(ys)
    brilho = sum(ys) / n
    contraste = (sum((y - brilho) ** 2 for y in ys) / n) ** 0.5
    frac_escuro = sum(1 for y in ys if y <= _ESCURO_Y) / float(n)

    # colunas (para a barra lateral) -- fracao de pixels pretos por coluna
    cols = [sum(1 for v in ys[x::_W] if v <= _BARRA_Y_MAX) / float(_H)
            for x in range(_W)]
    medias = [sum(ys[x::_W]) / float(_H) for x in range(_W)]
    barra_esq = _largura_barra(cols, medias)
    barra_dir = _largura_barra(cols[::-1], medias[::-1])

    # croma: ignora as barras e os pixels pretos/estourados
    x0 = int(barra_esq * _W)
    x1 = _W - int(barra_dir * _W)
    idx = [i for i in range(n)
           if x0 <= i % _W < x1 and _Y_MIN < ys[i] < _Y_MAX]
    if len(idx) < n * 0.05:
        croma = croma_rel = frac_cor = 0.0
    else:
        k = float(len(idx))
        mcb = sum(cbs[i] for i in idx) / k
        mcr = sum(crs[i] for i in idx) / k
        croma = sum(((cbs[i] - 128) ** 2 + (crs[i] - 128) ** 2) ** 0.5 for i in idx) / k
        rel = [((cbs[i] - mcb) ** 2 + (crs[i] - mcr) ** 2) ** 0.5 for i in idx]
        croma_rel = sum(rel) / k
        frac_cor = sum(1 for r in rel if r > _COR_PIXEL) / k

    return {
        "croma": round(croma, 2),
        "croma_rel": round(croma_rel, 2),
        "frac_cor": round(frac_cor, 4),
        "brilho": round(brilho, 1),
        "contraste": round(contraste, 1),
        "frac_escuro": round(frac_escuro, 3),
        "barra_esq": round(barra_esq, 3),
        "barra_dir": round(barra_dir, 3),
    }


def classificar(m, limiares=None):
    """m: saida de analisar(). Devolve 'sem_video' | 'pb' | 'cor'."""
    lim = limiares or carregar_limiares()
    # Tela "NO VIDEO"/logo do fabricante e ruido de canal sem sinal tambem
    # nao tem cor: precisam sair antes do teste de croma.
    if (m["brilho"] < lim["brilho_min"] or m["contraste"] < lim["contraste_min"]
            or m.get("frac_escuro", 0) > lim["escuro_max"]):
        return "sem_video"
    if m["croma_rel"] <= lim["croma_rel_max"] and m["frac_cor"] <= lim["frac_cor_max"]:
        return "pb"
    return "cor"


def tem_barra(m, limiares=None):
    """Faixa preta so de UM lado (a do defeito). Dos dois lados e moldura
    4:3 normal (pillarbox), nao conta."""
    lim = limiares or carregar_limiares()
    if m["barra_esq"] >= 0.5:          # quadro quase todo preto: nao e barra
        return False
    e, d = m["barra_esq"] >= lim["barra_min"], m["barra_dir"] >= lim["barra_min"]
    return (e and not d) or (e and m["barra_esq"] >= 2 * m["barra_dir"])


def avaliar(img, limiares=None):
    """Atalho: metricas + classe + barra."""
    lim = limiares or carregar_limiares()
    m = analisar(img)
    m["classe"] = classificar(m, lim)
    m["barra"] = tem_barra(m, lim)
    return m


# ---------------------------------------------------------------------------
# Aprendizado: limiar que melhor separa as amostras rotuladas
# ---------------------------------------------------------------------------

def _melhor_corte(pb, cor):
    """Valor que separa as listas (pb abaixo, cor acima) com menos erros;
    entre cortes empatados fica o do meio do vao. Devolve (corte, erros)."""
    if not pb or not cor:
        return None, 0
    cands = sorted(set(pb + cor))
    melhor = None
    for i, c in enumerate(cands):
        prox = cands[i + 1] if i + 1 < len(cands) else c
        corte = (c + prox) / 2.0
        erros = sum(1 for v in pb if v > corte) + sum(1 for v in cor if v <= corte)
        if melhor is None or erros < melhor[1]:
            melhor = (corte, erros)
    return round(melhor[0], 4), melhor[1]


def calibrar(amostras, base=None):
    """amostras: lista de (metricas, rotulo), rotulo 'pb' | 'cor' | 'sem_video'.
    pb x cor ajustam croma_rel_max/frac_cor_max; sem_video escuro ajusta
    escuro_max. Devolve (limiares, relatorio)."""
    lim = dict(base or carregar_limiares())
    pb = [m for m, r in amostras if r == "pb"]
    cor = [m for m, r in amostras if r == "cor"]
    sv = [m for m, r in amostras if r == "sem_video"]
    rel = {"pb": len(pb), "cor": len(cor), "sem_video": len(sv)}
    c, e = _melhor_corte([m["croma_rel"] for m in pb], [m["croma_rel"] for m in cor])
    if c is not None:
        lim["croma_rel_max"] = c
        rel["erros_croma_rel"] = e
    # frac_cor: teto = maior valor visto entre os P/B, com folga, mas abaixo
    # do menor colorido que passaria pelo corte de croma
    if pb:
        teto = max(m["frac_cor"] for m in pb) * 1.5 + 0.005
        cor_baixo = [m["frac_cor"] for m in cor if m["croma_rel"] <= lim["croma_rel_max"]]
        if cor_baixo:
            teto = min(teto, min(cor_baixo) * 0.9)
        lim["frac_cor_max"] = round(max(teto, 0.001), 4)
    # escuro_max: separa as telas pretas (sem_video) das imagens validas;
    # so mexe se houver sem_video escuro rotulado (os chapados claros saem
    # pelo contraste e nao servem de referencia aqui)
    sv_esc = [m["frac_escuro"] for m in sv if m["frac_escuro"] > 0.3]
    if sv_esc and (pb or cor):
        c, e = _melhor_corte([m["frac_escuro"] for m in pb + cor], sv_esc)
        if c is not None:
            lim["escuro_max"] = c
            rel["erros_escuro"] = e
    acertos = sum(1 for m, r in amostras if classificar(m, lim) == r)
    rel["acerto"] = "%d/%d" % (acertos, len(amostras))
    return lim, rel


def salvar_limiares(lim, relatorio, caminho=None):
    from datetime import datetime
    caminho = caminho or ARQ_LIMIARES
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump({"limiares": lim, "relatorio": relatorio,
                   "calibrado_em": datetime.now().isoformat(timespec="seconds")},
                  f, ensure_ascii=False, indent=2)
