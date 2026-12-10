# -*- coding: utf-8 -*-
"""
app/configurar/routes.py

Blueprint "configurar" — gestão de usuários e importação de config em DVRs.

Rotas:
  GET  /configurar/                       → página principal
  GET  /configurar/api/buscar             → busca DVR no banco + ping rápido
  POST /configurar/api/executar           → inicia operação em background, retorna job_id
  GET  /configurar/api/stream/<job_id>    → SSE: transmite log linha a linha
"""

import io
import os
import sys
import uuid
import json
import queue
import logging
import threading
from datetime import datetime, timedelta

from flask import (Blueprint, render_template, request,
                   jsonify, Response, stream_with_context)
from flask_login import login_required, current_user

from ..database import get_db
from ..utils    import dvr_online, BASE_DIR
from ..extensions import csrf
from dvr_core.config import PORTA_HTTP_PADRAO, PORTA_FABRICA

bp     = Blueprint("configurar", __name__, url_prefix="/configurar")
logger = logging.getLogger("hermes")

# Pasta dos arquivos .bin de configuração (relativa ao BASE_DIR = cftv_app/)
_CONFIGS_DIR      = os.path.join(BASE_DIR, "configs")
_CREDENTIALS_PATH = os.path.join(BASE_DIR, "credentials.json")


# ---------------------------------------------------------------------------
# Helpers credentials.json
# ---------------------------------------------------------------------------

