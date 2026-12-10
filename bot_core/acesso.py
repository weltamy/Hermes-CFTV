# -*- coding: utf-8 -*-
"""bot_core/acesso.py -- CONTROLE DE ACESSO
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (InlineKeyboardButton, InlineKeyboardMarkup, _get_tz, datetime, logging)  # noqa: F401

# =============================================================================
# CONTROLE DE ACESSO
# =============================================================================

def validar_acesso_usuario(user_id: int, access_control: dict):
    if user_id in access_control["admin_user_ids"]:
        return True, "admin"

    if user_id not in access_control["allowed_user_ids"]:
        return False, "not_allowed"

    try:
        tz = _get_tz(access_control["timezone"])
        if tz is None:
            raise ValueError(f"Timezone não encontrado: {access_control['timezone']}")
        agora = datetime.now(tz)
    except Exception:
        logging.exception("Falha ao carregar timezone '%s'", access_control.get("timezone"))
        agora = datetime.now()

    if access_control["weekdays_only"] and agora.weekday() > 4:
        return False, "out_of_schedule"

    if not (access_control["start_time"] <= agora.time() <= access_control["end_time"]):
        return False, "out_of_schedule"

    return True, "allowed"


def montar_teclado_solicitar_acesso():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Solicitar acesso", callback_data="req_access")]
    ])


def montar_texto_acesso_negado(motivo: str, access_control: dict):
    inicio = access_control["start_time"].strftime("%H:%M")
    fim = access_control["end_time"].strftime("%H:%M")
    tz = access_control["timezone"]

    if motivo == "not_allowed":
        return (
            "⛔ Você não está autorizado a usar este bot.\n\n"
            "Toque em *Solicitar acesso* para enviar seu cadastro ao administrador."
        )

    if motivo == "out_of_schedule":
        return (
            "⏰ Seu acesso está fora do horário permitido.\n\n"
            f"Horário liberado: segunda a sexta, de {inicio} às {fim}\n"
            f"Fuso: {tz}\n\n"
            "Usuários admin têm acesso total."
        )

    return "⛔ Acesso negado."
