# -*- coding: utf-8 -*-
"""
Topologia: esquemas interativos (croquis) de locais com varios DVRs.

O desenho de cada local fica em app/topologia/croquis/<slug>.json (posicao de
DVRs, cameras, postes). Cada DVR do croqui traz o "codigo" do cadastro Hermes;
se o codigo nao bater, cai para o IP. O estado ao vivo (status do monitor e
prints do image_bank) vem do banco a cada chamada de /estado.

Rotas de sessao (nao /api/*), liberadas tambem ao monitor em ROTAS_MONITOR.
O ao vivo usa as rotas /stream/* que ja existem.
"""
import os
import json
import shutil
import hashlib
import logging
from datetime import datetime

from flask import Blueprint, render_template, jsonify, abort, send_file, url_for, request
from flask_login import login_required, current_user
from flask_wtf.csrf import generate_csrf

import hermes_config as _hc

from ..database import get_db
from ..utils import resolver_caminho_imagem, EXTENSOES_IMAGEM_PERMITIDAS, obter_config, _audit
from .switches import ips_do_campo, status_switches

bp = Blueprint("topologia", __name__, url_prefix="/topologia")
logger = logging.getLogger("hermes")

CROQUIS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "croquis")
CROQUI_PADRAO = str(_hc.cfg("topologia.croqui_padrao"))
PRINTS_POR_CATEGORIA = 3

_cache = {}   # slug -> (mtime, dados)


def _slug_valido(slug):
    return bool(slug) and all(c.isalnum() or c in "-_" for c in slug)


def _carregar_croqui(slug):
    """Le o JSON do croqui (cache invalidado pelo mtime do arquivo)."""
    if not _slug_valido(slug):
        return None
    caminho = os.path.join(CROQUIS_DIR, slug + ".json")
    if not os.path.isfile(caminho):
        return None
    mtime = os.path.getmtime(caminho)
    hit = _cache.get(slug)
    if hit and hit[0] == mtime:
        return hit[1]
    with open(caminho, encoding="utf-8") as f:
        dados = json.load(f)
    _cache[slug] = (mtime, dados)
    return dados


MARCAS = {"hikvision": "HIKVISION", "jfl": "JFL", "intelbras": "INTELBRAS", "inpex": "INPEX"}


def _marca(tipo_stream: str | None) -> str:
    """Marca pelo tipo_stream do cadastro (mesma regra do /m)."""
    ts = (tipo_stream or "").strip().lower()
    return MARCAS.get(ts, ts.upper())


def _modelo(modelo: str | None, detectado: str | None) -> str:
    """Modelo do cadastro, senao o detectado. So digitos (ex.: '31' do NVR LPR)
    e lixo da deteccao, nao modelo: devolve vazio."""
    for m in (modelo, detectado):
        m = (m or "").strip()
        if m and not m.isdigit():
            return m
    return ""


def _croquis_disponiveis():
    try:
        return sorted(n[:-5] for n in os.listdir(CROQUIS_DIR) if n.endswith(".json"))
    except OSError:
        return []


def _codigos_dos_croquis():
    cods = set()
    for slug in _croquis_disponiveis():
        dados = _carregar_croqui(slug) or {}
        cods.update(d.get("codigo") for d in dados.get("dvrs", []) if d.get("codigo"))
    return cods


@bp.route("/")
@bp.route("/<slug>")
@login_required
def ver(slug=CROQUI_PADRAO):
    dados = _carregar_croqui(slug)
    if dados is None:
        abort(404)
    cfg = obter_config()
    return render_template(
        "topologia.html",
        croqui=dados, slug=slug, pontas=_hc.cfg("topologia.pontas"),
        stream_habilitado=str(cfg.get("stream_habilitado", "0")) == "1",
        pode_editar=current_user.is_admin,
        base_hash=_hash_arquivo(os.path.join(CROQUIS_DIR, slug + ".json")),
    )


@bp.route("/<slug>/estado")
@login_required
def estado(slug):
    """Status do monitor + prints por DVR do croqui, indexado pelo code do mapa."""
    dados = _carregar_croqui(slug)
    if dados is None:
        return jsonify({"ok": False, "error": "croqui_nao_encontrado"}), 404
    resultado, switches = _coletar_estado(dados)
    resp = {"ok": True, "dvrs": resultado, "switches": switches}
    if current_user.is_admin:   # token novo a cada poll: a edicao pode passar de 1 h
        resp["csrf"] = generate_csrf()
    return jsonify(resp)


