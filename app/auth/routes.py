# -*- coding: utf-8 -*-
import sqlite3
import logging
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, session
from flask_login import login_user, logout_user, login_required, current_user

bp = Blueprint("auth", __name__)
from ..extensions import limiter, csrf
from ..database import get_db
from ..models import (PainelUser, _hash_senha, _verificar_senha,
                       NIVEL_MONITOR, NIVEL_OPERADOR, NIVEL_ADMIN, NIVEL_SUPERADMIN)
from ..utils import texto_limpo, _audit

logger = logging.getLogger("hermes")


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dvrs.index"))
    if request.method == "POST":
        username = texto_limpo(request.form.get("username"))
        senha    = texto_limpo(request.form.get("senha"))
        db       = get_db()
        row = db.execute(
            "SELECT id, username, senha_hash, nivel FROM painel_users"
            " WHERE username = ? AND ativo = 1",
            (username,),
        ).fetchone()
        if row and _verificar_senha(senha, row["senha_hash"]):
            user = PainelUser(row["id"], row["username"], row["nivel"])
            lembrar = request.form.get("lembrar") == "1"
            session.permanent = True                  # 12 h renovadas a cada uso
            login_user(user, remember=lembrar)        # "Manter conectado": 30 dias
            logger.info("Login: %s (ip=%s%s)", username, request.remote_addr,
                        ", manter conectado" if lembrar else "")
            _audit("login", "usuario=" + username)
            from ..utils import next_seguro
            next_page = next_seguro(request.args.get("next"))   # sem open redirect
            if not next_page:
                next_page = (url_for("monitoramento.dashboard")
                             if user.is_monitor else url_for("dvrs.index"))
            return redirect(next_page)
        logger.warning("Login falhou: %s (ip=%s)", username, request.remote_addr)
        flash("Usuario ou senha incorretos.", "danger")
    return render_template("login.html")


def _mesma_origem():
    """POST veio de uma pagina do proprio painel? (Origin, ou Referer na falta).
    Navegador sempre manda Origin em POST de outro site."""
    from urllib.parse import urlsplit
    fonte = request.headers.get("Origin") or request.headers.get("Referer") or ""
    return bool(fonte) and urlsplit(fonte).netloc == request.host


@bp.route("/logout", methods=["POST"])
@csrf.exempt   # token CSRF expira em 1 h: "Sair" numa aba antiga falharia; vale a origem
@login_required
def logout():
    if not _mesma_origem():
        logger.warning("Logout recusado: origem externa (ip=%s)", request.remote_addr)
        return redirect(url_for("dvrs.index"))
    logger.info("Logout: %s", current_user.username)
    logout_user()
    flash("Sessao encerrada.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/painel-usuarios")
@login_required
def painel_usuarios_lista():
    db   = get_db()
    rows = db.execute(
        "SELECT id, username, nivel, ativo, criado_em FROM painel_users"
        " WHERE nivel < 3 ORDER BY nivel DESC, id"
    ).fetchall()
    return render_template("painel_usuarios.html", painel_users=rows)


