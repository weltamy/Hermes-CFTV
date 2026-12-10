# -*- coding: utf-8 -*-
"""Detector de canal preto e branco (canal_pb) -- sem rede, imagens sinteticas.
Rodar da raiz:  python testar/test_canal_pb.py"""
import os, random, sys, tempfile
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
from PIL import Image, ImageDraw
import canal_pb as P

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:58s} {info}")
    if not cond: falhas.append(nome)

LIM = dict(P.LIMIARES_PADRAO)     # independe do instance/pb_limiares.json
W, H = 704, 480
rnd = random.Random(7)

def cena(cor=True, tinta=(0, 0, 0)):
    """Cena com textura: blocos de cor (ou cinza) + ruido leve + OSD branco."""
    im = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(im)
    for y in range(0, H, 40):
        for x in range(0, W, 44):
            v = rnd.randint(60, 200)
            if cor:
                c = (v, rnd.randint(60, 200), rnd.randint(60, 200))
            else:
                c = (v, v, v)
            c = tuple(max(0, min(255, a + t)) for a, t in zip(c, tinta))
            d.rectangle((x, y, x + 43, y + 39), fill=c)
    d.text((20, 15), "03-12-2026 Qui 12:27:42", fill=(255, 255, 255))
    d.text((W - 120, H - 30), "Camera 02", fill=(255, 255, 255))
    return im

def com_barra(im, larg=45, nivel=29):
    im = im.copy()
    ImageDraw.Draw(im).rectangle((0, 0, larg - 1, H), fill=(nivel, nivel, nivel))
    ImageDraw.Draw(im).text((20, 15), "03-12-2026", fill=(255, 255, 255))  # OSD por cima
    return im

def degrade(im, larg=60):
    """Sombra que escurece ate a borda, sem degrau (fator 0,1 -> 1,0)."""
    im = im.copy()
    px = im.load()
    for x in range(larg):
        f = 0.1 + 0.9 * x / larg
        for y in range(H):
            r, g, b = px[x, y]
            px[x, y] = (int(r * f), int(g * f), int(b * f))
    return im

def tela_logo():
    im = Image.new("RGB", (W, H), (5, 5, 5))
    d = ImageDraw.Draw(im)
    d.rectangle((180, 200, 520, 260), fill=(200, 20, 30))      # logo vermelho
    d.text((20, 15), "03-12-2026 Qui 12:27:25", fill=(255, 255, 255))
    d.text((W - 140, H - 30), "SEM CAMERA", fill=(255, 255, 255))
    return im

def ruido_escuro():
    im = Image.new("RGB", (W, H))
    im.putdata([(v, v, v) for v in (rnd.randint(0, 60) for _ in range(W * H))])
    return im

print("\n== classificacao ==")
a = P.avaliar(cena(True), LIM)
ok(a["classe"] == "cor", "cena colorida -> cor", "croma_rel=%s" % a["croma_rel"])
a = P.avaliar(cena(False), LIM)
ok(a["classe"] == "pb", "cena cinza -> pb", "croma_rel=%s" % a["croma_rel"])
a = P.avaliar(cena(False, tinta=(-6, 8, -6)), LIM)
ok(a["classe"] == "pb", "P/B esverdeado (cabo analogico) -> pb", "croma=%s rel=%s" % (a["croma"], a["croma_rel"]))
ok(P.avaliar(Image.new("RGB", (W, H), (0, 0, 0)), LIM)["classe"] == "sem_video", "tela preta -> sem_video")
ok(P.avaliar(Image.new("RGB", (W, H), (52, 52, 52)), LIM)["classe"] == "sem_video", "cinza chapado -> sem_video")
a = P.avaliar(tela_logo(), LIM)
ok(a["classe"] == "sem_video", "logo HIKVISION / SEM CAMERA -> sem_video", "escuro=%s" % a["frac_escuro"])
a = P.avaliar(ruido_escuro(), LIM)
ok(a["classe"] == "sem_video", "ruido escuro sem sinal -> sem_video", "escuro=%s" % a["frac_escuro"])

