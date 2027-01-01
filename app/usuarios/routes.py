# -*- coding: utf-8 -*-
import sqlite3
import logging
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

from ..database import get_db
from ..utils import (texto_limpo, exportar_json, obter_usuarios_acesso,
                      executar_aprovacao_solicitacao, executar_rejeicao_solicitacao)
bp = Blueprint("usuarios", __name__)


logger = logging.getLogger("hermes")


@bp.route("/usuarios")
@login_required
def usuarios():
    return render_template("usuarios.html", usuarios=obter_usuarios_acesso())


@bp.route("/usuarios/novo", methods=["POST"])
@login_required
def novo_usuario():
    if not current_user.is_admin:
        flash("Apenas administradores podem cadastrar usuarios.", "danger")
        return redirect(url_for("usuarios.usuarios"))
    nome     = texto_limpo(request.form.get("nome"))
    tid_txt  = texto_limpo(request.form.get("telegram_user_id"))
    tipo     = texto_limpo(request.form.get("tipo")).lower()
    ativo    = 1 if request.form.get("ativo") == "1" else 0
    days     = texto_limpo(request.form.get("access_days",  ""))
    start    = texto_limpo(request.form.get("access_start", ""))
    end      = texto_limpo(request.form.get("access_end",   ""))
    topologia = 1 if request.form.get("topologia") == "1" else 0
    erros    = []
    if not nome:
        erros.append("Nome e obrigatorio.")
    try:
        tid = int(tid_txt)
        if tid <= 0:
            erros.append("Telegram User ID deve ser positivo.")
    except Exception:
        erros.append("Telegram User ID invalido.")
        tid = 0
    if tipo not in {"admin", "operador", "comum"}:
        erros.append("Tipo invalido. Use admin, operador ou comum.")
    if erros:
        for e in erros:
            flash(e, "danger")
        return redirect(url_for("usuarios.usuarios"))
    db = get_db()
    try:
        db.execute(
            "INSERT INTO access_users (nome, telegram_user_id, tipo, ativo,"
            " access_days, access_start, access_end, topologia) VALUES (?,?,?,?,?,?,?,?)",
            (nome, tid, tipo, ativo, days, start, end, topologia),
        )
        db.commit()
        exportar_json()
        flash("Usuario cadastrado com sucesso.", "success")
    except sqlite3.IntegrityError:
        flash("Ja existe um usuario com esse Telegram User ID.", "danger")
    return redirect(url_for("usuarios.usuarios"))


@bp.route("/usuarios/editar/<int:id>", methods=["POST"])
@login_required
def editar_usuario(id):
    if not current_user.is_admin:
        flash("Apenas administradores podem editar usuarios.", "danger")
        return redirect(url_for("usuarios.usuarios"))
    nome    = texto_limpo(request.form.get("nome"))
    tid_txt = texto_limpo(request.form.get("telegram_user_id"))
    tipo    = texto_limpo(request.form.get("tipo")).lower()
    ativo   = 1 if request.form.get("ativo") == "1" else 0
    days    = texto_limpo(request.form.get("access_days",  ""))
    start   = texto_limpo(request.form.get("access_start", ""))
    end     = texto_limpo(request.form.get("access_end",   ""))
    # Ausente (linha de admin, que sempre tem acesso): mantem o valor gravado
    topologia = {"1": 1, "0": 0}.get(request.form.get("topologia"))
    try:
        tid = int(tid_txt)
    except Exception:
        flash("Telegram User ID invalido.", "danger")
        return redirect(url_for("usuarios.usuarios"))

    db = get_db()
    # Verificar duplicata excluindo o próprio registro
    conflito = db.execute(
        "SELECT id FROM access_users WHERE telegram_user_id = ? AND id != ?",
        (tid, id),
    ).fetchone()
    if conflito:
        flash("Ja existe outro usuario com esse Telegram User ID.", "danger")
        return redirect(url_for("usuarios.usuarios"))

    try:
        db.execute(
            "UPDATE access_users SET nome=?, telegram_user_id=?, tipo=?, ativo=?,"
            " access_days=?, access_start=?, access_end=?, topologia=COALESCE(?, topologia) WHERE id=?",
            (nome, tid, tipo, ativo, days, start, end, topologia, id),
        )
        db.commit()
        exportar_json()
        flash("Usuario atualizado com sucesso.", "success")
    except Exception as e:
        flash(f"Erro ao atualizar usuario: {e}", "danger")
    return redirect(url_for("usuarios.usuarios"))


