# -*- coding: utf-8 -*-
"""checar_config: canal listado pelo DVR mas sem stream nao vira diferenca falsa.
Rodar da raiz, sem rede: python testar/test_checar_config_sem_stream.py"""
import os
import sys

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _RAIZ)
sys.path.insert(0, os.path.join(_RAIZ, "ferramentas"))

os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import checar_config as cc  # noqa: E402

STREAMS = "".join(f'<StreamingChannel version="1.0"><id>{n}0{s}</id></StreamingChannel>'
                  for n in (1, 2, 3, 4) for s in (1, 2))


def test_canais_fora_da_lista_de_streams():
    assert cc._canais_sem_stream(STREAMS, range(1, 9)) == [5, 6, 7, 8]


def test_dvr_com_todos_os_streams_nao_isenta_ninguem():
    assert cc._canais_sem_stream(STREAMS, range(1, 5)) == []


def test_canal_de_dois_digitos():
    streams = "<StreamingChannel><id>1601</id></StreamingChannel>"
    assert cc._canais_sem_stream(streams, [15, 16]) == [15]


def test_leitura_de_streams_falhou_nao_esconde_diferenca():
    assert cc._canais_sem_stream("", range(1, 9)) == []


def test_so_itens_de_video_ficam_na():
    canal = {"osd.data": None, "movimento": None, "movimento.sensib": None, "principal.fps": None,
             "nome": "x", "videoloss": "y", "grav_principal": "z"}
    novo = cc._sem_itens_de_video(canal)
    na = cc.rpc2.NA
    assert novo == {"osd.data": na, "movimento": na, "movimento.sensib": na, "principal.fps": na,
                    "nome": "x", "videoloss": "y", "grav_principal": "z"}
    assert canal["osd.data"] is None   # original intacto


def test_movimento_desligado_so_passa_sem_camera_e_sem_sinal():
    mv, canal = "<enabled>false</enabled>", "<name>{}</name><resDesc>{}</resDesc>"
    assert cc._movimento(canal.format("SEM CAMERA", "NO VIDEO"), mv) == cc.rpc2.NA
    assert cc._movimento(canal.format("SEM CAMERA", "1080P30 Lite"), mv) == "false"   # tem imagem: cobra
    assert cc._movimento(canal.format("Camera 07", "NO VIDEO"), mv) == "false"


if __name__ == "__main__":
    for nome, fn in list(globals().items()):
        if nome.startswith("test_"):
            fn()
            print("ok ", nome)
