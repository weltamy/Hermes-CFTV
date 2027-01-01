# -*- coding: utf-8 -*-
"""bot_core/topologia_mapa.py -- TOPOLOGIA: status e desenho do croqui (sem rede, sem Telegram)

Mesmo croqui e mesmas regras de status do painel (templates/topologia.html); aqui a ponte
fica na VERTICAL, para ler no celular: 1a ponta em cima, pista P1 a direita, P2 a esquerda.
Nomes das pontas: topologia.pontas no hermes.toml.
`dados` e a resposta de /api/bot/topologia: titulo, itens (DVRs), cameras, dvrs (estado), switches."""
import re

import hermes_config as _hc

from .base import (BytesIO, Image, ImageDraw)
from PIL import ImageFont

ESCALA = 2                       # desenha em 2x e reduz (antialias)
FUNDO, CARTAO, BORDA = "#111a1f", "#1b272e", "#33454f"
TINTA, TINTA2, TINTA_ESCURA = "#eef4f6", "#a5b6be", "#10181c"
PISTA, FAIXA, PLACA = "#2a3a43", "#5a717d", "#0d1418"
COR_STATUS = {"ok": "#4ade80", "off": "#f87171", "alerta": "#fbbf24", "nd": "#7c8d96"}
COR_FALHA, FUNDO_FALHA = "#f87171", "#7f1d1d"
COR_1025, COR_1024, COR_LPR, COR_GUARITA, COR_IP = "#f0a531", "#35c2d4", "#a98bf0", "#9aabb4", "#f06292"
PONTA_A, PONTA_B = (str(p) for p in _hc.cfg("topologia.pontas"))
GUARITAS = {"1025-X": f"Guarita {PONTA_A}", "1024-X": f"Guarita {PONTA_B}"}
MAX_CAMERAS_NA_PISTA = 8         # acima disso o detalhe vira lista


# ── status (regras do painel) ───────────────────────────────────────────────

def eh_guarita(code: str) -> bool:
    return code.endswith("-X")


def eh_nvr(code: str) -> bool:
    return code.startswith("NVR")


def rotulo(code: str) -> str:
    return "LPR" if code == "NVR-LPR" else GUARITAS.get(code, code)


def _estado(dados: dict, code: str) -> dict:
    return dados["dvrs"].get(code) or {}


def cameras_do_dvr(dados: dict, code: str) -> list[dict]:
    """Na ordem da ponte (ponta A -> ponta B)."""
    return sorted((c for c in dados["cameras"] if c["dvr"] == code), key=lambda c: (c["x"], c["ch"]))


def status_monitor(dados: dict, code: str) -> str:
    e = _estado(dados, code)
    s = str(e.get("status") or "").upper()
    if not e.get("encontrado") or s in ("", "SEM DADOS"):
        return "nd"
    return {"ONLINE": "ok", "OFFLINE": "off"}.get(s, "alerta")


def qtd_sem_sinal(dados: dict, code: str) -> int:
    return int(_estado(dados, code).get("sem_sinal_qtd") or 0)


def status_dvr(dados: dict, code: str) -> str:
    s = status_monitor(dados, code)
    return "alerta" if s == "ok" and qtd_sem_sinal(dados, code) else s


def status_camera(dados: dict, cam: dict) -> str:
    """'' normal | 'semsinal' | 'off' (DVR offline ou canal fora do cadastro)."""
    e = _estado(dados, cam["dvr"])
    if status_monitor(dados, cam["dvr"]) == "off" or (e.get("canais") and cam["ch"] > e["canais"]):
        return "off"
    return "semsinal" if cam["ch"] in (e.get("sem_sinal") or []) else ""


def texto_status(dados: dict, code: str) -> str:
    s, n = status_monitor(dados, code), qtd_sem_sinal(dados, code)
    if s == "nd":
        return "Sem dados" if _estado(dados, code).get("encontrado") else "Não cadastrado"
    texto = str(_estado(dados, code)["status"]).capitalize()
    return f"{texto}, {n} sem sinal" if n and s != "off" else texto