@bp.route("/usuarios/excluir/<int:id>", methods=["POST"])
@login_required
def excluir_usuario(id):
    if not current_user.is_admin:
        flash("Apenas administradores podem excluir usuarios.", "danger")
        return redirect(url_for("usuarios.usuarios"))
    db = get_db()
    db.execute("DELETE FROM access_users WHERE id = ?", (id,))
    db.commit()
    exportar_json()
    flash("Usuario excluido com sucesso.", "success")
    return redirect(url_for("usuarios.usuarios"))


@bp.route("/usuarios/alternar-ativo/<int:id>", methods=["POST"])
@login_required
def alternar_ativo_usuario(id):
    if not current_user.is_admin:
        flash("Apenas administradores podem alterar status.", "danger")
        return redirect(url_for("usuarios.usuarios"))
    db   = get_db()
    item = db.execute("SELECT id, nome, ativo FROM access_users WHERE id = ?", (id,)).fetchone()
    if not item:
        flash("Usuario nao encontrado.")
        return redirect(url_for("usuarios.usuarios"))
    novo = 0 if item["ativo"] else 1
    db.execute("UPDATE access_users SET ativo = ? WHERE id = ?", (novo, id))
    db.commit()
    exportar_json()
    flash(f"{item['nome']} {'ativado' if novo else 'desativado'} com sucesso.")
    return redirect(url_for("usuarios.usuarios"))


@bp.route("/solicitacoes-acesso")
@login_required
def solicitacoes_acesso():
    db   = get_db()
    rows = db.execute(
        "SELECT * FROM access_requests"
        " ORDER BY CASE status WHEN 'pendente' THEN 0 WHEN 'aprovado' THEN 1 ELSE 2 END, id DESC"
    ).fetchall()
    return render_template("access_requests.html", solicitacoes=rows)


@bp.route("/solicitacoes-acesso/aprovar/<int:id>", methods=["POST"])
@login_required
def aprovar_solicitacao(id):
    tipo = texto_limpo(request.form.get("tipo"), "comum").lower()
    # Operador aprovava com tipo "admin"/"operador" e promovia qualquer usuario do
    # Telegram a admin do bot (novo/editar usuario ja exigem admin). Agora: nao-admin
    # so aprova como "comum".
    if tipo in ("admin", "operador") and not current_user.is_admin:
        from ..utils import _audit
        _audit("aprovar_acesso_bot_NEGADO", f"solicitacao={id} tipo={tipo}")
        flash("Somente administradores podem aprovar acesso como admin ou operador do bot.", "danger")
        return redirect(url_for("usuarios.solicitacoes_acesso"))
    db   = get_db()
    try:
        executar_aprovacao_solicitacao(db, id, tipo, "painel_web")
        from ..utils import _audit
        _audit("aprovar_acesso_bot", f"solicitacao={id} tipo={tipo}")
        flash("Solicitacao aprovada com sucesso.")
    except Exception as e:
        logger.exception("Erro ao aprovar solicitacao")
        flash(str(e))
    return redirect(url_for("usuarios.solicitacoes_acesso"))


@bp.route("/solicitacoes-acesso/rejeitar/<int:id>", methods=["POST"])
@login_required
def rejeitar_solicitacao(id):
    db = get_db()
    try:
        executar_rejeicao_solicitacao(db, id, "painel_web")
        from ..utils import _audit
        _audit("rejeitar_acesso_bot", f"solicitacao={id}")
        flash("Solicitacao rejeitada com sucesso.")
    except Exception as e:
        logger.exception("Erro ao rejeitar solicitacao")
        flash(str(e))
    return redirect(url_for("usuarios.solicitacoes_acesso"))