def _ler_creds() -> dict:
    with open(_CREDENTIALS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _salvar_creds(data: dict) -> None:
    with open(_CREDENTIALS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# =============================================================================
# JOB STORE — fila de logs por job_id (in-memory, TTL 15 min)
# =============================================================================

_JOBS      = {}
_JOBS_LOCK = threading.Lock()


def _purge_jobs():
    cutoff = datetime.now() - timedelta(minutes=15)
    dead   = [k for k, v in _JOBS.items() if v["started"] < cutoff]
    for k in dead:
        del _JOBS[k]


def _new_job():
    job_id = uuid.uuid4().hex
    job    = {"q": queue.Queue(), "status": "running", "started": datetime.now()}
    with _JOBS_LOCK:
        _purge_jobs()
        _JOBS[job_id] = job
    return job_id, job


def _finish_job(job_id, ok=True):
    with _JOBS_LOCK:
        if job_id in _JOBS:
            _JOBS[job_id]["status"] = "ok" if ok else "error"
            _JOBS[job_id]["q"].put(None)   # sentinela de fim


# =============================================================================
# STDOUT REDIRECTOR  →  fila de log (thread-local, não vaza para outras threads)
# =============================================================================

_thread_local = threading.local()   # armazena queue e buffer por thread
_real_stdout  = sys.stdout          # stdout original antes de qualquer substituição


class _ThreadLocalWriter(io.RawIOBase):
    """
    Substitui sys.stdout uma única vez (globalmente).
    Cada thread decide para onde rotear:
      - threads de worker: têm _thread_local.log_queue → saída vai para a fila do job
      - demais threads   : saída vai para o stdout original (sem capturar lixo de monitor)
    """

    def write(self, s):
        q = getattr(_thread_local, "log_queue", None)
        if q is not None:
            buf = getattr(_thread_local, "log_buf", "") + s
            lines = buf.split("\n")
            for line in lines[:-1]:
                line = line.rstrip()
                if line:
                    q.put({"type": "log", "cls": _cls(line), "text": line})
            _thread_local.log_buf = lines[-1]
        else:
            try:
                _real_stdout.write(s)
            except Exception:
                pass
        return len(s)

    def flush(self):
        try:
            _real_stdout.flush()
        except Exception:
            pass

    def fileno(self):
        try:
            return _real_stdout.fileno()
        except Exception:
            raise io.UnsupportedOperation("fileno")


# Instala o writer thread-local uma única vez
if not isinstance(sys.stdout, _ThreadLocalWriter):
    sys.stdout = _ThreadLocalWriter()


def _cls(line):
    """Classifica uma linha de log para colorização no frontend."""
    l = line.lower()
    if any(x in l for x in ("falha", "erro", "bloqueado", "negado", "error")):
        return "err"
    if any(x in l for x in ("aviso", "warn", "parcial", "timeout", "nao encontrado")):
        return "warn"
    if line.strip().startswith("[") and any(f"/{n}]" in line for n in range(2, 10)):
        return "step"
    if any(x in l for x in ("ok", "criado", "removido", "perm", "alterada",
                              "session login ok", "aceita", "concluido")):
        return "ok"
    return "dim"


# =============================================================================
# IMPORTA MÓDULOS STANDALONE (cftv_app/configurar_dvr.py e importar_config.py)
# =============================================================================

def _importar_modulos():
    """Importa os scripts standalone adicionando cftv_app/ ao sys.path."""
    raiz = BASE_DIR   # = cftv_app/
    if raiz not in sys.path:
        sys.path.insert(0, raiz)
    import configurar_dvr as _cdvr
    import importar_config as _icfg
    return _cdvr, _icfg


# =============================================================================
# WORKER — executa a operação em thread e envia output para a fila
# =============================================================================

def _run_worker(job_id, fn, kwargs):
    """Executa fn(**kwargs) capturando stdout apenas desta thread."""
    job = _JOBS.get(job_id)
    if not job:
        return
    q  = job["q"]
    ok = True

    # Registra esta thread para captura
    _thread_local.log_queue = q
    _thread_local.log_buf   = ""
    try:
        fn(**kwargs)
        # flush do buffer restante (linha sem \n no final)
        buf = getattr(_thread_local, "log_buf", "").strip()
        if buf:
            q.put({"type": "log", "cls": _cls(buf), "text": buf})
    except Exception as exc:
        buf = getattr(_thread_local, "log_buf", "").strip()
        if buf:
            q.put({"type": "log", "cls": "err", "text": buf})
        q.put({"type": "log", "cls": "err",
               "text": f"  ERRO interno: {type(exc).__name__}: {exc}"})
        logger.exception("configurar_dvr worker error job=%s", job_id)
        ok = False
    finally:
        # Remove registro desta thread — output volta ao stdout original
        _thread_local.log_queue = None
        _thread_local.log_buf   = ""
    _finish_job(job_id, ok)


# =============================================================================
# ROTAS
# =============================================================================

@bp.route("/")
@login_required
def configurar():
    configs = []
    if os.path.isdir(_CONFIGS_DIR):
        configs = sorted(f for f in os.listdir(_CONFIGS_DIR) if f.lower().endswith(".bin"))
    db = get_db()
    desconfigurados = db.execute("""
        SELECT m.dvr_id, d.codigo, d.nome_local, d.zona,
               COALESCE(d.cliente, d.zona, '') AS secretaria,
               m.offline_desde, m.verificado_em
        FROM dvr_monitor m
        JOIN dvrs d ON d.id = m.dvr_id
        WHERE m.status IN ('DESCONFIGURADO','ERRO DE HD+DESCONFIGURADO')
          AND d.ativo = 1
        ORDER BY m.offline_desde ASC
    """).fetchall()
    desconfigurados = [dict(r) for r in desconfigurados]
    return render_template("configurar_dvr.html",
                           title="Configurar DVR",
                           configs_disponiveis=configs,
                           desconfigurados=desconfigurados)


# ---------------------------------------------------------------------------
# GET /configurar/api/buscar?q=<codigo_ou_ip>&porta=<porta>
# ---------------------------------------------------------------------------

@bp.route("/api/buscar")
@login_required
@csrf.exempt
def api_buscar():
    q     = request.args.get("q", "").strip().upper()
    porta = int(request.args.get("porta", PORTA_HTTP_PADRAO) or PORTA_HTTP_PADRAO)

    if not q:
        return jsonify({"ok": False, "erro": "Parâmetro q obrigatório."}), 400

    db  = get_db()

    # Tenta por código, depois por IP
    row = db.execute(
        "SELECT * FROM dvrs WHERE UPPER(codigo) = ? AND ativo = 1", (q,)
    ).fetchone()
    if not row:
        row = db.execute(
            "SELECT * FROM dvrs WHERE ip = ? AND ativo = 1", (q.lower(),)
        ).fetchone()

    if not row:
        return jsonify({"ok": False, "erro": f"DVR '{q}' não encontrado no banco."}), 404

    # Ping rápido
    online = dvr_online(row["ip"], porta, timeout=3)

    # Arquivo de config disponível para este modelo
    modelo_real = (row["modelo_detectado"] or row["modelo"] or "").strip()
    arq_config  = _arquivo_para_modelo(modelo_real)

    # Diagnóstico mais recente (sem coluna id — usar verificado_em)
    diag = db.execute(
        """SELECT firmware, build_fw, serial,
                  hd_status, hd_uso_pct, hd_livre_gb, hd_capacidade_gb,
                  canais_ativos, canais_total, gravando_hoje,
                  data_hora_status, verificado_em
           FROM dvr_diagnostico_struct
           WHERE dvr_id = ?
           ORDER BY verificado_em DESC LIMIT 1""",
        (row["id"],)
    ).fetchone()

    # Monitor: status atual, senha, gravação
    mon = db.execute(
        "SELECT status, senha_ok, verificado_em, detalhe_hd, detalhe_grav, sub_estado "
        "FROM dvr_monitor WHERE dvr_id = ?",
        (row["id"],)
    ).fetchone()

    return jsonify({
        "ok":             True,
        "id":             row["id"],
        "codigo":         row["codigo"],
        "ip":             row["ip"],
        "porta":          porta,
        "modelo":         modelo_real,
        "canais":         row["canais_detectados"] or row["canais"],
        "tipo":           row["tipo_stream_detectado"] or row["tipo_stream"],
        "numero_serie":   row["numero_serie"] or "",
        "nome_local":     row["nome_local"] or "",
        "zona":           row["zona"] or "",
        "bairro":         row["bairro"] or "",
        "cliente":        row["cliente"] or "",
        "online":         online,
        "arq_config":     arq_config,
        # diagnóstico
        "firmware":       (diag["firmware"]  if diag else "") or "",
        "build_fw":       (diag["build_fw"]  if diag else "") or "",
        "hd_status":      (diag["hd_status"] if diag else "") or "",
        "hd_uso_pct":     diag["hd_uso_pct"]      if diag else None,
        "hd_livre_gb":    diag["hd_livre_gb"]      if diag else None,
        "hd_cap_gb":      diag["hd_capacidade_gb"] if diag else None,
        "canais_ativos":  diag["canais_ativos"]    if diag else None,
        "gravando_hoje":  bool(diag["gravando_hoje"]) if diag else None,
        "data_hora_status": (diag["data_hora_status"] if diag else "") or "",
        "diag_em":        (diag["verificado_em"]   if diag else "") or "",
        # monitor
        "mon_status":     (mon["status"]       if mon else "") or "",
        "mon_senha_ok":   (mon["senha_ok"]     if mon else "") or "",
        "mon_detalhe_hd": (mon["detalhe_hd"]   if mon else "") or "",
        "mon_grav":       (mon["detalhe_grav"] if mon else "") or "",
        "mon_em":         (mon["verificado_em"] if mon else "") or "",
    })


def _arquivo_para_modelo(modelo):
    """Retorna nome do .bin em configs/ para o modelo, ou '' se não existir."""
    if not modelo or not os.path.isdir(_CONFIGS_DIR):
        return ""
    import re
    def _san_hifen(m):
        return re.sub(r'[/\\]', '-', m).replace(' ', '_').strip('-')
    def _san_sem(m):
        return re.sub(r'[/\\]', '', m).replace(' ', '_').strip('-')

    base_h = _san_hifen(modelo)
    base_s = _san_sem(modelo)
    vistos, cands = [], []
    for nome in [base_h, base_s]:
        if nome and nome not in vistos:
            vistos.append(nome); cands.append(nome)
    for base in [base_h, base_s]:
        partes = base.split("-")
        for i in range(len(partes) - 1, 0, -1):
            c = "-".join(partes[:i])
            if c and c not in vistos:
                vistos.append(c); cands.append(c)
    for c in cands:
        if os.path.isfile(os.path.join(_CONFIGS_DIR, c + ".bin")):
            return c + ".bin"
    return ""


# ---------------------------------------------------------------------------
# POST /configurar/api/info  — lê info do DVR via ISAPI (Digest Auth)
# ---------------------------------------------------------------------------

def _ler_info_dvr(ip: str, porta: int, senha: str) -> dict:
    """Lê /ISAPI/System/deviceInfo via Digest Auth. Retorna dict com campos."""
    resultado = {
        "modelo": "", "numero_serie": "", "firmware": "",
        "build_fw": "", "canais": None, "arq_config": "", "erro_info": "",
    }
    if not senha:
        return resultado
    try:
        import requests as _req
        from requests.auth import HTTPDigestAuth
        import xml.etree.ElementTree as ET

        url = f"http://{ip}:{porta}/ISAPI/System/deviceInfo"
        r = _req.get(url, auth=HTTPDigestAuth("admin", senha), timeout=8)
        if r.status_code != 200:
            resultado["erro_info"] = f"HTTP {r.status_code}"
            return resultado

        root = ET.fromstring(r.content)
        ns = root.tag.split("}")[0].lstrip("{") if "}" in root.tag else ""
        def _f(tag):
            el = root.find(f"{{{ns}}}{tag}") if ns else root.find(tag)
            return (el.text or "").strip() if el is not None else ""

        resultado["modelo"]       = _f("model") or _f("deviceName")
        resultado["numero_serie"] = _f("serialNumber")
        resultado["firmware"]     = _f("firmwareVersion")
        resultado["build_fw"]     = _f("firmwareReleasedDate")
        enc = _f("encoderNum")
        resultado["canais"]       = int(enc) if enc.isdigit() else None
        resultado["arq_config"]   = _arquivo_para_modelo(resultado["modelo"])
    except Exception as exc:
        resultado["erro_info"] = str(exc)
    return resultado


def _ip_interno(ip) -> bool:
    """Os DVRs ficam em rede privada (10.x/172.16-31/192.168). Bloqueia usar o
    servidor para sondar qualquer IP:porta de fora levando a senha junto (SSRF)."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private and not a.is_loopback and not a.is_link_local


@bp.route("/api/info", methods=["POST"])
@login_required
@csrf.exempt
def api_info():
    dados = request.get_json(force=True) or {}
    ip    = (dados.get("ip") or "").strip()
    porta = int(dados.get("porta") or PORTA_HTTP_PADRAO)
    senha = (dados.get("senha") or "").strip()
    if not ip:
        return jsonify({"ok": False, "erro": "IP obrigatório."}), 400
    if not _ip_interno(ip):
        return jsonify({"ok": False, "erro": "IP fora da rede interna."}), 400
    online = dvr_online(ip, porta, timeout=3)
    info   = _ler_info_dvr(ip, porta, senha) if online else {"erro_info": "DVR offline"}
    return jsonify({"ok": True, "ip": ip, "porta": porta, "online": online, **info})


# ---------------------------------------------------------------------------
# POST /configurar/api/executar
# ---------------------------------------------------------------------------

@bp.route("/api/executar", methods=["POST"])
@login_required
@csrf.exempt
def api_executar():
    dados   = request.get_json(force=True) or {}
    acao    = dados.get("acao", "")
    ip      = (dados.get("ip") or "").strip()
    porta   = int(dados.get("porta") or PORTA_HTTP_PADRAO)
    senha   = (dados.get("senha") or "").strip()
    codigo  = (dados.get("codigo") or "").strip()
    canais  = dados.get("canais") or None
    if canais:
        canais = int(canais)

    if ip and not _ip_interno(ip):
        return jsonify({"ok": False, "erro": "IP fora da rede interna."}), 400
    if not acao:
        return jsonify({"ok": False, "erro": "Ação não informada."}), 400

    # Para acoes que aceitam código como alternativa ao IP, resolve o IP pelo banco
    _acoes_aceita_codigo = {"atualizar", "deletar_temp", "deletar_usuarios"}
    if not ip and acao in _acoes_aceita_codigo and codigo:
        db  = get_db()
        row = db.execute(
            "SELECT ip FROM dvrs WHERE UPPER(codigo) = ? AND ativo = 1",
            (codigo.upper(),)
        ).fetchone()
        if row:
            ip = row["ip"]

    if not ip:
        return jsonify({"ok": False, "erro": "IP não informado."}), 400

    try:
        cdvr, icfg = _importar_modulos()
    except Exception as exc:
        return jsonify({"ok": False, "erro": f"Erro ao importar módulos: {exc}"}), 500

    acoes_map = {
        "novo_dvr": {
            "fn":     cdvr.novo_dvr,
            "kwargs": {"ip": ip, "senha": senha, "porta_http": porta,
                       "_auto_confirmar": True},
        },
        "terceirizado": {
            "fn":     cdvr.novo_dvr_terceirizado,
            "kwargs": {"ip": ip, "senha": senha, "porta_http": porta,
                       "_auto_confirmar": True},
        },
        "atualizar": {
            "fn":     cdvr.atualizar_usuarios_ip,
            "kwargs": {"ip": ip, "porta_http": porta,
                       "canais": canais, "_auto_confirmar": True},
        },
        "importar_config": {
            "fn":     icfg.importar_config,
            "kwargs": {"ip": ip, "senha_admin": senha, "porta_http": porta},
        },
        "deletar_temp": {
            "fn":     cdvr.deletar_usuario_temp,
            "kwargs": {"ip": ip, "senha": senha, "porta_http": porta,
                       "_auto_confirmar": True},
        },
        "deletar_usuarios": {
            "fn":     cdvr.deletar_usuarios,
            "kwargs": {"ip": ip, "senha": senha, "porta_http": porta,
                       "_auto_confirmar": True},
        },
    }

    if acao not in acoes_map:
        return jsonify({"ok": False, "erro": f"Ação desconhecida: {acao}"}), 400

    job_id, _ = _new_job()
    mapa      = acoes_map[acao]
    t = threading.Thread(
        target=_run_worker,
        args=(job_id, mapa["fn"], mapa["kwargs"]),
        daemon=True,
    )
    t.start()

    logger.info("configurar: job=%s acao=%s ip=%s porta=%s user=%s",
                job_id, acao, ip, porta, current_user.username)
    return jsonify({"ok": True, "job_id": job_id})


# ---------------------------------------------------------------------------
# GET  /configurar/usuarios              — sub-página de gestão de usuários
# POST /configurar/api/credentials/listar
# POST /configurar/api/credentials/salvar
# POST /configurar/api/credentials/excluir
# ---------------------------------------------------------------------------

@bp.route("/usuarios")
@login_required
def usuarios():
    return render_template("configurar_usuarios.html", title="Gerenciar Usuários DVR")


@bp.route("/api/credentials/listar", methods=["POST"])
@login_required
@csrf.exempt
def api_creds_listar():
    try:
        data = _ler_creds()
    except Exception as exc:
        return jsonify({"ok": False, "erro": str(exc)}), 500
    return jsonify({
        "ok": True,
        "usuarios_padrao":       data.get("usuarios_padrao", []),
        "usuarios_terceirizado": data.get("usuarios_terceirizado", []),
    })


@bp.route("/api/credentials/salvar", methods=["POST"])
@login_required
@csrf.exempt
def api_creds_salvar():
    """Adiciona ou edita um usuário em usuarios_padrao ou usuarios_terceirizado.
    Body JSON:
      { "perfil": "padrao"|"terceirizado",
        "nome_original": "tecnico",   ← omitir em inclusão nova
        "nome": "tecnico", "senha": "<senha tecnico>", "nivel": "Operator" }
    """
    dados = request.get_json(force=True) or {}
    perfil = dados.get("perfil", "padrao")
    chave  = "usuarios_terceirizado" if perfil == "terceirizado" else "usuarios_padrao"

    nome_orig = (dados.get("nome_original") or "").strip()
    nome      = (dados.get("nome")  or "").strip()
    senha     = (dados.get("senha") or "").strip()
    nivel     = (dados.get("nivel") or "Viewer").strip()

    if not nome or not senha:
        return jsonify({"ok": False, "erro": "Nome e senha são obrigatórios."}), 400
    if nivel not in ("Operator", "Viewer", "Administrator"):
        return jsonify({"ok": False, "erro": "Nível inválido."}), 400

    try:
        data  = _ler_creds()
        lista = data.setdefault(chave, [])

        # Edição?
        if nome_orig:
            for u in lista:
                if u.get("nome") == nome_orig:
                    u["nome"]  = nome
                    u["senha"] = senha
                    u["nivel"] = nivel
                    _salvar_creds(data)
                    return jsonify({"ok": True, "acao": "editado"})
            return jsonify({"ok": False, "erro": f"Usuário '{nome_orig}' não encontrado."}), 404

        # Inclusão
        if any(u.get("nome") == nome for u in lista):
            return jsonify({"ok": False, "erro": f"Usuário '{nome}' já existe."}), 409
        lista.append({"nome": nome, "senha": senha, "nivel": nivel})
        _salvar_creds(data)
        return jsonify({"ok": True, "acao": "criado"})
    except Exception as exc:
        return jsonify({"ok": False, "erro": str(exc)}), 500


@bp.route("/api/credentials/excluir", methods=["POST"])
@login_required
@csrf.exempt
def api_creds_excluir():
    """Body JSON: { "perfil": "padrao"|"terceirizado", "nome": "tecnico" }"""
    dados  = request.get_json(force=True) or {}
    perfil = dados.get("perfil", "padrao")
    chave  = "usuarios_terceirizado" if perfil == "terceirizado" else "usuarios_padrao"
    nome   = (dados.get("nome") or "").strip()

    if not nome:
        return jsonify({"ok": False, "erro": "Nome obrigatório."}), 400
    try:
        data   = _ler_creds()
        lista  = data.get(chave, [])
        antes  = len(lista)
        data[chave] = [u for u in lista if u.get("nome") != nome]
        if len(data[chave]) == antes:
            return jsonify({"ok": False, "erro": f"Usuário '{nome}' não encontrado."}), 404
        _salvar_creds(data)
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "erro": str(exc)}), 500


# ---------------------------------------------------------------------------
# GET /configurar/api/stream/<job_id>   — Server-Sent Events
# ---------------------------------------------------------------------------

@bp.route("/api/stream/<job_id>")
@login_required
@csrf.exempt
def api_stream(job_id):

    def _generate():
        job = _JOBS.get(job_id)
        if not job:
            yield "data: {\"type\":\"error\",\"text\":\"Job não encontrado.\"}\n\n"
            return

        q = job["q"]
        while True:
            try:
                item = q.get(timeout=30)
            except queue.Empty:
                # keepalive
                yield ": keepalive\n\n"
                if _JOBS.get(job_id, {}).get("status") != "running":
                    break
                continue

            if item is None:
                # sentinela de fim
                status = _JOBS.get(job_id, {}).get("status", "ok")
                yield f"data: {{\"type\":\"done\",\"status\":\"{status}\"}}\n\n"
                break

            import json as _json
            yield f"data: {_json.dumps(item, ensure_ascii=False)}\n\n"

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control":   "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# =============================================================================
# CONFIGURAR EM LOTE — descoberta (SADP) + provisionamento de DVRs novos
# Reusa o job store / _run_worker / _finish_job / api_stream acima.
# Admin-only (bloqueado p/ operador no before_request; monitor ja nao acessa).
# =============================================================================

def _importar_ativador():
    """Importa os scripts standalone de ativacao (cftv_app/ no sys.path)."""
    raiz = BASE_DIR
    if raiz not in sys.path:
        sys.path.insert(0, raiz)
    import ativar_dvr as _adv
    import importar_config as _icfg
    return _adv, _icfg


def _sem_log(fn, *args, **kwargs):
    """
    Executa fn silenciando o stdout capturado APENAS desta thread (o writer e
    thread-local): as saidas verbosas das funcoes internas vao para o stdout real
    (log do servidor) em vez da fila SSE — mantendo o log do lote simples.
    """
    q = getattr(_thread_local, "log_queue", None)
    _thread_local.log_queue = None
    try:
        return fn(*args, **kwargs)
    finally:
        _thread_local.log_queue = q


def _worker_lote(ips, porta, senha, importar, delay, perfil="padrao"):
    """
    Provisiona uma lista de IPs, emitindo um log SIMPLES por IP:
      '<ip> | ativando' -> '... | configurando' -> '... | finalizado (admin=...)'.
    O detalhe verboso de cada etapa vai para o log do servidor (via _sem_log).
    perfil: "padrao" ou "terceirizado" (inclui o usuario 'temp').
    """
    adv, icfg = _importar_ativador()
    total = len(ips)
    print(f"Provisionamento em lote iniciado — {total} DVR(s) — perfil: {perfil}.")
    for idx, ip in enumerate(ips, 1):
        ip = str(ip).strip()
        if not ip:
            continue
        try:
            print(f"{ip} | ({idx}/{total}) ativando...")
            ok_a, senha_a = _sem_log(adv.ativar_dvr, ip, porta, senha, _auto=True)
            if not ok_a:
                print(f"{ip} | FALHA na ativacao")
                continue

            print(f"{ip} | configurando (usuarios + senha admin)...")
            ok_u, nova, modelo, fw = _sem_log(
                adv.cadastrar_usuarios_e_admin, ip, porta, senha_a,
                _auto=True, perfil_usuarios=perfil)

            imp_ok, msg_rej = adv._avaliar_config(modelo, fw)
            if importar and nova and imp_ok:
                print(f"{ip} | importando config (modelo={modelo or '?'}, fw={fw or '?'})...")
                _sem_log(_dormir, delay)
                # NAO silenciado: mostra o motivo/resultado (modelo/.bin, firmware, envio)
                icfg.importar_config(ip, nova, porta_http=porta)
            elif importar and nova and not imp_ok:
                print(f"{ip} | config NAO aplicada — {msg_rej or 'regra 4.8xx'}")

            if ok_u and nova:
                print(f"{ip} | finalizado (admin={nova})")
            else:
                print(f"{ip} | finalizado com AVISOS (verifique admin/usuarios)")
        except SystemExit as exc:
            print(f"{ip} | FALHA (SystemExit): {exc}")
        except Exception as exc:
            print(f"{ip} | FALHA: {type(exc).__name__}: {exc}")
    print("Provisionamento em lote concluido.")


def _dormir(segundos):
    import time as _t
    _t.sleep(max(0, int(segundos or 0)))


# ---------------------------------------------------------------------------
# GET /configurar/lote — pagina (admin)
# ---------------------------------------------------------------------------

@bp.route("/lote")
@login_required
def lote():
    try:
        senha_ativ = _ler_creds().get("admin", {}).get("senha_ativacao", "")
    except Exception:
        senha_ativ = ""
    return render_template("configurar_lote.html", title="Configurar DVRs em lote",
                           senha_ativacao=senha_ativ)


# ---------------------------------------------------------------------------
# POST /configurar/api/lote/scan — varredura SADP (sincrona, ~6s)
# ---------------------------------------------------------------------------

@bp.route("/api/lote/scan", methods=["POST"])
@login_required
@csrf.exempt
def api_lote_scan():
    try:
        adv, _ = _importar_ativador()
        data = request.get_json(silent=True) or {}
        timeout = int(data.get("timeout", 6))
        dvrs = adv.descobrir_dvrs(timeout=timeout, verbose=False)
        out = [{
            "ip":       d.get("ip", ""),
            "modelo":   d.get("modelo", "") or d.get("descricao", ""),
            "serial":   d.get("serial", ""),
            "porta":    d.get("http_port", PORTA_FABRICA),
            "ativado":  bool(d.get("ativado")),
            "conhecido": bool(d.get("ativado_conhecido")),
        } for d in dvrs]
        return jsonify({"ok": True, "dvrs": out})
    except Exception as exc:
        logger.exception("lote scan error")
        return jsonify({"ok": False, "erro": f"{type(exc).__name__}: {exc}"}), 500


# ---------------------------------------------------------------------------
# POST /configurar/api/lote/executar — inicia provisionamento em background
# ---------------------------------------------------------------------------

@bp.route("/api/lote/executar", methods=["POST"])
@login_required
@csrf.exempt
def api_lote_executar():
    data = request.get_json(silent=True) or {}
    ips  = [str(x).strip() for x in data.get("ips", []) if str(x).strip()]
    if not ips:
        return jsonify({"ok": False, "erro": "Nenhum IP selecionado."}), 400
    porta    = int(data.get("porta", PORTA_FABRICA))
    senha    = (data.get("senha") or "").strip() or None
    importar = bool(data.get("importar", True))
    delay    = int(data.get("delay", 5))
    perfil   = "terceirizado" if str(data.get("perfil", "padrao")) == "terceirizado" else "padrao"

    job_id, _ = _new_job()
    t = threading.Thread(
        target=_run_worker,
        args=(job_id, _worker_lote,
              {"ips": ips, "porta": porta, "senha": senha,
               "importar": importar, "delay": delay, "perfil": perfil}),
        daemon=True)
    t.start()
    return jsonify({"ok": True, "job_id": job_id})
