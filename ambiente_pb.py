# -*- coding: utf-8 -*-
"""
ambiente_pb.py -- diz se a imagem de um canal P/B e de AMBIENTE INTERNO (sala
com a luz apagada: o IR ligado e normal) ou EXTERNO (com luz do dia o P/B e
defeito). Usado pela rodada P/B (app/pb_auto.py) so nos canais que sairam P/B.

Modelo: CLIP ViT-B/32 (OpenAI) em ONNX quantizado, "zero-shot": compara a
imagem com frases de ambientes internos e externos. Arquivos (fora do git,
~155 MB) em instance/modelos/clip/:
  vision_model_quantized.onnx, text_model_quantized.onnx, tokenizer.json
  (Hugging Face: Xenova/clip-vit-base-patch32, pasta onnx/ + tokenizer.json)
Pacotes: onnxruntime, tokenizers, numpy. Sem eles ou sem os arquivos,
nota_externo() devolve None e o canal conta como P/B normal (nada some).

Calibrado em 03/12/2026 com as 150 miniaturas da 1a rodada (82 internas,
68 externas, rotuladas a olho): corte 0,34 tira 53 internas e 1 externa (nota por imagem, lote de 3 recortes: o modelo quantizado varia um pouco com o tamanho do lote).
Erra para o lado de MOSTRAR: corredor externo e patio coberto ficam perto do
corte. A correcao manual (dvr_canal_pb.ambiente_manual) sempre vence.
"""
import os
import threading

_RAIZ = os.path.dirname(os.path.abspath(__file__))
PASTA_MODELO = os.path.join(_RAIZ, "instance", "modelos", "clip")

CORTE_INTERNO = 0.34          # nota_externo <= isto -> interno

_PREFIXO = "a black and white security camera photo of "
FRASES_INTERNO = [
    "an indoor room", "a corridor inside a building", "a classroom",
    "a storage room with boxes", "an office", "a dark room lit by infrared",
    "a staircase inside a building", "a gym",
]
FRASES_EXTERNO = [
    "an outdoor area", "a street with cars", "a highway", "a garden with trees and plants",
    "a school courtyard", "a parking lot", "the outside of a building", "a sidewalk",
    "an outdoor corridor along the side of a building", "a covered patio open to the outside",
    "a narrow alley next to a wall", "a backyard with junk and debris",
    "a building entrance with a garden",
]

_MEDIA = (0.48145466, 0.4578275, 0.40821073)
_DESVIO = (0.26862954, 0.26130258, 0.27577711)

_lock = threading.Lock()
_estado = {"carregado": False, "sessao": None, "textos": None, "erro": None}


def _carregar():
    """Carrega uma vez (thread-safe). Os embeddings das frases saem do modelo
    de texto, que e descartado em seguida (so o de imagem fica na memoria)."""
    with _lock:
        if _estado["carregado"]:
            return _estado["sessao"] is not None
        _estado["carregado"] = True
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer
            op = ort.SessionOptions()
            op.intra_op_num_threads = 2          # nao tomar a CPU do servidor
            op.inter_op_num_threads = 1
            prov = ["CPUExecutionProvider"]
            tok = Tokenizer.from_file(os.path.join(PASTA_MODELO, "tokenizer.json"))
            txt = ort.InferenceSession(os.path.join(PASTA_MODELO, "text_model_quantized.onnx"),
                                       op, providers=prov)
            ids = []
            for f in FRASES_INTERNO + FRASES_EXTERNO:
                e = tok.encode(_PREFIXO + f).ids[:77]
                ids.append(e + [49407] * (77 - len(e)))
            t = txt.run(None, {"input_ids": np.array(ids, dtype=np.int64)})[0]
            del txt
            _estado["textos"] = t / np.linalg.norm(t, axis=1, keepdims=True)
            _estado["sessao"] = ort.InferenceSession(
                os.path.join(PASTA_MODELO, "vision_model_quantized.onnx"), op, providers=prov)
        except Exception as e:                   # sem pacote / sem arquivo
            _estado["erro"] = "%s: %s" % (type(e).__name__, e)
            _estado["sessao"] = None
        return _estado["sessao"] is not None


def disponivel():
    return _carregar()


def erro():
    _carregar()
    return _estado["erro"]


def _recortes(im):
    """3 quadrados 224x224 (esquerda, centro, direita) da imagem 16:9: o
    recorte central sozinho perde as laterais (muro, rua, janela)."""
    from PIL import Image
    im = im.convert("RGB")
    w, h = im.size
    im = im.resize((max(224, round(w * 224.0 / h)), 224), Image.BICUBIC)
    w = im.size[0]
    return [im.crop((x, 0, x + 224, 224)) for x in (0, (w - 224) // 2, w - 224)]


def nota_externo(img):
    """img: PIL.Image ou caminho. 0 = certamente interno, 1 = externo.
    None se o modelo nao estiver disponivel ou a imagem falhar."""
    if not _carregar():
        return None
    try:
        import numpy as np
        from PIL import Image
        if not isinstance(img, Image.Image):
            with Image.open(img) as im:
                img = im.copy()
        med, dev = np.array(_MEDIA, np.float32), np.array(_DESVIO, np.float32)
        x = np.stack([((np.asarray(c, np.float32) / 255.0 - med) / dev).transpose(2, 0, 1)
                      for c in _recortes(img)]).astype(np.float32)
        v = _estado["sessao"].run(None, {"pixel_values": x})[0]
        v = v / np.linalg.norm(v, axis=1, keepdims=True)
        v = v.mean(axis=0)
        v = v / np.linalg.norm(v)
        lg = 100.0 * (_estado["textos"] @ v)
        p = np.exp(lg - lg.max())
        p /= p.sum()
        return round(float(p[len(FRASES_INTERNO):].sum()), 3)
    except Exception:
        return None


def e_interno(nota):
    return nota is not None and nota <= CORTE_INTERNO
