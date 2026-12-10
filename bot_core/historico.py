# -*- coding: utf-8 -*-
"""bot_core/historico.py -- PROCESSAR DVR -- ADICIONAR HISTORICO (admin)
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (BytesIO, ContextTypes, GLOBAL_TO_PER_CH, Image, InlineKeyboardButton, 
    InlineKeyboardMarkup, PREVIEW_KEY_HISTORY, asyncio, combinar_mosaico, logging)  # noqa: F401
from .imagem import (animacao_processando, dvr_online, enviar_foto_com_retry, 
    montar_fila_senhas, montar_texto_offline, obter_tipos_teste)  # noqa: F401
from .menus import (obter_message_obj)  # noqa: F401
from .painel import (enviar_aprendizado_para_painel)  # noqa: F401
from .print_vivo import (capturar_canais)  # noqa: F401

# =============================================================================
# PROCESSAR DVR — ADICIONAR HISTÓRICO (admin)
# =============================================================================

async def processar_adicionar_historico(update_or_query, context: ContextTypes.DEFAULT_TYPE, chave_json: str, dvr: dict):
    """
    Captura mosaico ao vivo, exibe prévia e aguarda confirmação do admin
    antes de salvar. Botões: ✅ Salvar / ❌ Cancelar.

    Fluxo:
      1. Captura canais (igual ao processar_dvr)
      2. Envia aprendizado
      3. Envia foto como prévia com botões inline confirm_hist:<chave> / cancel_hist:<chave>
      4. Salva em context.user_data[PREVIEW_KEY_HISTORY] o objeto PIL já montado
      5. O callback handler finaliza (salva ou descarta)
    """
    msg = obter_message_obj(update_or_query)
    if not msg:
        return

    codigo = dvr.get("codigo_original") or chave_json
    usuario = dvr.get("usuario_login") or context.bot_data.get("global_user", "admin")
    senhas = montar_fila_senhas(dvr, context.bot_data.get("global_passwords", []))
    tipos_teste = obter_tipos_teste(dvr)

    if not dvr_online(dvr["ip"], int(dvr.get("rtsp_port", 554))):
        await msg.reply_text(montar_texto_offline(codigo, dvr))
        return

    status_msg = await msg.reply_text("🔄 Processando...")
    anim_task = asyncio.create_task(animacao_processando(status_msg))

    imagens = []
    senha_usada = None
    tipo_usado = None

    _n_canais_est = max(1, int(dvr.get("canais", 1)))
    _timeout_global = max(60, min(120, _n_canais_est * GLOBAL_TO_PER_CH))

    try:
        async with asyncio.timeout(_timeout_global):
            canais = max(1, int(dvr.get("canais", 1)))

            senha_usada, tipo_usado = await capturar_canais(
                dvr, codigo, usuario, senhas, tipos_teste, canais, imagens
            )

            # Envia aprendizado antes da confirmação — não depende de salvar a imagem
            await asyncio.to_thread(
                enviar_aprendizado_para_painel,
                codigo, dvr["ip"], None, None, "", canais
            )

            mosaico_bytes = combinar_mosaico(imagens)
            mosaico_pil = Image.open(BytesIO(mosaico_bytes.getvalue())).convert("RGB")

        # Guarda PIL no estado do usuário para o callback finalizar
        context.user_data[PREVIEW_KEY_HISTORY] = {
            "codigo":     codigo,
            "chave_json": chave_json,
            "imagem":     mosaico_pil,
        }

        teclado = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Salvar no histórico", callback_data=f"confirm_hist:{chave_json}"),
                InlineKeyboardButton("❌ Cancelar",            callback_data=f"cancel_hist:{chave_json}"),
            ]
        ])

        await enviar_foto_com_retry(
            msg, mosaico_bytes,
            caption=(
                f"📸 Prévia — {codigo}\n"
                f"Canais: {len(imagens)} | Deseja salvar no histórico?"
            ),
            reply_markup=teclado,
        )

    except asyncio.TimeoutError:
        logging.warning("processar_adicionar_historico: timeout (%ds) para %s", _timeout_global, codigo)
        await msg.reply_text(
            f"⏱ {codigo} — Tempo esgotado ({_timeout_global}s) ao gerar prévia.\n"
            "Tente novamente ou reduza o número de canais."
        )
    except Exception as e:
        logging.exception("Erro ao gerar prévia de histórico para %s: %s", codigo, e)
        await msg.reply_text(f"❌ Falha ao capturar imagem de {codigo}.")
    finally:
        anim_task.cancel()
        try:
            await status_msg.delete()
        except Exception:
            pass
