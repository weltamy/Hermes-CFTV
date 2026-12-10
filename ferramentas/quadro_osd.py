# -*- coding: utf-8 -*-
"""
quadro_osd.py -- captura 1 quadro do stream PRINCIPAL de um canal e recorta a
area do menu OSD da camera, para LER o menu enquanto se navega por PTZ/iris.
No mosaico (substream) as letras do OSD ficam ilegiveis; no principal da para
ler "Resolucao 1080P TVI" e o cursor ">".

Uso (de qualquer pasta):
  python ferramentas/quadro_osd.py <codigo_dvr> <canal> [saida.jpg] [--inteiro]

Familia ISAPI (Hikvision/JFL): /Streaming/Channels/<canal>01. So le imagem.
"""
import os
import sys
from urllib.parse import quote

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _RAIZ)
os.chdir(_RAIZ)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(_RAIZ, ".env"))
except ImportError:
    pass


def capturar(codigo, canal, saida, inteiro=False):
    import dvr_tools
    from app.pb_auto import capturar_frame
    from PIL import Image
    d = dvr_tools.carregar_dvr(codigo)
    if not d:
        return "dvr_nao_encontrado"
    ffmpeg = os.environ.get("FFMPEG_BIN") or "ffmpeg"
    motivo = "sem_senha"
    for senha in list(d["fila_senhas"])[:3]:
        url = "rtsp://%s:%s@%s:%s/Streaming/Channels/%d01" % (
            quote(d["usuario"] or "", safe=""), quote(senha or "", safe=""),
            d["ip"], d["rtsp_port"], int(canal))
        motivo = capturar_frame(ffmpeg, url, saida)
        if motivo == "ok":
            if not inteiro:
                im = Image.open(saida)
                w, h = im.size
                # o menu fica no centro; a faixa 30-85% da altura pega do
                # "Formato Video" ao "Sair" e a tela de confirmacao
                im.crop((int(w * .2), int(h * .3), int(w * .8), int(h * .85))).save(saida)
            break
        if motivo != "auth":
            break
    return motivo


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) < 2:
        sys.exit(__doc__)
    saida = os.path.abspath(args[2]) if len(args) > 2 else os.path.join(
        _RAIZ, "instance", "osd_%s_c%s.jpg" % (args[0].replace(" ", ""), args[1]))
    r = capturar(args[0], args[1], saida, "--inteiro" in sys.argv)
    print(r, saida if r == "ok" else "")
