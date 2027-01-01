# -*- coding: utf-8 -*-
"""agente_plano: o que o agente de lote corrige e o que so informa. Sem rede: python testar/test_agente_plano.py"""
import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(RAIZ, "ferramentas"), RAIZ]
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import corrigir_dvr  # noqa: E402
from agente_plano import Leitura, nome_canal_seguro, nome_dvr_seguro, planejar  # noqa: E402


def leitura(*difs, **k):
    padrao = dict(jfl=False, modelo="iDS-7204HGHI-M1/CVBS", firmware="V4.70.160", nome_dvr="CA - 1",
                  nome_esperado="CA - 1", difs=tuple((i, None, v) for i, v in difs), nomes={1: "Camera 01", 2: "SEM CAMERA"},
                  com_video={1: True, 2: False}, smart={1: True, 2: True}, movimento={1: True, 2: True})
    return Leitura(**{**padrao, **k})


def acoes(*difs, **k):
    return planejar(leitura(*difs, **k)).acoes


def test_gerais():
    assert acoes(("ntp.servidor", "a.ntp.br"), ("ntp.intervalo_min", "60"), ("ddns", "true"), ("p2p", "true")) == (
        "ntp", "p2p-off", "ddns-off")
    assert acoes(("excecao.hd_erro", "som (padrao central+som)")) == ("gatilho=diskerror:beep+center",)
    assert acoes(("idioma", "English")) == ("idioma=Portuguese",)
    assert acoes(("idioma", "(sem rota)")) == () and acoes(("ddns", None)) == () and acoes(("hd.sobrescrever", "false")) == ()


def test_sensibilidade_nunca_vira_acao():
    p = planejar(leitura(("c1.movimento.sensib", "40 (ALERTA: abaixo de 50%)")))
    assert p.acoes == () and "40" in p.pendencias[0]


def test_video_loss():
    assert acoes(("c1.videoloss", "desligado"), ("c2.videoloss", "ligado")) == ("videoloss-off=2", "videoloss-on=1")
    assert acoes(("c1.videoloss", "desligado"), com_video={1: False}) == ()     # sem video: tem camera?
    assert acoes(("c1.videoloss", "desligado"), com_video={1: None}) == ()
    assert acoes(("c2.videoloss", "ligado"), com_video={2: True}) == ()       # SEM CAMERA com imagem


def test_gravacao():
    evento = ("c1.grav_principal", "ON 7 blocos 24h AllEvent")
    assert acoes(evento) == ("gravacao=1",)
    assert acoes(evento, firmware="V4.30.203") == () and acoes(evento, movimento={1: False}) == ()
    assert acoes(("c1.grav_principal", "off")) == () and acoes(("c1.grav_principal", "ON 7 blocos 24h CMR")) == ()


def test_h265plus_e_taxa():
    p = planejar(leitura(("c1.principal.h265plus", "false"), ("c1.principal.bitrate", "1024 (padrao 1536)"), smart={1: False}))
    assert p.acoes == ("h265plus=1",) and p.depois_do_reinicio == ("media=1",) and p.pendencias == ()
    assert acoes(("c1.principal.bitrate", "1024 (padrao 1536)")) == ("media=1",)
    assert acoes(("c1.principal.h265plus", None)) == ()
    assert acoes(("c1.principal.tipo_taxa", "CBR (padrao VBR)")) == ("vbr=1", "media=1")
    assert acoes(("c1.principal.tipo_taxa", "CBR (padrao VBR)"), smart={1: False}) == ("vbr=1",)
    assert acoes(("c1.osd.fonte", "1")) == ()
    assert acoes(("c1.principal.fps", "25 (padrao 12)")) == ()


def test_nomes():
    assert nome_canal_seguro("CAM 1", 1) and nome_canal_seguro("Camera 1", 1)
    assert not nome_canal_seguro("CAM 2", 1) and not nome_canal_seguro("RECEPCAO", 1) and not nome_canal_seguro("", 1)
    assert acoes(("c1.nome", "x"), nomes={1: "CAM 1"}) == ("nome-canal=1:Camera 01",)
    assert acoes(("c1.nome", "x"), nomes={1: "CAM 1"}, com_video={1: False}) == ()
    assert acoes(("c2.nome", "x"), nomes={2: "Sem Camera"}) == ("nome-canal=2:SEM CAMERA",)
    assert acoes(nome_dvr="Embedded Net DVR", nome_esperado="") == ()          # cliente vazio
    assert nome_dvr_seguro("Embedded Net DVR", "CA - 1") and nome_dvr_seguro("CB - 63A", "CB - 63 A")
    assert nome_dvr_seguro("42 - CC", "CC - 42")
    assert not nome_dvr_seguro("CENTRAL X - 126", "CB - 126") and not nome_dvr_seguro("", "CA - 1")
    assert not nome_dvr_seguro("CD - 1025 D", "CD - 1025 C")


def test_firmware_so_informa():
    p = planejar(leitura(("ddns", "true"), firmware="V3.4.1"))
    assert p.acoes == () and len(p.pendencias) == 2


def test_toda_acao_e_aceita_pelo_corretor():
    canal = {"principal.audio": "true", "principal.codec": "H.264 (padrao H.265)", "principal.fps": "25 (padrao 15)",
             "principal.tipo_taxa": "CBR (padrao VBR)", "principal.bitrate": "1 (padrao 1536)", "principal.h265plus": "false",
             "osd.dia_semana": "false", "osd.data": "MM DD YYYY", "osd.fonte": "32*32", "nome": "x", "videoloss": "desligado",
             "grav_principal": "ON 7 blocos 24h AllEvent"}
    geral = {"ntp.porta": "1", "idioma": "English", "ddns": "true", "p2p": "true", "regiao": "(nao definida)",
             "hora.fuso_cidade": "UTC-04", "excecao.disco_cheio": "som", "excecao.gravacao_falha": "nenhuma"}
    p = planejar(leitura(*geral.items(), *((f"c1.{i}", v) for i, v in canal.items()), nomes={1: "CAM 1"}, nome_dvr="DVR"))
    assert len(p.acoes) == len(canal) + len(geral) + 1, p   # + nome do DVR
    for a in (*p.acoes, *p.depois_do_reinicio):
        corrigir_dvr.ler_acao(a)


if __name__ == "__main__":
    for nome, f in list(globals().items()):
        if nome.startswith("test_"):
            f()
            print("ok", nome)
