# -*- coding: utf-8 -*-
"""bot_core/menus.py -- MENUS E TECLADOS
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (InlineKeyboardButton, InlineKeyboardMarkup)  # noqa: F401
from .busca import (abreviar_codigo)  # noqa: F401

# =============================================================================
# MENUS E TECLADOS
# =============================================================================

TEXTO_PEDIR_VERIFICAR_NOTURNA = "🌙 Digite o código do DVR para ver a imagem noturna da última madrugada (23h às 5h):"


def montar_botoes_opcoes(encontrados):
    teclado = []
    for chave_json, dvr in encontrados:
        codigo_exibir = dvr.get("codigo_original") or chave_json
        callback = f"sel:{chave_json}"
        if len(callback.encode("utf-8")) <= 64:
            teclado.append([InlineKeyboardButton(abreviar_codigo(codigo_exibir, 20), callback_data=callback)])
    return InlineKeyboardMarkup(teclado)


def montar_texto_opcoes(codigo_base: str, encontrados):
    return f"Mais de um DVR foi encontrado no codigo: {codigo_base}\n\nSelecione uma opção:"


def obter_message_obj(update_or_query):
    if hasattr(update_or_query, "message") and update_or_query.message is not None:
        return update_or_query.message
    if hasattr(update_or_query, "callback_query") and update_or_query.callback_query:
        return update_or_query.callback_query.message
    return None


def montar_menu_principal(eh_admin: bool = False, eh_operador: bool = False, topologia: bool = False):
    linhas = [
        [InlineKeyboardButton("Print ao vivo", callback_data="menu:live")],
        [InlineKeyboardButton("Verificar imagem noturna", callback_data="menu:check_night")],
        [InlineKeyboardButton("Histórico de imagens", callback_data="menu:history")],
    ]
    if topologia:
        linhas.append([InlineKeyboardButton("🗺 Topologia", callback_data="menu:topologia")])
    if eh_admin or eh_operador:
        linhas.append([InlineKeyboardButton("Adicionar histórico", callback_data="menu:add_history")])
    return InlineKeyboardMarkup(linhas)


def montar_botoes_pos_consulta(chave_json: str, noturna: bool = True):
    """Botoes do print ao vivo. noturna=False com o DVR offline (sem acesso a gravacao).
    `night:` ja existia nos prints antigos (era o historico noturno, retirado em 23/12/2026)."""
    linhas = [[InlineKeyboardButton("Histórico de imagens", callback_data=f"hist:{chave_json}")]]
    if noturna:
        linhas.append([InlineKeyboardButton("Verificar imagem noturna", callback_data=f"night:{chave_json}")])
    return InlineKeyboardMarkup(linhas)
