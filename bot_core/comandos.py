# -*- coding: utf-8 -*-
"""bot_core/comandos.py -- COMANDOS
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (BotCommand, ContextTypes, MODO_CONSULTA_ADD_HISTORY, 
    MODO_CONSULTA_CHECK_NIGHT, MODO_CONSULTA_LIVE, MenuButtonCommands, Update, logging, threading)  # noqa: F401
from .busca import (buscar_registros_por_codigo)  # noqa: F401
from .menus import (TEXTO_PEDIR_VERIFICAR_NOTURNA, montar_botoes_opcoes, montar_menu_principal, montar_texto_opcoes)  # noqa: F401
from .contexto import (_registrar_acesso_painel, checar_acesso, enviar_mensagem_acesso_negado, 
    recarregar_config)  # noqa: F401
from .consulta import (tratar_dvr_desativado)  # noqa: F401
from .historico import (processar_adicionar_historico)  # noqa: F401
from .noturna import (processar_verificar_noturna)  # noqa: F401
from .topologia import (pode_ver_topologia)

# =============================================================================
# COMANDOS
# =============================================================================

async def comando_verificar_noturna(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Comando /verificar_imagens_noturnas — so consulta, liberado a todos com acesso ao bot."""
    await recarregar_config(context)

    permitido, motivo = await checar_acesso(update, context)
    if not permitido:
        await enviar_mensagem_acesso_negado(update, context, motivo)
        return

    args = context.args
    if len(args) < 1:
        context.user_data["modo_consulta"] = MODO_CONSULTA_CHECK_NIGHT
        await update.message.reply_text(TEXTO_PEDIR_VERIFICAR_NOTURNA)
        return

    codigo = " ".join(args).strip().upper()
    encontrados = buscar_registros_por_codigo(context.bot_data["dvrs"], codigo)

    if not encontrados:
        if not await tratar_dvr_desativado(update.message, context, codigo, MODO_CONSULTA_CHECK_NIGHT):
            await update.message.reply_text("❌ Código inválido.")
        return

    if len(encontrados) > 1:
        context.user_data["modo_consulta"] = MODO_CONSULTA_CHECK_NIGHT
        await update.message.reply_text(
            montar_texto_opcoes(codigo, encontrados),
            reply_markup=montar_botoes_opcoes(encontrados),
        )
        return

    chave, dvr = encontrados[0]
    await processar_verificar_noturna(update, context, chave, dvr)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await recarregar_config(context)
    threading.Thread(target=_registrar_acesso_painel, args=(update.effective_user.id,), daemon=True).start()

    context.user_data["modo_consulta"] = MODO_CONSULTA_LIVE
    context.user_data["access_flow"] = None
    context.user_data.pop("solicitacao_nome", None)

    permitido, motivo = await checar_acesso(update, context)
    if not permitido:
        await enviar_mensagem_acesso_negado(update, context, motivo)
        return

    user = update.effective_user
    admins    = context.bot_data.get("access_control", {}).get("admin_user_ids", set())
    operadores = context.bot_data.get("access_control", {}).get("operador_user_ids", set())
    eh_admin    = bool(user and user.id in admins)
    eh_operador = bool(user and user.id in operadores)

    if eh_admin:
        texto_autorizacao = "✅ Acesso autorizado como admin."
    elif eh_operador:
        texto_autorizacao = "✅ Acesso autorizado como operador."
    else:
        texto_autorizacao = "✅ Acesso autorizado."
    texto = texto_autorizacao + "\n\nSuporte_CFTV Bot ativo\nEscolha uma opção no menu ou digite o código do DVR."
    await update.message.reply_text(texto, reply_markup=montar_menu_principal(
        eh_admin, eh_operador, pode_ver_topologia(context, user)))


async def comando_adicionar_historico(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await recarregar_config(context)

    permitido, motivo = await checar_acesso(update, context)
    if not permitido:
        await enviar_mensagem_acesso_negado(update, context, motivo)
        return

    user_id = update.effective_user.id
    admins = context.bot_data.get("access_control", {}).get("admin_user_ids", set())
    if user_id not in admins:
        await update.message.reply_text("⛔ Apenas admins podem usar este comando.")
        return

    args = context.args
    if len(args) < 1:
        context.user_data["modo_consulta"] = MODO_CONSULTA_ADD_HISTORY
        await update.message.reply_text("Digite o código para adicionar o mosaico ao histórico:")
        return

    codigo = " ".join(args).strip().upper()
    encontrados = buscar_registros_por_codigo(context.bot_data["dvrs"], codigo)

    if not encontrados:
        if not await tratar_dvr_desativado(update.message, context, codigo, MODO_CONSULTA_ADD_HISTORY):
            await update.message.reply_text("❌ Código inválido")
        return

    if len(encontrados) > 1:
        context.user_data["modo_consulta"] = MODO_CONSULTA_ADD_HISTORY
        await update.message.reply_text(
            montar_texto_opcoes(codigo, encontrados),
            reply_markup=montar_botoes_opcoes(encontrados)
        )
        return

    chave, dvr = encontrados[0]
    await processar_adicionar_historico(update, context, chave, dvr)


async def set_commands(app) -> None:
    """Lista de comandos do Telegram. Falha de rede aqui nao pode impedir o bot de subir."""
    try:
        await app.bot.set_my_commands([
            BotCommand("start", "Abrir menu principal"),
            BotCommand("verificar_imagens_noturnas", "Ver imagem noturna da última madrugada"),
            BotCommand("adicionar_historico", "Adicionar histórico manual (admin)"),
        ])
        await app.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except Exception as e:
        logging.warning("Lista de comandos nao enviada ao Telegram (fica a anterior): %s", e)