print("\n== barra lateral ==")
a = P.avaliar(com_barra(cena(False)), LIM)
ok(a["classe"] == "pb" and a["barra"], "P/B com faixa preta a esquerda -> barra", "esq=%s" % a["barra_esq"])
ok(abs(a["barra_esq"] - 45 / W) < 0.015, "largura da barra ~6%", "esq=%s" % a["barra_esq"])
a = P.avaliar(cena(False), LIM)
ok(not a["barra"], "P/B sem faixa -> sem barra")
a = P.avaliar(degrade(cena(True)), LIM)
ok(not a["barra"], "sombra em degrade na borda -> sem barra", "esq=%s" % a["barra_esq"])
im = com_barra(cena(True)); ImageDraw.Draw(im).rectangle((W - 45, 0, W, H), fill=(29, 29, 29))
ok(not P.avaliar(im, LIM)["barra"], "faixas dos dois lados (4:3) -> sem barra")
ok(not P.avaliar(Image.new("RGB", (W, H), (0, 0, 0)), LIM)["barra"], "quadro todo preto -> sem barra")

print("\n== aprendizado ==")
amostras = ([(P.analisar(cena(True)), "cor") for _ in range(6)]
            + [(P.analisar(cena(False)), "pb") for _ in range(6)]
            + [(P.analisar(tela_logo()), "sem_video")])
lim, rel = P.calibrar(amostras, LIM)
ok(rel["acerto"] == "13/13", "calibrar acerta todas", rel["acerto"])
pb_max = max(m["croma_rel"] for m, r in amostras if r == "pb")
cor_min = min(m["croma_rel"] for m, r in amostras if r == "cor")
ok(pb_max < lim["croma_rel_max"] < cor_min, "corte de croma no vao pb/cor",
   "%.2f < %.2f < %.2f" % (pb_max, lim["croma_rel_max"], cor_min))
# rotulo errado de proposito (o colorido MAIS saturado marcado como pb): o
# corte prefere errar 1 a errar os outros 5 coloridos
trocado = max((m for m, r in amostras if r == "cor"), key=lambda m: m["croma_rel"])
lim2, rel2 = P.calibrar([(m, "pb" if m is trocado else r) for m, r in amostras]
                        + [(P.analisar(cena(False)), "pb")], LIM)
ok(rel2["acerto"] == "13/14", "rotulo trocado custa so 1 erro", rel2["acerto"])
arq = os.path.join(tempfile.mkdtemp(), "lim.json")
P.salvar_limiares(lim, rel, arq)
ok(P.carregar_limiares(arq)["croma_rel_max"] == lim["croma_rel_max"], "salvar/carregar limiares")
ok(P.carregar_limiares(arq + ".nao_existe") == P.LIMIARES_PADRAO, "sem arquivo -> padrao")

print("\n== banco (app/pb_auto.gravar_dvr) ==")
import sqlite3
from app import pb_auto as A
con = sqlite3.connect(":memory:")
A.garantir_tabela(con); A.garantir_tabela(con)          # idempotente
def lin(canal, classe, barra=False, cap="ok"):
    return {"canal": canal, "captura": cap, "classe": classe, "barra": barra,
            "croma_rel": 0.1, "frac_cor": 0, "frac_escuro": 0.1, "barra_esq": 0.06 if barra else 0}
def le(canal):
    return con.execute("SELECT classe, barra, verificado_em, pb_desde FROM dvr_canal_pb "
                       "WHERE dvr_id=1 AND canal=?", (canal,)).fetchone()
A.gravar_dvr(con, 1, "933", [lin(1, "pb", True), lin(2, "cor")], "2026-12-01 10:00:00")
ok(le(1) == ("pb", 1, "2026-12-01 10:00:00", "2026-12-01 10:00:00"), "1o dia P/B -> pb_desde = hoje", le(1))
ok(le(2)[3] is None, "colorido -> pb_desde NULL")
A.gravar_dvr(con, 1, "933", [lin(1, "pb"), lin(2, "pb")], "2026-12-02 10:00:00")
ok(le(1)[3] == "2026-12-01 10:00:00", "segue P/B -> mantem pb_desde", le(1))
ok(le(1)[1] == 0, "barra atualiza a cada rodada")
ok(le(2)[3] == "2026-12-02 10:00:00", "cor -> P/B -> pb_desde = dia da virada")
A.gravar_dvr(con, 1, "933", [lin(1, "cor"), lin(2, "pb", cap="timeout")], "2026-12-03 10:00:00")
ok(le(1)[0] == "cor" and le(1)[3] is None, "voltou a cor -> pb_desde NULL", le(1))
ok(le(2) == ("pb", 0, "2026-12-02 10:00:00", "2026-12-02 10:00:00"), "falha de captura mantem o estado anterior", le(2))
A.gravar_dvr(con, 1, "933", [lin(1, "pb")], "2026-12-04 10:00:00")
ok(le(1)[3] == "2026-12-04 10:00:00", "P/B de novo -> pb_desde recomeca")