def hora_status(dados: dict) -> str:
    """Hora da verificacao mais recente do monitor: '23/12 10:32'."""
    ultima = max((str(e.get("verificado_em") or "") for e in dados["dvrs"].values()), default="")
    m = re.match(r"\d{4}-(\d\d)-(\d\d)[ T](\d\d:\d\d)", ultima)
    return f"{m[2]}/{m[1]} {m[3]}" if m else ""


# ── desenho ─────────────────────────────────────────────────────────────────

def _cor(code: str) -> str:
    if eh_nvr(code):
        return COR_LPR
    if eh_guarita(code):
        return COR_GUARITA
    return COR_1025 if code.startswith("1025") else COR_1024


def _fonte(tam: float, negrito: bool):
    try:
        return ImageFont.truetype("segoeuib.ttf" if negrito else "segoeui.ttf", int(tam * ESCALA))
    except OSError:
        pass
    try:                         # Linux (fonts-dejavu)
        return ImageFont.truetype("DejaVuSans-Bold.ttf" if negrito else "DejaVuSans.ttf", int(tam * ESCALA * .92))
    except OSError:              # maquina sem a fonte: padrao do Pillow
        return ImageFont.load_default(int(tam * ESCALA))


class _Tela:
    """Coordenadas logicas; multiplica por ESCALA ao desenhar."""

    def __init__(self, largura: int, altura: int):
        self.tam = (largura, altura)
        self.img = Image.new("RGB", (largura * ESCALA, altura * ESCALA), FUNDO)
        self.d = ImageDraw.Draw(self.img, "RGBA")

    def caixa(self, x, y, x2, y2, raio=0, cor=None, borda=None, esp=1.0):
        self.d.rounded_rectangle([v * ESCALA for v in (x, y, x2, y2)], raio * ESCALA, cor, borda,
                                 int(esp * ESCALA))

    def texto(self, x, y, t, tam, cor=TINTA, negrito=False, ancora="la"):
        self.d.text((x * ESCALA, y * ESCALA), t, font=_fonte(tam, negrito), fill=cor, anchor=ancora)

    def largura(self, t, tam, negrito=False) -> float:
        return _fonte(tam, negrito).getlength(t) / ESCALA

    def linha(self, pontos, cor, esp=1.0):
        self.d.line([(x * ESCALA, y * ESCALA) for x, y in pontos], fill=cor, width=int(esp * ESCALA),
                    joint="curve")

    def circulo(self, x, y, r, cor=None, borda=None, esp=1.0):
        self.d.ellipse([v * ESCALA for v in (x - r, y - r, x + r, y + r)], cor, borda, int(esp * ESCALA))

    def setor(self, x, y, r, ini, fim, cor):
        self.d.pieslice([v * ESCALA for v in (x - r, y - r, x + r, y + r)], ini, fim,
                        fill=cor + "40", outline=cor + "90", width=2 * ESCALA)

    def camera(self, dados, cam, x, y, r, tam):
        if status_camera(dados, cam):
            self.circulo(x, y, r + 3.5, None, COR_FALHA, 2.5)
            self.circulo(x, y, r, FUNDO_FALHA)
            cor_txt = "#ffffff"
        else:
            self.circulo(x, y, r, COR_IP if cam["tipo"] == "IP" else _cor(cam["dvr"]))
            cor_txt = TINTA_ESCURA
        self.texto(x, y, str(cam["ch"]), tam, cor_txt, True, "mm")

    def jpeg(self) -> BytesIO:
        buf = BytesIO()
        self.img.resize(self.tam, Image.LANCZOS).save(buf, format="JPEG", quality=92, subsampling=0)
        buf.seek(0)
        return buf


GERAL_TOPO, GERAL_BASE = 72, 1236
CARTAO_H, CARTAO_W, CARTAO_VAO = 92, 274, 10