def dados_para_bot(slug=CROQUI_PADRAO):
    """Croqui + estado ao vivo para o bot do Telegram (/api/bot/topologia).
    None se o croqui nao existir."""
    dados = _carregar_croqui(slug)
    if dados is None:
        return None
    resultado, switches = _coletar_estado(dados)
    return {"titulo": dados.get("titulo", ""), "itens": dados.get("dvrs", []),
            "cameras": dados.get("cameras", []), "dvrs": resultado, "switches": switches}


def _coletar_estado(dados):
    """(estado por code do mapa, status dos switches) do croqui."""
    db = get_db()
    itens = dados.get("dvrs", [])
    codigos = [d.get("codigo") for d in itens if d.get("codigo")]
    ips = [d.get("ip") for d in itens if d.get("ip")]

    linhas = []
    if codigos or ips:
        ph_c = ",".join("?" * len(codigos)) or "NULL"
        ph_i = ",".join("?" * len(ips)) or "NULL"
        linhas = db.execute(
            "SELECT d.id, d.codigo, d.ip, d.canais, d.canais_detectados,"
            "       d.modelo, d.modelo_detectado, d.tipo_stream,"
            "       m.status, m.verificado_em, m.offline_desde, m.detalhe_hd"
            "  FROM dvrs d LEFT JOIN dvr_monitor m ON m.dvr_id = d.id"
            " WHERE d.ativo = 1 AND (d.codigo IN (" + ph_c + ") OR d.ip IN (" + ph_i + "))"
            " ORDER BY d.id",
            codigos + ips,
        ).fetchall()
    por_codigo, por_ip = {}, {}
    for r in linhas:
        por_codigo.setdefault(r["codigo"], r)   # menor id ganha (padrao do projeto)
        por_ip.setdefault(r["ip"], r)

    resultado = {}
    achados = []
    ids_dvr = {}   # dvrs.id -> code do mapa
    for d in itens:
        r = por_codigo.get(d.get("codigo")) or por_ip.get(d.get("ip"))
        if not r:
            resultado[d["code"]] = {"encontrado": False}
            continue
        try:
            canais = int(r["canais_detectados"] or r["canais"] or 0)
        except (TypeError, ValueError):
            canais = 0
        resultado[d["code"]] = {
            "encontrado": True,
            "dvr_id": r["id"], "codigo": r["codigo"], "ip": r["ip"],
            "canais": canais,
            "marca": _marca(r["tipo_stream"]),
            "modelo": _modelo(r["modelo"], r["modelo_detectado"]),
            "status": r["status"] or "SEM DADOS",
            "verificado_em": r["verificado_em"] or "",
            "offline_desde": r["offline_desde"] or "",
            "detalhe_hd": r["detalhe_hd"] or "",
            "prints": [],
        }
        achados.append((d["code"], r["codigo"]))
        ids_dvr[r["id"]] = d["code"]

    if ids_dvr:
        _cameras_sem_sinal(db, ids_dvr, resultado)

    if achados:
        cods = sorted({c for _, c in achados})
        ph = ",".join("?" * len(cods))
        imgs = db.execute(
            "SELECT id, codigo, categoria, criado_em, origem FROM image_bank"
            " WHERE ativo = 1 AND codigo IN (" + ph + ")"
            " AND categoria IN ('print_antigo','imagem_noturna')"
            " ORDER BY criado_em DESC",
            cods,
        ).fetchall()
        por_cod = {}
        for im in imgs:
            lst = por_cod.setdefault(im["codigo"], {})
            cat = lst.setdefault(im["categoria"], [])
            if len(cat) < PRINTS_POR_CATEGORIA:
                cat.append({
                    "id": im["id"], "categoria": im["categoria"],
                    "criado_em": im["criado_em"] or "",
                    "url": url_for("topologia.imagem", id=im["id"]),
                })
        for code, cod in achados:
            cats = por_cod.get(cod, {})
            resultado[code]["prints"] = cats.get("print_antigo", []) + cats.get("imagem_noturna", [])

    ips_sw = [ip for x in [*itens, *dados.get("cameras", [])]
              for ip in ips_do_campo(x.get("switch"))]
    return resultado, status_switches(ips_sw)