@bp.route("/painel-usuarios/novo", methods=["POST"])
@login_required
def painel_usuario_novo():
    if not current_user.is_admin:
        flash("Acesso restrito a administradores.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    username = texto_limpo(request.form.get("username"))
    senha    = texto_limpo(request.form.get("senha"))
    nivel    = int(request.form.get("nivel", NIVEL_OPERADOR))
    if nivel not in (NIVEL_MONITOR, NIVEL_OPERADOR, NIVEL_ADMIN):
        nivel = NIVEL_OPERADOR
    if not username or not senha:
        flash("Usuario e senha sao obrigatorios.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    if len(senha) < 8:
        flash("A senha deve ter pelo menos 8 caracteres.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    db = get_db()
    try:
        db.execute(
            "INSERT INTO painel_users (username, senha_hash, nivel) VALUES (?, ?, ?)",
            (username, _hash_senha(senha), nivel),
        )
        db.commit()
        flash(f"Usuario {username} criado com sucesso.", "success")
    except sqlite3.IntegrityError:
        flash("Ja existe um usuario com esse nome.", "danger")
    return redirect(url_for("auth.painel_usuarios_lista"))


@bp.route("/painel-usuarios/alterar-senha/<int:id>", methods=["POST"])
@login_required
def painel_usuario_alterar_senha(id):
    if not current_user.is_admin and current_user.id != id:
        flash("Sem permissao para alterar senha de outro usuario.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    senha_nova = texto_limpo(request.form.get("senha_nova"))
    if len(senha_nova) < 8:
        flash("A nova senha deve ter pelo menos 8 caracteres.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    db = get_db()
    alvo = db.execute("SELECT username, nivel FROM painel_users WHERE id = ?", (id,)).fetchone()
    if not alvo:
        flash("Usuario nao encontrado.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    # Admin (nivel 2) nao mexe no superadmin (nivel 3): antes trocava a senha dele
    # e assumia a conta. O proprio superadmin continua trocando a sua.
    if int(alvo["nivel"]) >= 3 and not current_user.is_superadmin:
        _audit("alterar_senha_painel_NEGADO", "alvo=" + alvo["username"])
        flash("Somente o superadmin pode alterar a senha de um superadmin.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    db.execute("UPDATE painel_users SET senha_hash = ? WHERE id = ?",
               (_hash_senha(senha_nova), id))
    db.commit()
    _audit("alterar_senha_painel", "alvo=" + alvo["username"])
    flash("Senha alterada com sucesso.", "success")
    return redirect(url_for("auth.painel_usuarios_lista"))


@bp.route("/painel-usuarios/alternar-ativo/<int:id>", methods=["POST"])
@login_required
def painel_usuario_alternar_ativo(id):
    if not current_user.is_admin:
        flash("Acesso restrito a administradores.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    if id == current_user.id:
        flash("Voce nao pode desativar sua propria conta.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    db  = get_db()
    row = db.execute("SELECT username, nivel, ativo FROM painel_users WHERE id = ?", (id,)).fetchone()
    if row:
        # Admin nao desativa/reativa o superadmin (mesma protecao do alterar_nivel)
        if int(row["nivel"]) >= 3 and not current_user.is_superadmin:
            _audit("alternar_ativo_painel_NEGADO", "alvo=" + row["username"])
            flash("Somente o superadmin pode desativar um superadmin.", "danger")
            return redirect(url_for("auth.painel_usuarios_lista"))
        db.execute("UPDATE painel_users SET ativo = ? WHERE id = ?",
                   (0 if row["ativo"] else 1, id))
        db.commit()
        _audit("alternar_ativo_painel",
               "alvo=" + row["username"] + " ativo=" + ("0" if row["ativo"] else "1"))
    return redirect(url_for("auth.painel_usuarios_lista"))


@bp.route("/painel-usuarios/alterar-nivel/<int:id>", methods=["POST"])
@login_required
def painel_usuario_alterar_nivel(id):
    if not current_user.is_admin:
        flash("Acesso restrito a administradores.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    if id == current_user.id:
        flash("Voce nao pode alterar o proprio nivel.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    nivel = int(request.form.get("nivel", NIVEL_OPERADOR))
    if nivel not in (NIVEL_MONITOR, NIVEL_OPERADOR, NIVEL_ADMIN):
        flash("Nivel invalido.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    db  = get_db()
    row = db.execute(
        "SELECT username, nivel FROM painel_users WHERE id = ? AND nivel < 3", (id,)
    ).fetchone()
    if not row:
        flash("Usuario nao encontrado ou protegido.", "danger")
        return redirect(url_for("auth.painel_usuarios_lista"))
    db.execute("UPDATE painel_users SET nivel = ? WHERE id = ?", (nivel, id))
    db.commit()
    _audit("alterar_nivel_painel", "user=" + row["username"] + " nivel=" + str(nivel))
    flash(f"Nivel de {row['username']} atualizado.", "success")
    return redirect(url_for("auth.painel_usuarios_lista"))