def _espalhar(ys: list[float]) -> list[float]:
    """Centros dos cartoes sem sobrepor, dentro da area do mapa."""
    passo = CARTAO_H + CARTAO_VAO
    desce, minimo = [], GERAL_TOPO + CARTAO_H / 2
    for y in ys:
        desce.append(max(y, minimo))
        minimo = desce[-1] + passo
    sobe, maximo = [], GERAL_BASE - CARTAO_H / 2
    for y in reversed(desce):
        sobe.append(min(y, maximo))
        maximo = sobe[-1] - passo
    return sobe[::-1]


def _cartao(t: _Tela, dados: dict, item: dict, x: float, y: float) -> None:
    code, s = item["code"], status_dvr(dados, item["code"])
    falha = s in ("off", "alerta")
    y0, y1 = y - CARTAO_H / 2, y + CARTAO_H / 2
    t.caixa(x, y0, x + CARTAO_W, y1, 12, CARTAO, COR_STATUS[s] if falha else BORDA, 3 if falha else 1.5)
    t.caixa(x, y0, x + 9, y1, 4, _cor(code))
    t.texto(x + 22, y - 39, rotulo(code), 26 if len(rotulo(code)) < 8 else 24, TINTA, True)
    t.circulo(x + 250, y - 22, 9, COR_STATUS[s])
    n = qtd_sem_sinal(dados, code)
    if s == "ok":
        sub = f"{len(cameras_do_dvr(dados, code))} câmeras"
    else:
        sub = f"{n} sem sinal" if n and status_monitor(dados, code) == "ok" else texto_status(dados, code)
    if not eh_guarita(code):
        sub = f"{item.get('rack', '').replace('RACK', 'Rack')}  ·  {sub}"
    while t.largura(sub, 20, falha) > CARTAO_W - 34:
        sub = sub[:-2].rstrip() + "…"
    t.texto(x + 22, y + 5, sub, 20, COR_STATUS[s] if falha else TINTA2, falha)


def _pista_vertical(t: _Tela) -> None:
    t.caixa(398, GERAL_TOPO, 562, 1232, 10, PISTA)
    t.caixa(476, GERAL_TOPO, 484, 1232, 0, FUNDO)
    for x in (437, 523):
        for y in range(84, 1212, 30):
            t.linha([(x, y), (x, y + 14)], FAIXA, 2)
    for y in (330, 860):         # P2 desce (ponta B), P1 sobe (ponta A)
        t.linha([(437, y), (437, y + 46)], TINTA2, 4)
        t.linha([(426, y + 34), (437, y + 48), (448, y + 34)], TINTA2, 4)
        t.linha([(523, y), (523, y + 46)], TINTA2, 4)
        t.linha([(512, y + 12), (523, y - 2), (534, y + 12)], TINTA2, 4)
    for y, nome in ((86, PONTA_A.upper()), (1218, PONTA_B.upper())):
        t.caixa(414, y - 16, 546, y + 16, 8, PLACA)
        t.texto(480, y, nome, 20, TINTA, True, "mm")


