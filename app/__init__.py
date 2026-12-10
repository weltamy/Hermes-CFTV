# -*- coding: utf-8 -*-
"""
app/__init__.py

Application factory: create_app() monta extensions, blueprints, handlers
de erro e before_request, depois inicia threads de monitoramento.
"""
import os
import json
import logging
import secrets
from datetime import datetime, timedelta

# Carrega .env da raiz do projeto — seguro para serviços (cwd pode ser diferente)
try:
    from dotenv import load_dotenv
    from .utils import BASE_DIR as _BD
    load_dotenv(os.path.join(_BD, ".env"))
except ImportError:
    pass  # python-dotenv opcional — variáveis devem estar no ambiente do serviço

from flask import Flask, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from flask_wtf.csrf import CSRFError
from flask_limiter.errors import RateLimitExceeded

from .extensions import csrf, limiter, login_manager
from .database import get_db, close_db, init_db, DB_PATH
from .utils import exportar_json, garantir_pastas, JSON_PATH, LOG_DIR, LOG_PATH, BASE_DIR
from .models import _hash_senha, NIVEL_MONITOR, NIVEL_OPERADOR

logger = logging.getLogger("hermes")


def _configurar_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    log = logging.getLogger("hermes")
    log.setLevel(logging.INFO)
    if log.handlers:
        return log
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    # Rotativo: o painel.log chegou a 48 MB e o leitor /logs percorre o arquivo
    # inteiro a cada refresh. 10 MB x 5 arquivos.
    from logging.handlers import RotatingFileHandler
    fh  = RotatingFileHandler(LOG_PATH, maxBytes=10 * 1024 * 1024,
                              backupCount=5, encoding="utf-8", delay=True)
    fh.setFormatter(fmt)
    log.addHandler(fh)
    # Na tela so quando roda num terminal (python wsgi.py). Como servico, o NSSM grava
    # o stderr em painel_stderr.log e cada linha saia la DUAS vezes (este handler +
    # o logger raiz), copia do painel.log. Agora o stderr so recebe erro de verdade
    # (traceback fora do logger, avisos de bibliotecas). Igual ao worker.py.
    import sys as _sys
    if _sys.stderr is not None and _sys.stderr.isatty():
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        log.addHandler(sh)
    log.propagate = False
    return log


# (2.3b) _configurar_logging() agora roda dentro do create_app: scripts que
# importam app.dvr_repo/app.crypto nao penduram um RotatingFileHandler no
# painel.log (rotacao concorrente entre processos falha no Windows).


