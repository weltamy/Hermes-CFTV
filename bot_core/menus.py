# -*- coding: utf-8 -*-
"""bot_core/menus.py -- MENUS E TECLADOS
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (InlineKeyboardButton, InlineKeyboardMarkup)  # noqa: F401
from .busca import (abreviar_codigo)  # noqa: F401

# =============================================================================
# MENUS E TECLADOS
# =============================================================================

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


def montar_menu_principal(eh_admin: bool = False, eh_operador: bool = False):
    linhas = [
        [InlineKeyboardButton("Print ao vivo", callback_data="menu:live")],
        [InlineKeyboardButton("Histórico de imagens", callback_data="menu:history")],
        [InlineKeyboardButton("Imagens noturnas", callback_data="menu:night")],
    ]
    if eh_admin or eh_operador:
        linhas.append([InlineKeyboardButton("Adicionar histórico", callback_data="menu:add_history")])
        linhas.append([InlineKeyboardButton("Adicionar imagem noturna", callback_data="menu:add_night")])
    return InlineKeyboardMarkup(linhas)


def montar_botoes_pos_consulta(chave_json: str):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Histórico de imagens", callback_data=f"hist:{chave_json}")],
        [InlineKeyboardButton("Imagens noturnas", callback_data=f"night:{chave_json}")],
    ])
