# -*- coding: utf-8 -*-
"""
telegram.py

Funcoes de notificacao via Telegram Bot API.
BOT_TOKEN lido do ambiente em tempo de execucao (nao no import).
"""
import os
import logging
import requests as _req

logger = logging.getLogger("hermes")


def _bot_token() -> str:
    return os.getenv("BOT_TOKEN", "")


def telegram_habilitado() -> bool:
    token = _bot_token()
    return bool(token and ":" in token)


def telegram_post(method: str, payload: dict):
    if not telegram_habilitado():
        logger.warning("BOT_TOKEN nao configurado. Notificacao Telegram ignorada.")
        return {"ok": False, "error": "bot_token_missing"}
    token = _bot_token()
    url   = f"https://api.telegram.org/bot{token}/{method}"
    try:
        resp = _req.post(url, json=payload, timeout=15)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logger.exception("Falha ao chamar Telegram API (%s): %s", method, e)
        return {"ok": False, "error": str(e)}


def enviar_mensagem_telegram(chat_id: int, texto: str, reply_markup=None):
    payload = {"chat_id": chat_id, "text": texto}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return telegram_post("sendMessage", payload)


def notificar_usuario_aprovado(telegram_user_id: int, tipo: str):
    labels = {
        "admin":    "administrador",
        "operador": "operador",
        "comum":    "usuario comum",
    }
    label = labels.get(tipo, tipo)
    texto = (
        f"\u2705 Seu acesso ao Suporte_CFTV Bot foi aprovado como {label}.\n\n"
        "Envie /start para iniciar."
    )
    return enviar_mensagem_telegram(telegram_user_id, texto)


def notificar_usuario_rejeitado(telegram_user_id: int):
    texto = "\u274c Sua solicitacao de acesso ao Suporte_CFTV Bot foi rejeitada."
    return enviar_mensagem_telegram(telegram_user_id, texto)


def notificar_admins_nova_solicitacao(request_id, telegram_user_id, username, nome, setor):
    """Notifica todos os admins ativos sobre nova solicitação de acesso.

    Usa SQLite direto (sem flask.g) para ser seguro tanto dentro quanto
    fora de um request context Flask.
    """
    import sqlite3 as _sqlite3
    from .database import DB_PATH, conectar
    try:
        _db   = conectar(timeout=10)
        _db.row_factory = _sqlite3.Row
        admins = _db.execute(
            "SELECT telegram_user_id FROM access_users WHERE tipo = 'admin' AND ativo = 1"
        ).fetchall()
        _db.close()
    except Exception as exc:
        logger.error("Erro ao buscar admins para notificacao: %s", exc)
        return

    if not admins:
        logger.info("Nenhum admin ativo para notificacao de solicitacao.")
        return

    username_txt = f"@{username}" if username else "N/D"
    texto = (
        "\U0001f4e8 Nova solicitacao de acesso\n\n"
        f"Nome: {nome}\nSetor: {setor}\n"
        f"Username: {username_txt}\nUser ID: {telegram_user_id}\n\n"
        "Escolha uma acao:"
    )
    reply_markup = {
        "inline_keyboard": [
            [{"text": "✅ Aprovar — Comum",    "callback_data": f"approve_comum:{request_id}"}],
            [{"text": "🔧 Aprovar — Operador", "callback_data": f"approve_operador:{request_id}"}],
            [{"text": "⭐ Aprovar — Admin",    "callback_data": f"approve_admin:{request_id}"}],
            [{"text": "❌ Rejeitar",           "callback_data": f"reject_request:{request_id}"}],
        ]
    }
    # Envia para cada admin e persiste o message_id para que o bot possa
    # editar as mensagens dos demais quando um deles concluir a solicitação.
    try:
        _db_w = conectar(timeout=10)
    except Exception as exc:
        logger.error("Erro ao abrir DB para salvar notif_msg_ids: %s", exc)
        _db_w = None

    for admin in admins:
        result = enviar_mensagem_telegram(int(admin["telegram_user_id"]), texto, reply_markup)
        if _db_w and result.get("ok") and isinstance(result.get("result"), dict):
            msg_id = result["result"].get("message_id")
            if msg_id:
                try:
                    _db_w.execute(
                        "INSERT OR REPLACE INTO access_request_notif"
                        " (request_id, admin_telegram_id, message_id)"
                        " VALUES (?, ?, ?)",
                        (request_id, int(admin["telegram_user_id"]), int(msg_id)),
                    )
                    _db_w.commit()
                except Exception as exc:
                    logger.warning("Falha ao salvar notif_msg_id: %s", exc)

    if _db_w:
        _db_w.close()