def create_app():
    _configurar_logging()
    secret_key   = os.environ.get("FLASK_SECRET_KEY", "")
    panel_token  = os.environ.get("PANEL_API_TOKEN",  "")

    if not secret_key:
        raise RuntimeError(
            "[SEGURANCA] FLASK_SECRET_KEY nao definida. "
            "Defina a variavel de ambiente antes de iniciar o painel."
        )
    if not panel_token:
        raise RuntimeError(
            "[SEGURANCA] PANEL_API_TOKEN nao definida. "
            "Defina a variavel de ambiente antes de iniciar o painel."
        )

    app = Flask(
        __name__,
        template_folder=os.path.join(BASE_DIR, "templates"),
        static_folder=os.path.join(BASE_DIR, "static"),
        instance_relative_config=True,
    )
    app.config["SECRET_KEY"]          = secret_key
    app.config["WTF_CSRF_TIME_LIMIT"] = 3600
    app.config["MAX_CONTENT_LENGTH"]  = 10 * 1024 * 1024
    app.config["WTF_CSRF_SSL_STRICT"] = False
    # Cookies de sessao: SameSite=Lax -> o navegador nao manda o cookie em POST
    # vindo de outro site (fecha o CSRF das rotas JSON com @csrf.exempt, como
    # /configurar/api/*). HttpOnly: JavaScript nao le o cookie. (Sem Secure: o
    # painel roda em HTTP na rede interna.)
    app.config["SESSION_COOKIE_SAMESITE"]  = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"]  = True
    app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"
    app.config["REMEMBER_COOKIE_HTTPONLY"] = True
    # Nomes proprios: o painel do croqui (porta 5100, mesmo host) tambem e Flask e cookie nao
    # separa por porta -- com o nome padrao "session" um derrubava o login do outro.
    app.config["SESSION_COOKIE_NAME"]        = "hermes_session"
    app.config["REMEMBER_COOKIE_NAME"]       = "hermes_lembrar"
    # Sessao de 12 h renovada a cada uso; "Manter conectado" no login = 30 dias.
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)
    app.config["REMEMBER_COOKIE_DURATION"]   = timedelta(days=30)

    # Static (CSS/JS/logos) com cache de 7 dias no navegador. Nos templates use
    # static_v('css/x.css'): poe ?v=<mtime> na URL, entao arquivo alterado = URL
    # nova e o navegador busca de novo sem esperar o cache vencer.
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 7 * 24 * 3600

    @app.context_processor
    def _ctx_static_v():
        def static_v(filename):
            try:
                v = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
            except OSError:
                v = 0
            return url_for("static", filename=filename, v=v)
        return {"static_v": static_v}

    # Porta HTTP padrao/de fabrica (hermes.toml, [dvr]) para os templates.
    from dvr_core.config import PORTA_HTTP_PADRAO as _PHP, PORTA_FABRICA as _PF
    _portas_opcoes = list(dict.fromkeys([_PHP, _PF, 80, 8080]))
    # Marcas do registro (dvr_core/marcas.py + [marcas.*] do hermes.toml).
    from dvr_core import marcas as _marcas
    _marcas_lista = {k: v["nome"] for k, v in _marcas.MARCAS.items()}
    _marcas_ptz = list(_marcas.de_familia("isapi"))

    @app.context_processor
    def _ctx_portas():
        return {"porta_http_padrao": _PHP, "porta_fabrica": _PF,
                "portas_http_opcoes": _portas_opcoes,
                "marcas_lista": _marcas_lista, "marca_padrao": _marcas.PADRAO,
                "marcas_ptz": _marcas_ptz}

    # Compressao gzip (o Waitress nao comprime). So texto (HTML/JSON/CSS/JS) >= 1 KB,
    # resposta 2xx ja montada em memoria. Fica de fora: /stream/* (HLS), arquivos de
    # static/ (send_file em passthrough; ja tem cache longo), respostas em streaming
    # e exports (Excel/PDF). O ETag do /api/dashboard/devices continua o mesmo, entao
    # o 304 segue funcionando.
    import gzip as _gzip
    _GZIP_TIPOS = {"text/html", "application/json", "text/css", "text/plain",
                   "application/javascript", "text/javascript", "image/svg+xml"}

    @app.after_request
    def _gzip_resposta(resp):
        try:
            if (not 200 <= resp.status_code < 300
                    or resp.direct_passthrough or resp.is_streamed
                    or "Content-Encoding" in resp.headers
                    or request.path.startswith("/stream/")
                    or resp.mimetype not in _GZIP_TIPOS
                    or "gzip" not in request.headers.get("Accept-Encoding", "").lower()):
                return resp
            dados = resp.get_data()
            if len(dados) < 1024:
                return resp
            resp.set_data(_gzip.compress(dados, compresslevel=5))
            resp.headers["Content-Encoding"] = "gzip"
            resp.vary.add("Accept-Encoding")
        except Exception:
            logger.exception("gzip: falha ao comprimir %s (resposta enviada sem compressao)", request.path)
        return resp

    # Extensions
    csrf.init_app(app)
    limiter.init_app(app)
    login_manager.init_app(app)

    app.teardown_appcontext(close_db)

    # Blueprints
    from .auth          import bp as auth_bp
    from .dvrs          import bp as dvrs_bp
    from .usuarios      import bp as usuarios_bp
    from .monitoramento import bp as mon_bp
    from .midia         import bp as midia_bp
    from .logs          import bp as logs_bp
    from .api           import bp as api_bp
    from .relatorios    import bp as rel_bp
    from .configurar    import bp as configurar_bp
    from .stream        import bp as stream_bp
    from .mobile        import bp as mobile_bp   # versao smartphone (/m)
    from .topologia     import bp as topologia_bp  # esquemas interativos (/topologia)

    app.register_blueprint(auth_bp)
    app.register_blueprint(dvrs_bp)
    app.register_blueprint(usuarios_bp)
    app.register_blueprint(mon_bp)
    app.register_blueprint(midia_bp)
    app.register_blueprint(logs_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(rel_bp)
    app.register_blueprint(configurar_bp)
    app.register_blueprint(stream_bp)
    # Modulos opcionais (hermes.toml, [modulos])
    import hermes_config as _hc
    modulos = {m: _hc.ativo("modulos." + m) for m in _hc.cfg("modulos", {})}
    if modulos.get("mobile"):
        app.register_blueprint(mobile_bp)
    if modulos.get("topologia"):
        app.register_blueprint(topologia_bp)

    @app.context_processor
    def _ctx_modulos():
        return {"modulos": modulos, "nome_instalacao": _hc.cfg("instalacao.nome", "Hermes"),
                "rotulo": _rotulos}

    _rotulos = _hc.rotulos()

    # ── Controle de acesso por nivel ──────────────────────────────────────────

    # Rotas permitidas ao monitor (nivel=0)
    ROTAS_MONITOR = {
        "monitoramento.dashboard", "monitoramento.relacao_offline",
        "logs.visualizar_logs", "logs.logs_api",
        "api.api_dashboard_status", "api.api_dashboard_devices",
        "api.api_dashboard_check",  "api.api_dashboard_run_now",
        "api.api_action_testar",    "api.api_action_ajustar_datahora",
        "api.api_action_reiniciar", "api.api_action_desativar",
        "api.api_relacao_list",     "api.api_relacao_check",
        "api.api_health",
        "api.api_dashboard_historico", "api.health_check",
        "stream.stream_start", "stream.stream_hls_file",
        "stream.stream_ping",  "stream.stream_stop",
        # PTZ da speed dome — monitor tambem pode movimentar a camera
        "stream.stream_ptz",   "stream.stream_ptz_stop",
        "stream.stream_ptz_lente",
        # Topologia (esquemas interativos) -- leitura + ao vivo + prints do croqui
        "topologia.ver", "topologia.estado", "topologia.imagem",
        "auth.logout", "static",
    }

    # Rotas bloqueadas para operador (nivel=1)
    ROTAS_BLOQUEADAS_OPERADOR = {
        "auth.painel_usuarios_lista", "auth.painel_usuario_novo",
        "auth.painel_usuario_alterar_senha", "auth.painel_usuario_alternar_ativo",
        "usuarios.usuarios",          "usuarios.novo_usuario",
        "usuarios.editar_usuario",    "usuarios.excluir_usuario",
        "usuarios.alternar_ativo_usuario",
        # Configurar em lote (ativar/provisionar DVR novo) — so admin/superadmin
        "configurar.lote",
        "configurar.api_lote_scan",
        "configurar.api_lote_executar",
    }

    @app.before_request
    def verificar_nivel_acesso():
        if not current_user.is_authenticated:
            return
        # Rotas /api/* usam token — nunca redirecionar (retornaria HTML ao JS)
        if request.path.startswith("/api/"):
            return
        endpoint = request.endpoint or ""
        if current_user.is_monitor:
            if endpoint not in ROTAS_MONITOR and not endpoint.startswith("mobile."):
                return redirect(url_for("monitoramento.dashboard"))
        elif current_user.is_operador:
            if endpoint in ROTAS_BLOQUEADAS_OPERADOR:
                flash("Acesso restrito. Gestao de usuarios e exclusiva de administradores.", "danger")
                return redirect(url_for("monitoramento.dashboard"))

    # ── Error handlers ────────────────────────────────────────────────────────

    @app.errorhandler(RateLimitExceeded)
    def handle_rate_limit(e):
        logger.warning("Rate limit excedido: %s (ip=%s)", request.endpoint, request.remote_addr)
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "too_many_requests"}), 429
        flash("Muitas tentativas. Aguarde um momento.", "danger")
        return redirect(url_for("auth.login")), 429

    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        logger.warning("CSRF token invalido: %s (ip=%s)", e.description, request.remote_addr)
        flash("Sessao expirada ou requisicao invalida. Tente novamente.", "danger")
        return redirect(request.referrer or url_for("dvrs.index"))

    # ── Startup ───────────────────────────────────────────────────────────────

    with app.app_context():
        garantir_pastas()
        init_db()

        if not os.path.exists(JSON_PATH):
            exportar_json()
        else:
            try:
                with open(JSON_PATH, "r", encoding="utf-8") as jf:
                    jdata = json.load(jf)
                campos = {"version", "dvrs", "global_user", "global_passwords", "access_control"}
                faltando = campos - set(jdata.keys())
                if faltando:
                    logger.warning("saida_bot.json desatualizado (%s) -- regerando.", faltando)
                    exportar_json()
                elif jdata.get("version") != "1.7":
                    logger.info("saida_bot.json version=%s -- regerando.", jdata.get("version"))
                    exportar_json()
            except Exception as e:
                logger.warning("saida_bot.json invalido (%s) -- regerando.", e)
                exportar_json()

        # Fase 4: HERMES_THREADS=worker -> monitor/diagnostico/serial/retencao rodam
        # no servico Hermes-Worker (worker.py); o painel so le o estado pelo banco.
        from .worker_estado import modo as _modo_threads
        if _modo_threads() == "worker":
            logger.info("Rotinas de fundo: modo WORKER -- o painel NAO inicia monitor/"
                        "diagnostico/serial/retencao (servico Hermes-Worker).")
        else:
            from .rotinas import iniciar as _iniciar_rotinas   # lista unica (app/rotinas.py)
            logger.info("Rotinas de fundo no painel: %s",
                        ", ".join(_iniciar_rotinas("painel")) or "nenhuma")

        # Cria admin inicial se banco vazio
        db = get_db()
        count = db.execute("SELECT COUNT(*) FROM painel_users").fetchone()[0]
        if count == 0:
            senha_temp = secrets.token_urlsafe(12)
            db.execute(
                "INSERT INTO painel_users (username, senha_hash, nivel) VALUES (?, ?, 3)",
                ("admin", _hash_senha(senha_temp)),
            )
            db.commit()
            print(f"\n[Hermes] Primeiro acesso -- usuario criado automaticamente:")
            print(f"  Login: admin")
            print(f"  Senha: {senha_temp}")
            print(f"  Altere a senha em /painel-usuarios apos o primeiro login.\n")
            logger.info("Usuario admin inicial criado.")

    return app


def garantir_pastas():
    """Alias para import direto em wsgi.py se necessario."""
    from .utils import garantir_pastas as _gp
    _gp()
