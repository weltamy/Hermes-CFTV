# -*- coding: utf-8 -*-
"""bot_core/consulta.py -- HANDLERS DE CONSULTA DE IMAGENS
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (BytesIO, InlineKeyboardButton, InlineKeyboardMarkup, MODO_CONSULTA_HISTORY,
    MODO_CONSULTA_NIGHT, asyncio)  # noqa: F401
from .busca import (buscar_registros_por_codigo)  # noqa: F401
from .painel import (baixar_imagem_do_painel, consultar_imagens_no_painel)  # noqa: F401

# =============================================================================
# HANDLERS DE CONSULTA DE IMAGENS
# =============================================================================

async def enviar_historico_ou_noturna(msg, codigo_exibir: str, categoria: str):
    label = "Histórico de imagens" if categoria == "print_antigo" else "Imagens noturnas"
    sem_imagem_txt = (
        "⚠️ Não há histórico de imagens para este código."
        if categoria == "print_antigo"
        else "⚠️ Não há imagens noturnas cadastradas para este código."
    )

    imagens = await asyncio.to_thread(consultar_imagens_no_painel, codigo_exibir, categoria)

    if not imagens:
        await msg.reply_text(sem_imagem_txt)
        return

    await msg.reply_text(f"📁 {codigo_exibir} — {label} ({len(imagens)} imagem(ns))")

    for imagem in imagens[:5]:
        conteudo = await asyncio.to_thread(baixar_imagem_do_painel, imagem["id"])
        if conteudo:
            await msg.reply_photo(photo=BytesIO(conteudo))
        else:
            await msg.reply_text(f"⚠️ Não foi possível carregar imagem id={imagem['id']}.")


# =============================================================================
# DVR DESATIVADO NO PAINEL (02/12/2026)
# =============================================================================

def buscar_inativo_por_id(context, dvr_id: str):
    for chave, d in (context.bot_data.get("dvrs_inativos") or {}).items():
        if str(d.get("id")) == str(dvr_id):
            return chave, d
    return None


async def tratar_dvr_desativado(msg, context, codigo_digitado: str, modo: str) -> bool:
    """Codigo nao achado entre os ativos: se for de um DVR desativado no painel, avisa e
    oferece o historico de imagens (que continua no banco). Devolve True se tratou."""
    achados = buscar_registros_por_codigo(context.bot_data.get("dvrs_inativos") or {}, codigo_digitado)
    if not achados:
        return False

    if modo in (MODO_CONSULTA_HISTORY, MODO_CONSULTA_NIGHT):
        categoria = "print_antigo" if modo == MODO_CONSULTA_HISTORY else "imagem_noturna"
        for chave, d in achados[:3]:
            codigo = d.get("codigo_original") or chave
            await msg.reply_text(f"ℹ️ {codigo} está desativado no Hermes. Mostrando as imagens salvas.")
            await enviar_historico_ou_noturna(msg, codigo, categoria)
        return True

    linhas, botoes = [], []
    for chave, d in achados[:8]:
        codigo = d.get("codigo_original") or chave
        local = d.get("nome_local") or ""
        linhas.append(f"• {codigo}" + (f" — {local}" if local and local not in codigo.upper() else ""))
        rotulo = "📁 Histórico de imagens" if len(achados) == 1 else f"📁 {codigo[:40]}"
        botoes.append([InlineKeyboardButton(rotulo, callback_data=f"inat:{d.get('id')}")])
    titulo = ("⚠️ Este DVR está DESATIVADO no Hermes:" if len(achados) == 1
              else "⚠️ Estes DVRs estão DESATIVADOS no Hermes:")
    await msg.reply_text(
        titulo + "\n" + "\n".join(linhas) +
        "\n\nNão é possível ver ao vivo nem capturar imagem. Quer ver o histórico de imagens salvas?",
        reply_markup=InlineKeyboardMarkup(botoes),
    )
    return True
