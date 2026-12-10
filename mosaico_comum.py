# -*- coding: utf-8 -*-
"""
mosaico_comum.py -- padrao unico de mosaico do Hermes.

Existe para o bot e os scripts standalone nao divergirem de formato. O bot.py
nao pode ser importado (o `_garantir_instancia_unica()` no topo levanta
SystemExit se o servico do bot estiver rodando), entao sem este modulo cada
script duplicaria a montagem do mosaico e o image_bank voltaria a ter dois
padroes misturados -- exatamente a bagunca que o repovoamento esta limpando.

Padrao: celula 640x360 (16:9), stretch, JPEG q92 4:4:4.

Por que 640x360 e nao 480x360 nem 960x540:
  - 16:9 e a geometria real de exibicao dos DVRs do parque. Hikvision em
    "1080p Lite" entrega 960x1080 com SAR 2:1 -- pixel anamorfico cujo AR de
    exibicao e 16:9. Esticar para celula 16:9 nao distorce: desanamorfoseia.
    O 480x360 (4:3) e que achatava 33%.
  - O Telegram reduz a foto no servidor, teto de 2560 px no lado maior
    (verificado ao vivo). Com grade 4x4, 4 x 640 = 2560 bate exatamente no
    teto: nada e descartado e a reducao e razao inteira. Celula maior
    (960x540, 1280x720) e jogada fora na reducao e chega PIOR, gastando o
    dobro dos bytes.

Medido na unidade 2034 (16 canais), contra mosaico lossless na geometria
entregue: 640x360 q92 = 53,1 dB / 465 KB | 1280x720 q92 = 50,9 dB / 1095 KB
| 480x360 q85 = 39,0 dB / 322 KB. Ver ferramentas/testar_mosaico.py para reproduzir.
"""
import math
from io import BytesIO

from PIL import Image, ImageDraw

THUMB_W = 640
THUMB_H = 360
MOSAICO_JPEG_Q = 92
MOSAICO_SUBSAMPLING = 0   # 4:4:4 -- preserva crominancia do OSD e das placas

# Dimensoes que a celula antiga (achatada) produzia, usadas para reconhecer
# print legado: grade N x M de celulas 480x360 sempre da um arquivo 4:3.
CELULA_ANTIGA_W = 480
CELULA_ANTIGA_H = 360


def obter_filtro_video():
    """Filtro -vf do ffmpeg. Stretch para a celula: em fonte anamorfica isso
    desanamorfoseia, em fonte 16:9 e um downscale proporcional."""
    return f"scale={THUMB_W}:{THUMB_H}"


def imagem_erro(texto="SEM IMAGEM"):
    img = Image.new("RGB", (THUMB_W, THUMB_H), color=(20, 20, 20))
    draw = ImageDraw.Draw(img)
    draw.multiline_text((20, 20), texto, fill=(255, 255, 255), spacing=8)
    return img


def obter_grade_mosaico(n):
    if n <= 1:
        return 1, 1
    if n <= 4:
        return 2, 2
    if n <= 9:
        return 3, 3
    if n <= 16:
        return 4, 4
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    return cols, rows