def _cameras_sem_sinal(db, ids_dvr, resultado):
    """Do diagnostico (ciclo ~2 h): quantas cameras sem sinal e QUAIS canais.
    sem_sinal = lista de canais (1-based) ou None se a lista ainda nao foi coletada."""
    ph = ",".join("?" * len(ids_dvr))
    try:
        rows = db.execute(
            "SELECT dvr_id, verificado_em, cameras_sem_sinal, canais_sem_sinal_json"
            " FROM dvr_diagnostico_struct WHERE dvr_id IN (" + ph + ")", list(ids_dvr)).fetchall()
        com_lista = True
    except Exception:   # coluna ainda nao migrada (painel nao reiniciado)
        rows = db.execute(
            "SELECT dvr_id, verificado_em, cameras_sem_sinal"
            " FROM dvr_diagnostico_struct WHERE dvr_id IN (" + ph + ")", list(ids_dvr)).fetchall()
        com_lista = False
    for r in rows:
        alvo = resultado.get(ids_dvr.get(r["dvr_id"]))
        if not alvo:
            continue
        lista = None
        if com_lista and r["canais_sem_sinal_json"]:
            try:
                lista = [int(c) for c in json.loads(r["canais_sem_sinal_json"])]
            except (ValueError, TypeError):
                lista = None
        try:
            qtd = int(r["cameras_sem_sinal"] or 0)
        except (TypeError, ValueError):
            qtd = 0
        alvo["sem_sinal_qtd"] = qtd
        alvo["sem_sinal"] = lista
        alvo["diag_em"] = r["verificado_em"] or ""


# ---------------------------------------------------------------------------
# Edicao do croqui (admin e superadmin)
# ---------------------------------------------------------------------------
HISTORICO_DIR = os.path.join(CROQUIS_DIR, "_historico")
TIPOS_CAMERA = ("Analógica", "IP", "LPR", "Speed dome")
STATUS_CAMERA = ("confirmada", "a confirmar")
CAMPOS_DVR_EDITAVEIS = ("rack", "qtd", "ip", "switch", "codigo")
CAMPOS_CAMERA_INFO = ("marca", "modelo", "serie", "switch")   # informativo (ex.: LPR); ao vivo segue pelo DVR/NVR
MAX_CAMERAS = 2000