def desenhar_mapa(dados: dict) -> BytesIO:
    """Mapa geral 960x1280 (o Telegram reduz fotos para 1280 no maior lado)."""
    t = _Tela(960, 1280)
    t.texto(24, 14, dados.get("titulo") or "Topologia", 30, TINTA, True)
    t.texto(936, 24, hora_status(dados), 19, TINTA2, ancora="ra")
    _pista_vertical(t)
    xs = [d["x"] for d in dados["itens"]] + [c["x"] for c in dados["cameras"]
                                             if not eh_guarita(c["dvr"])]
    menor, maior = min(xs, default=0), max(xs, default=1)

    def pos_y(x: float) -> float:
        return 118 + (x - menor) / max(1, maior - menor) * 1064

    for pista, x_cartao, x_cam in (("P1", 662, 602), ("P2", 24, 358)):
        # LPR tem camera nos dois lados: o cartao vai para P2, onde sobra espaco no topo
        itens = sorted((d for d in dados["itens"]
                        if ("P2" if eh_nvr(d["code"]) else d["pista"]) == pista), key=lambda d: d["x"])
        borda = x_cartao if pista == "P1" else x_cartao + CARTAO_W
        meio = (borda + x_cam) / 2
        for item, y in zip(itens, _espalhar([pos_y(d["x"]) for d in itens])):
            if not (eh_nvr(item["code"]) or eh_guarita(item["code"])):
                for c in cameras_do_dvr(dados, item["code"]):
                    alvo = pos_y(c["x"])
                    t.linha([(borda, y), (meio, y), (meio, alvo), (x_cam, alvo)], _cor(item["code"]) + "70", 2)
            _cartao(t, dados, item, x_cartao, y)
        for c in dados["cameras"]:
            if c["pista"] == pista and not eh_guarita(c["dvr"]):
                t.camera(dados, c, x_cam, pos_y(c["x"]), 10.5, 14)
    x = 24
    for cor, nome in ((COR_1025, "1025"), (COR_1024, "1024"), (COR_LPR, "LPR"), (COR_GUARITA, "Guarita"),
                      (COR_STATUS["ok"], "Online"), (COR_STATUS["alerta"], "Alerta"),
                      (COR_FALHA, "Offline / câmera sem sinal")):
        t.circulo(x + 8, 1259, 8, cor)
        t.texto(x + 22, 1259, nome, 18, TINTA2, ancora="lm")
        x += 44 + t.largura(nome, 18)
    return t.jpeg()


def _cabecalho(t: _Tela, dados: dict, item: dict, n_cameras: int) -> None:
    code = item["code"]
    t.caixa(24, 20, 1176, 112, 14, CARTAO, BORDA, 1.5)
    t.caixa(24, 20, 34, 112, 5, _cor(code))
    t.texto(54, 24, rotulo(code), 38, TINTA, True)
    partes = [item.get("rack", "").replace("RACK", "Rack") if not eh_guarita(code) else "",
              _estado(dados, code).get("modelo", ""), f"{n_cameras} câmeras"]
    t.texto(54, 72, "  ·  ".join(p for p in partes if p), 23, TINTA2)
    t.texto(1150, 46, texto_status(dados, code), 27, COR_STATUS[status_dvr(dados, code)], True, "rm")
    t.texto(1150, 88, hora_status(dados), 21, TINTA2, ancora="rm")


def _poste(cam: dict) -> str:
    poste = str(cam.get("poste") or "")
    return f"Poste {poste}" if poste.isdigit() else poste


def desenhar_dvr(dados: dict, item: dict) -> BytesIO:
    cams = cameras_do_dvr(dados, item["code"])
    na_pista = (cams and len(cams) <= MAX_CAMERAS_NA_PISTA and not eh_nvr(item["code"])
                and not eh_guarita(item["code"]) and len({c["pista"] for c in cams}) == 1)
    return _detalhe_pista(dados, item, cams) if na_pista else _detalhe_lista(dados, item, cams)