def combinar_mosaico(imagens: list) -> BytesIO:
    # A rotina noturna insere None nos canais sem gravacao
    # (imagens_pil.append(None)) e isso estourava AttributeError no resize
    # abaixo, derrubando o mosaico inteiro quando UM canal falhava.
    imagens = [img if img is not None else imagem_erro("SEM IMAGEM")
               for img in imagens]
    n = len(imagens)
    cols, rows = obter_grade_mosaico(n)
    mosaico = Image.new("RGB", (cols * THUMB_W, rows * THUMB_H), color=(0, 0, 0))
    for i, img in enumerate(imagens):
        mosaico.paste(img.resize((THUMB_W, THUMB_H)),
                      ((i % cols) * THUMB_W, (i // cols) * THUMB_H))
    output = BytesIO()
    output.name = "mosaico.jpg"
    # Qualidade fixa: a celula de 640x360 ja limita o tamanho, nao precisa
    # degradar conforme a contagem de canais como o escalonado 85/75/65 fazia.
    mosaico.save(output, format="JPEG", quality=MOSAICO_JPEG_Q,
                 subsampling=MOSAICO_SUBSAMPLING, optimize=True)
    output.seek(0)
    return output


# Rodape informativo que a rotina noturna cola embaixo do mosaico
RODAPE_NOTURNA_H = 28


def grades_possiveis(max_canais=64):
    """
    Todas as grades que obter_grade_mosaico() consegue produzir. Necessario para
    nao confundir formato antigo com formato novo.

    Exemplo do problema: 1920x1080 e divisivel por 480x360, dando grade 4x3 --
    mas o bot NUNCA monta 4x3 (ate 9 canais e 3x3, ate 16 e 4x4). Um arquivo
    1920x1080 e na verdade o formato NOVO de 3x3 (3 x 640 = 1920, 3 x 360 = 1080),
    ja correto. Sem esta checagem ele seria re-esticado para 2560x1080, estragando
    um print bom.
    """
    return {obter_grade_mosaico(n) for n in range(1, max_canais + 1)}


def detectar_formato_antigo(largura, altura):
    """
    Reconhece a assinatura do mosaico achatado e devolve (cols, rows, rodape_h),
    ou None se nao for um mosaico do bot no formato antigo.

    Duas variantes:
      - print_antigo   : grade exata de celulas 480x360 (AR global 4:3)
      - imagem_noturna : idem + 28 px de rodape (960x748, 1440x1108, ...)

    Imagem enviada manualmente (indexacao_manual_admin) tem dimensao arbitraria
    e normalmente nao casa -- mas a coincidencia e possivel, entao quem chama
    deve filtrar tambem por `origem`.
    """
    if largura <= 0 or altura <= 0 or largura % CELULA_ANTIGA_W:
        return None
    cols = largura // CELULA_ANTIGA_W
    validas = grades_possiveis()
    for rodape in (0, RODAPE_NOTURNA_H):
        util = altura - rodape
        if util <= 0 or util % CELULA_ANTIGA_H:
            continue
        rows = util // CELULA_ANTIGA_H
        if (cols, rows) in validas:
            return cols, rows, rodape
    return None


def eh_formato_antigo(largura, altura):
    """Somente a variante sem rodape (print_antigo)."""
    fmt = detectar_formato_antigo(largura, altura)
    return bool(fmt) and fmt[2] == 0


def reesticar_mosaico_antigo(img):
    """
    Corrige a GEOMETRIA de um mosaico achatado sem tocar no DVR: cada celula
    480x360 volta a 640x360, devolvendo o AR 16:9 correto.

    Nao recupera o detalhe horizontal perdido na captura original -- 480 px de
    informacao real ficam esticados em 640. Serve para o print deixar de sair
    deformado enquanto a recaptura nao consegue substituir, e para as unidades
    que nunca vao ficar completas.

    Se houver rodape, ele e recolocado SEM esticar na horizontal (colado a
    esquerda numa faixa nova mais larga) -- esticar deformaria o texto.

    Devolve None se a imagem nao tem a assinatura do formato antigo.
    """
    fmt = detectar_formato_antigo(img.width, img.height)
    if not fmt:
        return None
    cols, rows, rodape = fmt

    novo = Image.new("RGB", (cols * THUMB_W, rows * THUMB_H + rodape), color=(0, 0, 0))
    for r in range(rows):
        for c in range(cols):
            cel = img.crop((c * CELULA_ANTIGA_W, r * CELULA_ANTIGA_H,
                            (c + 1) * CELULA_ANTIGA_W, (r + 1) * CELULA_ANTIGA_H))
            novo.paste(cel.resize((THUMB_W, THUMB_H), Image.LANCZOS),
                       (c * THUMB_W, r * THUMB_H))
    if rodape:
        faixa = Image.new("RGB", (cols * THUMB_W, rodape), (10, 10, 10))
        faixa.paste(img.crop((0, rows * CELULA_ANTIGA_H, img.width, img.height)), (0, 0))
        novo.paste(faixa, (0, rows * THUMB_H))
    return novo


def classificar_celulas(img, cols=None, rows=None, canais=None,
                        limiar_escuro=32, fracao=0.90):
    """
    Classifica cada celula de um mosaico ja gravado.

    Tres coisas diferentes produzem celula escura, e confundi-las leva a
    conclusao errada sobre o print estar incompleto:

      falha_captura -- placeholder imagem_erro() do proprio bot: fundo RGB
                       (20,20,20) chapado e texto branco no CANTO SUPERIOR
                       ESQUERDO (draw em (20,20)). E o unico caso que significa
                       print defeituoso.
      sem_video     -- tela do DVR para canal sem camera: praticamente preta com
                       o aviso "NO VIDEO" no CENTRO. A captura FUNCIONOU; e
                       registro valido do estado do canal.
      padding       -- celula sobrando da grade: DVR de 8 canais em grade 3x3
                       deixa a nona celula preta. Normal, nao e defeito.

    A distincao entre falha_captura e sem_video sai da POSICAO do conteudo
    claro: canto superior esquerdo (bot) contra centro (DVR).

    Devolve dict com as contagens, ou None se a grade nao for dedutivel.
    """
    if cols is None or rows is None:
        fmt = detectar_formato_antigo(img.width, img.height)
        if fmt:
            cols, rows, _ = fmt
        elif img.width % THUMB_W == 0 and img.height % THUMB_H == 0:
            cols, rows = img.width // THUMB_W, img.height // THUMB_H
        else:
            return None
    cw, ch = img.width // cols, img.height // rows
    if cw <= 0 or ch <= 0:
        return None

    total_celulas = cols * rows
    uteis = total_celulas if not canais else min(int(canais), total_celulas)
    cinza = img.convert("L")
    r_ = {"ok": 0, "falha_captura": 0, "sem_video": 0, "padding": 0,
          "canais_falhos": []}

    for i in range(total_celulas):
        c, lin = i % cols, i // cols
        if i >= uteis:
            r_["padding"] += 1
            continue
        cel = cinza.crop((c * cw, lin * ch, (c + 1) * cw, (lin + 1) * ch)).resize((64, 36))
        px = cel.load()
        escuros = claros_topo_esq = claros_centro = 0
        for y in range(36):
            for x in range(64):
                v = px[x, y]
                if v <= limiar_escuro:
                    escuros += 1
                elif v >= 110:
                    # topo-esquerdo = terco superior e metade esquerda
                    if y < 12 and x < 32:
                        claros_topo_esq += 1
                    elif 8 <= y < 30 and 10 <= x < 54:
                        claros_centro += 1
        if escuros / (64 * 36) <= fracao:
            r_["ok"] += 1
            continue
        # Celula escura: decide pela posicao do conteudo claro
        if claros_topo_esq > claros_centro:
            r_["falha_captura"] += 1
            r_["canais_falhos"].append(i + 1)
        else:
            r_["sem_video"] += 1
    return r_


def contar_celulas_vazias(img, cols=None, rows=None, canais=None):
    """Compatibilidade: so as celulas que indicam FALHA DE CAPTURA."""
    r_ = classificar_celulas(img, cols, rows, canais)
    return None if r_ is None else r_["falha_captura"]


def salvar_jpeg(img) -> bytes:
    """Grava no padrao do projeto (q92, 4:4:4). Usar sempre isto em vez de
    img.save(buf, 'JPEG') -- sem quality explicito o Pillow usa 75 com 4:2:0."""
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=MOSAICO_JPEG_Q,
             subsampling=MOSAICO_SUBSAMPLING, optimize=True)
    return buf.getvalue()