print("\n== ambiente interno x externo (ext_nota / ambiente_manual) ==")
def lin2(canal, barra=False, nota=None):
    l = lin(canal, "pb", barra); l["ext_nota"] = nota; return l
A.gravar_dvr(con, 2, "934", [lin2(1, nota=0.10), lin2(2, nota=0.90), lin2(3, True, 0.05),
                             lin2(4), lin2(5, nota=0.20)], "2026-12-05 10:00:00")
def ign():
    return dict(con.execute("SELECT canal, %s FROM dvr_canal_pb WHERE dvr_id=2"
                            % A.sql_ignorado(0.35)).fetchall())
ok(ign() == {1: 1, 2: 0, 3: 0, 4: 0, 5: 1}, "interno sai; externo, com barra e sem nota contam", ign())
ok(A.definir_ambiente(con, 2, 1, "externo") == 1 and A.definir_ambiente(con, 2, 2, "interno") == 1
   and A.definir_ambiente(con, 2, 3, "interno") == 1, "correcao manual gravada")
ok(ign() == {1: 0, 2: 1, 3: 1, 4: 0, 5: 1}, "manual vence a nota e a barra", ign())
A.gravar_dvr(con, 2, "934", [lin2(1, nota=0.05), lin2(5)], "2026-12-06 10:00:00")
r = con.execute("SELECT canal, ambiente_manual, ext_nota FROM dvr_canal_pb WHERE dvr_id=2 "
                "AND canal IN (1,5) ORDER BY canal").fetchall()
ok(r == [(1, "externo", 0.05), (5, None, 0.2)], "rodada nao apaga o manual; sem nota mantem a antiga", r)
A.definir_ambiente(con, 2, 1, None)
ok(ign()[1] == 1, "manual -> auto volta a valer a nota")
try:
    A.definir_ambiente(con, 2, 1, "xyz"); ok(False, "valor invalido recusado")
except ValueError:
    ok(True, "valor invalido recusado")
n = con.execute("SELECT COUNT(*) FROM %s" % A.SQL_PB_POR_DVR).fetchone()[0]
ok(n >= 1, "SQL_PB_POR_DVR roda com o filtro de interno")
# validade conta da ULTIMA RODADA, nao de agora: dados velhos (maquina desligada) seguem valendo
con.execute("UPDATE dvr_canal_pb SET verificado_em = datetime(verificado_em, '-10 days')")
n2 = con.execute("SELECT COUNT(*) FROM %s" % A.SQL_PB_POR_DVR).fetchone()[0]
ok(n2 == n, "rodada de 10 dias atras continua valendo (validade relativa)", (n, n2))
con.execute("UPDATE dvr_canal_pb SET verificado_em = datetime(verificado_em, '-3 days') "
            "WHERE dvr_id = (SELECT MIN(dvr_id) FROM dvr_canal_pb WHERE classe = 'pb')")
con.execute("INSERT OR REPLACE INTO dvr_canal_pb (dvr_id, canal, codigo, classe, verificado_em) "
            "VALUES (999, 1, 'x', 'cor', datetime('now', 'localtime'))")
n3 = con.execute("SELECT COUNT(*) FROM %s" % A.SQL_PB_POR_DVR).fetchone()[0]
ok(n3 < n2, "DVR nao recapturado ha 3 dias some apos rodada nova", (n2, n3))

import ambiente_pb as AB
if AB.disponivel():
    ok(AB.nota_externo(cena(True)) is not None, "modelo CLIP: devolve nota")
else:
    print("  (modelo CLIP ausente em instance/modelos/clip -- %s)" % AB.erro())
ok(not AB.e_interno(None) and AB.e_interno(0.1) and not AB.e_interno(0.9), "e_interno: None conta como externo")

ok(not A._pular("ONLINE") and A._pular("ERRO DE HD+OFFLINE") and not A._pular("ERRO DE HD"),
   "pula OFFLINE/PING ALTO, nao pula ERRO DE HD")

print("\n" + ("TUDO OK" if not falhas else "FALHAS: %d -> %s" % (len(falhas), falhas)))
sys.exit(1 if falhas else 0)
