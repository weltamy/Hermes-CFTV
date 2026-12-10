# -*- coding: utf-8 -*-
"""bot_core/contexto.py -- CONTEXTO / CONFIG RELOAD
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (ContextTypes, PANEL_API_TOKEN, PANEL_REGISTRO_ACESSO_URL, asyncio, requests)  # noqa: F401
from .config import (carregar_access_control, carregar_config, parse_hora_hhmm)  # noqa: F401
from .acesso import (montar_teclado_solicitar_acesso, montar_texto_acesso_negado, 
    validar_acesso_usuario)  # noqa: F401
from .menus import (obter_message_obj)  # noqa: F401

# =============================================================================
# CONTEXTO / CONFIG RELOAD
# =============================================================================

async def recarregar_config(context: ContextTypes.DEFAULT_TYPE):
    # HTTP ao painel: fora do loop de eventos (nao trava os outros usuarios)
    config = await asyncio.to_thread(carregar_config)
    context.bot_data["dvrs"] = config["dvrs"]
    context.bot_data["dvrs_inativos"] = config.get("dvrs_inativos") or {}
    context.bot_data["global_user"] = config["global_user"]

    senhas = config["global_passwords"]
    if not isinstance(senhas, list):
        senhas = [str(senhas)]
    context.bot_data["global_passwords"] = [str(s).strip() for s in senhas if str(s).strip()]
    context.bot_data["access_control"] = carregar_access_control(config)



def _registrar_acesso_painel(telegram_user_id: int):
    """Notifica o painel que o usuario acessou o bot (atualiza ultimo_acesso)."""
    try:
        requests.post(
            PANEL_REGISTRO_ACESSO_URL,
            json={"telegram_user_id": telegram_user_id},
            headers={"X-Panel-Token": PANEL_API_TOKEN},
            timeout=3,
        )
    except Exception:
        pass  # nao critico — falha silenciosa

async def checar_acesso(update_or_query, context: ContextTypes.DEFAULT_TYPE):
    user = update_or_query.effective_user if hasattr(update_or_query, "effective_user") else None
    if not user:
        return False, "unknown"

    access_control = context.bot_data.get("access_control")
    if not access_control:
        return True, "allowed"

    permitido, motivo = validar_acesso_usuario(user.id, access_control)
    if permitido:
        context.user_data["access_flow"] = None
        context.user_data.pop("solicitacao_nome", None)

    return permitido, motivo


async def enviar_mensagem_acesso_negado(update_or_query, context: ContextTypes.DEFAULT_TYPE, motivo: str):
    msg = obter_message_obj(update_or_query)
    if not msg:
        return

    access_control = context.bot_data.get("access_control")
    if not access_control:
        import hermes_config as _hc
        _ac = _hc.acesso_bot_padrao()
        access_control = {
            "start_time": parse_hora_hhmm(_ac["access_start_time"], "00:00"),
            "end_time": parse_hora_hhmm(_ac["access_end_time"], "23:59"),
            "timezone": _ac["access_timezone"],
        }

    reply_markup = montar_teclado_solicitar_acesso() if motivo == "not_allowed" else None

    await msg.reply_text(
        montar_texto_acesso_negado(motivo, access_control),
        parse_mode="Markdown",
        reply_markup=reply_markup
    )