def _detalhe_pista(dados: dict, item: dict, cams: list[dict]) -> BytesIO:
    t = _Tela(1200, 640)
    _cabecalho(t, dados, item, len(cams))
    p1 = cams[0]["pista"] == "P1"
    topo = 400 if p1 else 180
    t.caixa(0, topo, 1200, topo + 190, 0, PISTA)
    t.caixa(0, topo + 88, 1200, topo + 102, 0, FUNDO)
    for y in (topo + 44, topo + 146):
        for x in range(10, 1200, 64):
            t.linha([(x, y), (x + 34, y)], FAIXA, 3)
    for x in (300, 900):
        y1, y2 = topo + 22, topo + 168
        t.linha([(x - 30, y1), (x + 30, y1)], TINTA2, 4)
        t.linha([(x - 18, y1 - 10), (x - 32, y1), (x - 18, y1 + 10)], TINTA2, 4)
        t.linha([(x - 30, y2), (x + 30, y2)], TINTA2, 4)
        t.linha([(x + 18, y2 - 10), (x + 32, y2), (x + 18, y2 + 10)], TINTA2, 4)
    largura = 1200 / len(cams)
    y, alcance, raio = (310 if p1 else topo + 250), (150 if p1 else 110), (30 if len(cams) <= 5 else 26)
    for i, c in enumerate(cams):
        x, st = largura * (i + .5), status_camera(dados, c)
        ini = float(c["ang"]) - float(c["fov"]) / 2
        t.setor(x, y, min(alcance, largura * .9), ini, ini + float(c["fov"]),
                COR_FALHA if st else _cor(c["dvr"]))
    t.caixa(12, topo + 26, 160, topo + 62, 6, PISTA)
    t.caixa(1030, topo + 128, 1192, topo + 164, 6, PISTA)
    t.texto(24, topo + 44, f"← {PONTA_A}", 24, TINTA, True, "lm")
    t.texto(1176, topo + 146, f"{PONTA_B} →", 24, TINTA, True, "rm")
    for i, c in enumerate(cams):
        x, st = largura * (i + .5), status_camera(dados, c)
        t.camera(dados, c, x, y, raio, 28)
        t.texto(x, y + (-104 if p1 else 44), f"CH {c['ch']}", 25, TINTA, True, "ma")
        t.texto(x, y + (-74 if p1 else 74), _poste(c), 22, COR_FALHA if st else TINTA2, bool(st), "ma")
        if st:
            t.texto(x, y - 140 if p1 else y + 102, "SEM SINAL" if st == "semsinal" else "FORA", 22,
                    COR_FALHA, True, "ma")
    return t.jpeg()


def _quebrar(t: _Tela, texto: str, tam: float, largura: float, linhas: int) -> list[str]:
    saida, atual = [], ""
    for palavra in texto.split():
        teste = f"{atual} {palavra}".strip()
        if atual and t.largura(teste, tam) > largura:
            saida.append(atual)
            atual = palavra
        else:
            atual = teste
    saida.append(atual)
    if len(saida) > linhas:
        saida = saida[:linhas - 1] + [saida[linhas - 1] + "…"]
    return saida


def _detalhe_lista(dados: dict, item: dict, cams: list[dict]) -> BytesIO:
    """Guaritas e LPR: as cameras nao seguem a linha da pista, entao vai uma por linha."""
    alt = 104
    t = _Tela(1200, 136 + max(1, len(cams)) * alt + 12)
    _cabecalho(t, dados, item, len(cams))
    if not cams:
        t.texto(600, 188, "Nenhuma câmera no croqui", 26, TINTA2, ancora="mm")
    for i, c in enumerate(sorted(cams, key=lambda c: c["ch"])):
        y, st = 136 + i * alt, status_camera(dados, c)
        t.caixa(24, y, 1176, y + alt - 12, 12, CARTAO, COR_FALHA if st else BORDA, 1.5)
        t.camera(dados, c, 74, y + 46, 28, 27)
        aviso = {"semsinal": "SEM SINAL", "off": "FORA"}.get(st, "")
        t.texto(124, y + 8, f"CH {c['ch']}", 26, TINTA, True)
        lugar = _poste(c) if str(c.get("poste")).isdigit() else ""
        t.texto(1150, y + 24, aviso or lugar, 23, COR_FALHA if st else TINTA2, bool(st), "rm")
        nota = re.sub(r"\s*Ordem dos canais a confirmar\.?", "", c.get("obs") or "") or sentido(c)
        for j, linha in enumerate(_quebrar(t, nota, 21, 1020, 2)):
            t.texto(124, y + 38 + j * 25, linha, 21, TINTA2)
    return t.jpeg()


def sentido(cam: dict) -> str:
    return f"Sentido {PONTA_B} → {PONTA_A}" if cam.get("pista") == "P1" else f"Sentido {PONTA_A} → {PONTA_B}"