def _hash_arquivo(caminho):
    with open(caminho, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def _txt(v, maximo=120):
    return str(v if v is not None else "").strip()[:maximo]


def _num(v, minimo, maximo, inteiro=True):
    n = float(v)
    if n != n or n < minimo or n > maximo:   # NaN ou fora da faixa
        raise ValueError
    return int(round(n)) if inteiro else round(n, 1)


def _validar_edicao(atual, novo):
    """Monta o croqui a salvar: do cliente vem SO o editavel (campos do DVR e a
    lista de cameras); titulo, postes, posicao/tipo dos DVRs ficam do arquivo.
    Devolve (dados, None) ou (None, mensagem)."""
    if not isinstance(novo, dict):
        return None, "formato invalido"
    dvrs_cli = {d.get("code"): d for d in novo.get("dvrs") or [] if isinstance(d, dict)}
    dvrs = []
    for d in atual.get("dvrs", []):
        d = dict(d)
        c = dvrs_cli.get(d["code"])
        if c:
            for k in CAMPOS_DVR_EDITAVEIS:
                if k in c:
                    if k == "qtd":
                        try:
                            d[k] = _num(c[k], 0, 64)
                        except (TypeError, ValueError):
                            return None, f"{d['code']}: quantidade invalida"
                    else:
                        d[k] = _txt(c[k], 60)
        dvrs.append(d)
    codes = {d["code"] for d in dvrs}

    cams_cli = novo.get("cameras")
    if not isinstance(cams_cli, list) or len(cams_cli) > MAX_CAMERAS:
        return None, "lista de cameras invalida"
    cameras, ids = [], set()
    for i, c in enumerate(cams_cli, 1):
        if not isinstance(c, dict):
            return None, f"camera {i}: formato invalido"
        cid = _txt(c.get("id"), 20)
        rot = f"camera {cid or i}"
        if not cid or cid in ids:
            return None, f"{rot}: id vazio ou repetido"
        if c.get("dvr") not in codes:
            return None, f"{rot}: DVR '{_txt(c.get('dvr'), 20)}' nao existe no croqui"
        if c.get("tipo") not in TIPOS_CAMERA:
            return None, f"{rot}: tipo invalido"
        if c.get("pista") not in ("P1", "P2"):
            return None, f"{rot}: pista invalida"
        try:
            cam = {
                "dvr": c["dvr"], "ch": _num(c.get("ch"), 1, 64),
                "poste": _txt(c.get("poste"), 10), "pista": c["pista"],
                "x": _num(c.get("x"), -500, 2500), "y": _num(c.get("y"), -200, 800),
                "ang": _num(c.get("ang"), 0, 360) % 360, "fov": _num(c.get("fov"), 10, 180),
                "alc": _num(c.get("alc"), 5, 200), "tipo": c["tipo"],
                "ip": _txt(c.get("ip"), 40),
                "status": c.get("status") if c.get("status") in STATUS_CAMERA else "a confirmar",
                "obs": _txt(c.get("obs"), 300), "id": cid,
            }
        except (TypeError, ValueError):
            return None, f"{rot}: numero fora da faixa (canal, posicao, direcao ou abertura)"
        for k in CAMPOS_CAMERA_INFO:   # opcionais: so grava se preenchido
            v = _txt(c.get(k), 60)
            if v:
                cam[k] = v
        ids.add(cid)
        cameras.append(cam)

    dados = dict(atual)
    dados["dvrs"] = dvrs
    dados["cameras"] = cameras
    return dados, None


@bp.route("/<slug>/salvar", methods=["POST"])
@login_required
def salvar(slug):
    """Grava o croqui editado. Corpo JSON: {"base": <hash lido>, "dados": {...}}.
    Guarda a versao anterior em croquis/_historico/ e recusa (409) se o arquivo
    mudou desde que a pagina foi aberta."""
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "sem_permissao"}), 403
    atual = _carregar_croqui(slug)
    if atual is None:
        return jsonify({"ok": False, "error": "croqui_nao_encontrado"}), 404
    caminho = os.path.join(CROQUIS_DIR, slug + ".json")
    corpo = request.get_json(silent=True) or {}
    if corpo.get("base") != _hash_arquivo(caminho):
        return jsonify({"ok": False, "error": "conflito",
                        "msg": "O croqui foi alterado por outra pessoa. Recarregue a pagina."}), 409
    dados, erro = _validar_edicao(atual, corpo.get("dados"))
    if erro:
        return jsonify({"ok": False, "error": "invalido", "msg": erro}), 400

    agora = datetime.now()
    dados["atualizado"] = agora.strftime("%Y-%m-%d")
    dados["editado_por"] = current_user.username
    dados["editado_em"] = agora.strftime("%Y-%m-%d %H:%M:%S")
    os.makedirs(HISTORICO_DIR, exist_ok=True)
    shutil.copy2(caminho, os.path.join(HISTORICO_DIR, f"{slug}-{agora:%Y%m%d-%H%M%S}.json"))
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, caminho)
    _cache.pop(slug, None)

    antes = {c["id"]: c for c in atual.get("cameras", [])}
    depois = {c["id"]: c for c in dados["cameras"]}
    alteradas = sum(1 for k in depois if k in antes and antes[k] != depois[k])
    dvrs_alt = sum(1 for a, b in zip(atual.get("dvrs", []), dados["dvrs"]) if a != b)
    resumo = (f"{slug}: cameras +{len(depois.keys() - antes.keys())} -{len(antes.keys() - depois.keys())}"
              f" ~{alteradas}; DVRs ~{dvrs_alt}")
    _audit("topologia_salvar", resumo)
    logger.info("Topologia: croqui salvo por %s (%s)", current_user.username, resumo)
    return jsonify({"ok": True, "base": _hash_arquivo(caminho), "resumo": resumo,
                    "atualizado": dados["atualizado"]})


@bp.route("/imagem/<int:id>")
@login_required
def imagem(id):
    """Serve um print do image_bank, restrito aos DVRs que estao em algum croqui
    (o monitor nao tem acesso ao /imagens completo)."""
    row = get_db().execute("SELECT * FROM image_bank WHERE id = ? AND ativo = 1", (id,)).fetchone()
    if not row or row["codigo"] not in _codigos_dos_croquis():
        abort(404)
    caminho = resolver_caminho_imagem(row)
    if not caminho or not os.path.exists(caminho):
        abort(404)
    if os.path.splitext(caminho)[1].lower() not in EXTENSOES_IMAGEM_PERMITIDAS:
        abort(404)
    resp = send_file(os.path.abspath(caminho))
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp
