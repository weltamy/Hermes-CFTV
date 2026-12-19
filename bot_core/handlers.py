# -*- coding: utf-8 -*-
"""bot_core/handlers.py -- HANDLERS DE TEXTO E CALLBACKS
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (ContextTypes, ESTADO_PEDIR_NOME, ESTADO_PEDIR_SETOR, 
    MODO_CONSULTA_ADD_HISTORY, MODO_CONSULTA_ADD_NIGHT, MODO_CONSULTA_HISTORY, 
    MODO_CONSULTA_LIVE, MODO_CONSULTA_NIGHT, PREVIEW_KEY_HISTORY, PREVIEW_KEY_NOTURNA, Update, 
    asyncio, logging)  # noqa: F401
from .busca import (buscar_registros_por_codigo, normalizar_codigo)  # noqa: F401
from .menus import (montar_botoes_opcoes, montar_texto_opcoes)  # noqa: F401
from .contexto import (checar_acesso, enviar_mensagem_acesso_negado, recarregar_config)  # noqa: F401
from .painel import (aprovar_solicitacao_via_painel, obter_notifs_solicitacao, 
    registrar_solicitacao_no_painel, rejeitar_solicitacao_via_painel, salvar_imagem_no_painel)  # noqa: F401
from .consulta import (buscar_inativo_por_id, enviar_historico_ou_noturna, tratar_dvr_desativado)  # noqa: F401
from .print_vivo import (processar_dvr)  # noqa: F401
from .historico import (processar_adicionar_historico)  # noqa: F401
from .noturna import (processar_adicionar_noturna)  # noqa: F401

# =============================================================================
# HANDLERS DE TEXTO E CALLBACKS
# =============================================================================

async def receber_texto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    await recarregar_config(context)

    user = update.effective_user
    texto = update.message.text.strip()
    fluxo = context.user_data.get("access_flow")

    permitido, motivo = await checar_acesso(update, context)
    if permitido:
        fluxo = None
        context.user_data["access_flow"] = None
        context.user_data.pop("solicitacao_nome", None)

    if fluxo == ESTADO_PEDIR_NOME:
        context.user_data["solicitacao_nome"] = texto
        context.user_data["access_flow"] = ESTADO_PEDIR_SETOR
        await update.message.reply_text("Informe seu setor:")
        return

    if fluxo == ESTADO_PEDIR_SETOR:
        nome = context.user_data.get("solicitacao_nome", "").strip()
        setor = texto
        if not nome:
            context.user_data["access_flow"] = ESTADO_PEDIR_NOME
            await update.message.reply_text("Nome não encontrado. Informe seu nome completo:")
            return
        try:
            resultado = await asyncio.to_thread(
                registrar_solicitacao_no_painel,
                user.id, user.username or "", nome, setor
            )
            context.user_data["access_flow"] = None
            context.user_data.pop("solicitacao_nome", None)
            status = resultado.get("status")

            if status == "already_authorized":
                await update.message.reply_text("✅ Seu acesso já está cadastrado. Envie /start novamente.")
            elif status == "updated_pending":
                await update.message.reply_text("📨 Sua solicitação pendente foi atualizada e enviada ao administrador.")
            elif status == "erro_timeout":
                await update.message.reply_text("⏱️ O painel demorou para responder. Tente novamente.")
            elif status == "erro_conexao":
                await update.message.reply_text("❌ Não foi possível conectar ao painel.")
            elif status == "erro":
                await update.message.reply_text("❌ Erro interno ao enviar solicitação.")
            else:
                await update.message.reply_text("📨 Solicitação enviada com sucesso. Aguarde aprovação do administrador.")
        except Exception:
            await update.message.reply_text("❌ Não foi possível enviar sua solicitação agora. Tente novamente mais tarde.")
        return

    permitido, motivo = await checar_acesso(update, context)
    if not permitido:
        await enviar_mensagem_acesso_negado(update, context, motivo)
        return

    codigo = texto.upper()
    encontrados = buscar_registros_por_codigo(context.bot_data["dvrs"], codigo)

    modo = context.user_data.get("modo_consulta", MODO_CONSULTA_LIVE)

    if not encontrados:
        if not await tratar_dvr_desativado(update.message, context, codigo, modo):
            await update.message.reply_text("❌ Código inválido")
        return

    if len(encontrados) > 1:
        await update.message.reply_text(
            montar_texto_opcoes(codigo, encontrados),
            reply_markup=montar_botoes_opcoes(encontrados)
        )
        return

    chave, dvr = encontrados[0]
    codigo_exibir = dvr.get("codigo_original") or chave

    if modo == MODO_CONSULTA_HISTORY:
        await enviar_historico_ou_noturna(update.message, codigo_exibir, "print_antigo")
        return

    if modo == MODO_CONSULTA_NIGHT:
        await enviar_historico_ou_noturna(update.message, codigo_exibir, "imagem_noturna")
        return

    if modo == MODO_CONSULTA_ADD_HISTORY:
        admins = context.bot_data.get("access_control", {}).get("admin_user_ids", set())
        if not user or user.id not in admins:
            await update.message.reply_text("⛔ Apenas admins podem usar esta opção.")
            return
        await processar_adicionar_historico(update, context, chave, dvr)
        return

    if modo == MODO_CONSULTA_ADD_NIGHT:
        admins = context.bot_data.get("access_control", {}).get("admin_user_ids", set())
        if not user or user.id not in admins:
            await update.message.reply_text("⛔ Apenas admins podem usar esta opção.")
            return
        await processar_adicionar_noturna(update, context, chave, dvr)
        return

    await processar_dvr(update, context, chave, dvr)


async def _atualizar_outros_admins(
    context, request_id: int, texto_final: str, admin_que_agiu_id: int
):
    """Edita a mensagem de notificação de cada admin que NÃO foi o que agiu,
    substituindo os botões inline pelo resultado da aprovação/rejeição."""
    notifs = await asyncio.to_thread(obter_notifs_solicitacao, request_id)
    for n in notifs:
        admin_id = n.get("admin_id")
        msg_id   = n.get("message_id")
        if not admin_id or not msg_id or admin_id == admin_que_agiu_id:
            continue  # quem agiu já foi editado via query.edit_message_text
        try:
            await context.bot.edit_message_text(
                chat_id=admin_id,
                message_id=msg_id,
                text=texto_final,
            )
        except Exception as e:
            logging.warning(
                "Falha ao atualizar msg do admin %s (msg_id=%s): %s", admin_id, msg_id, e
            )


async def escolher_opcao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await recarregar_config(context)
    query = update.callback_query
    await query.answer()

    if query.data == "req_access":
        permitido, _ = await checar_acesso(update, context)
        if permitido:
            await query.message.reply_text("✅ Seu acesso já foi aprovado. Envie /start e depois digite o código do DVR.")
            return
        context.user_data["access_flow"] = ESTADO_PEDIR_NOME
        context.user_data.pop("solicitacao_nome", None)
        await query.message.reply_text("Informe seu nome completo:")
        return

    permitido, motivo = await checar_acesso(update, context)
    if not permitido:
        await enviar_mensagem_acesso_negado(update, context, motivo)
        return

    user = update.effective_user
    admins = context.bot_data.get("access_control", {}).get("admin_user_ids", set())

    if (
        query.data.startswith("approve_comum:")
        or query.data.startswith("approve_operador:")
        or query.data.startswith("approve_admin:")
        or query.data.startswith("approve_common:")   # legado
        or query.data.startswith("reject_request:")
    ):
        if not user or user.id not in admins:
            await query.message.reply_text("⛔ Apenas admins podem aprovar ou rejeitar solicitações.")
            return

        try:
            data = query.data
            admin_nome = (user.username and f"@{user.username}") or user.first_name or str(user.id)

            if data.startswith("approve_comum:") or data.startswith("approve_common:"):
                request_id = int(data.split(":", 1)[1])
                await asyncio.to_thread(aprovar_solicitacao_via_painel, request_id, "comum")
                texto_final = f"✅ Solicitação #{request_id} aprovada como comum por {admin_nome}."
                await query.edit_message_text(texto_final)
                await _atualizar_outros_admins(context, request_id, texto_final, user.id)
                return

            if data.startswith("approve_operador:"):
                request_id = int(data.split(":", 1)[1])
                await asyncio.to_thread(aprovar_solicitacao_via_painel, request_id, "operador")
                texto_final = f"🔧 Solicitação #{request_id} aprovada como operador por {admin_nome}."
                await query.edit_message_text(texto_final)
                await _atualizar_outros_admins(context, request_id, texto_final, user.id)
                return

            if data.startswith("approve_admin:"):
                request_id = int(data.split(":", 1)[1])
                await asyncio.to_thread(aprovar_solicitacao_via_painel, request_id, "admin")
                texto_final = f"⭐ Solicitação #{request_id} aprovada como admin por {admin_nome}."
                await query.edit_message_text(texto_final)
                await _atualizar_outros_admins(context, request_id, texto_final, user.id)
                return

            if data.startswith("reject_request:"):
                request_id = int(data.split(":", 1)[1])
                await asyncio.to_thread(rejeitar_solicitacao_via_painel, request_id)
                texto_final = f"❌ Solicitação #{request_id} rejeitada por {admin_nome}."
                await query.edit_message_text(texto_final)
                await _atualizar_outros_admins(context, request_id, texto_final, user.id)
                return
        except Exception as e:
            logging.exception("Erro ao tratar aprovação/rejeição via bot: %s", e)
            await query.message.reply_text("❌ Não foi possível concluir esta ação agora.")
            return

    dados = context.bot_data["dvrs"]
    callback = query.data or ""

    # ── Confirmação de prévia: Histórico ─────────────────────────────────────
    if callback.startswith("confirm_hist:") or callback.startswith("cancel_hist:"):
        admins = context.bot_data.get("access_control", {}).get("admin_user_ids", set())
        if not user or user.id not in admins:
            await query.answer("⛔ Apenas admins.", show_alert=True)
            return

        pendente = context.user_data.get(PREVIEW_KEY_HISTORY)
        chave_cb = callback.split(":", 1)[1]

        if callback.startswith("cancel_hist:"):
            context.user_data.pop(PREVIEW_KEY_HISTORY, None)
            try:
                await query.edit_message_caption(
                    caption=f"❌ Cancelado — imagem de {pendente['codigo'] if pendente else chave_cb} descartada.",
                    reply_markup=None,
                )
            except Exception:
                await query.message.reply_text("❌ Captura cancelada.")
            return

        # confirm_hist
        if not pendente or pendente.get("chave_json") != chave_cb:
            await query.answer("⚠️ Prévia expirada. Capture novamente.", show_alert=True)
            try:
                await query.edit_message_reply_markup(reply_markup=None)
            except Exception:
                pass
            return

        await query.answer("Salvando…")
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass

        codigo = pendente["codigo"]
        imagem = pendente["imagem"]
        context.user_data.pop(PREVIEW_KEY_HISTORY, None)

        try:
            resultado = await asyncio.to_thread(
                salvar_imagem_no_painel,
                codigo, "print_antigo", imagem,
                "captura_manual_admin_historico", True,
            )
            status_txt = resultado.get("status", "ok")
            await query.message.reply_text(
                f"✅ Histórico salvo — {codigo}\nStatus: {status_txt}"
            )
        except Exception as e:
            logging.exception("Erro ao salvar histórico confirmado para %s: %s", codigo, e)
            await query.message.reply_text(f"❌ Falha ao salvar histórico de {codigo}.")
        return

    # ── Confirmação de prévia: Noturna ────────────────────────────────────────
    if callback.startswith("confirm_noc:") or callback.startswith("cancel_noc:"):
        admins    = context.bot_data.get("access_control", {}).get("admin_user_ids", set())
        operadores = context.bot_data.get("access_control", {}).get("operador_user_ids", set())
        if not user or (user.id not in admins and user.id not in operadores):
            await query.answer("⛔ Apenas admins e operadores.", show_alert=True)
            return

        pendente = context.user_data.get(PREVIEW_KEY_NOTURNA)
        chave_cb = callback.split(":", 1)[1]

        if callback.startswith("cancel_noc:"):
            context.user_data.pop(PREVIEW_KEY_NOTURNA, None)
            try:
                await query.edit_message_caption(
                    caption=f"❌ Cancelado — imagem noturna de {pendente['codigo'] if pendente else chave_cb} descartada.",
                    reply_markup=None,
                )
            except Exception:
                await query.message.reply_text("❌ Captura noturna cancelada.")
            return

        # confirm_noc
        if not pendente or pendente.get("chave_json") != chave_cb:
            await query.answer("⚠️ Prévia expirada. Capture novamente.", show_alert=True)
            try:
                await query.edit_message_reply_markup(reply_markup=None)
            except Exception:
                pass
            return

        await query.answer("Salvando…")
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass

        codigo      = pendente["codigo"]
        imagem      = pendente["imagem"]
        inicio_str  = pendente.get("inicio_noc", "")
        fim_str     = pendente.get("fim_noc", "")
        canais_ok   = pendente.get("canais_ok", 0)
        total       = pendente.get("total", 0)
        canais_live = pendente.get("canais_live", 0)
        context.user_data.pop(PREVIEW_KEY_NOTURNA, None)

        try:
            resultado = await asyncio.to_thread(
                salvar_imagem_no_painel,
                codigo, "imagem_noturna", imagem,
                "captura_manual_admin_noturna", True,
            )
            nota_live = f"\n📡 {canais_live} canal(is) Intelbras — frame ao vivo" if canais_live else ""
            status_txt = resultado.get("status", "ok")
            await query.message.reply_text(
                f"🌙 Imagem noturna salva — {codigo}\n"
                f"📅 {inicio_str} → {fim_str}\n"
                f"✅ Frames: {canais_ok}/{total}"
                f"{nota_live}\n"
                f"📦 Status: {status_txt}"
            )
        except Exception as e:
            logging.exception("Erro ao salvar noturna confirmada para %s: %s", codigo, e)
            await query.message.reply_text(f"❌ Falha ao salvar imagem noturna de {codigo}.")
        return



    if callback.startswith("menu:"):
        modo = callback.split(":", 1)[1]
        if modo == "live":
            context.user_data["modo_consulta"] = MODO_CONSULTA_LIVE
            await query.message.reply_text("Digite o código para print ao vivo:")
        elif modo == "history":
            context.user_data["modo_consulta"] = MODO_CONSULTA_HISTORY
            await query.message.reply_text("Digite o código para consultar o histórico de imagens:")
        elif modo == "night":
            context.user_data["modo_consulta"] = MODO_CONSULTA_NIGHT
            await query.message.reply_text("Digite o código para consultar as imagens noturnas:")
        elif modo == "add_history":
            if not user or user.id not in admins:
                await query.message.reply_text("⛔ Apenas admins podem usar esta opção.")
                return
            context.user_data["modo_consulta"] = MODO_CONSULTA_ADD_HISTORY
            await query.message.reply_text("Digite o código para adicionar o mosaico ao histórico:")
        elif modo == "add_night":
            if not user or user.id not in admins:
                await query.message.reply_text("⛔ Apenas admins podem usar esta opção.")
                return
            context.user_data["modo_consulta"] = MODO_CONSULTA_ADD_NIGHT
            await query.message.reply_text("🌙 Digite o código do DVR para capturar e salvar a imagem noturna:")
        return

    if callback.startswith("addhist:"):
        # Botao do aviso de DVR trocado (app/troca_dvr.py): print novo para o historico,
        # com a mesma previa Salvar/Cancelar do menu. A config ja foi recarregada no
        # inicio do handler: pega os canais que a serial_auto acabou de gravar.
        if not user or user.id not in admins:
            await query.message.reply_text("⛔ Apenas admins podem usar esta opção.")
            return
        alvo = normalizar_codigo(callback[8:])
        exatos = [(c, d) for c, d in buscar_registros_por_codigo(dados, alvo)
                  if normalizar_codigo(d.get("codigo_original") or c) == alvo]
        if not exatos:
            await query.message.reply_text(f"❌ DVR {alvo} não encontrado no cadastro ativo.")
            return
        chave_json, dvr = exatos[0]
        await processar_adicionar_historico(query, context, chave_json, dvr)
        return

    if callback.startswith("hist:"):
        chave_json = callback[5:]
        if chave_json not in dados:
            await query.edit_message_text("❌ Registro não encontrado. Tente novamente.")
            return
        dvr = dados[chave_json]
        await enviar_historico_ou_noturna(query.message, dvr.get("codigo_original") or chave_json, "print_antigo")
        return

    if callback.startswith("night:"):
        chave_json = callback[6:]
        if chave_json not in dados:
            await query.edit_message_text("❌ Registro não encontrado. Tente novamente.")
            return
        dvr = dados[chave_json]
        await enviar_historico_ou_noturna(query.message, dvr.get("codigo_original") or chave_json, "imagem_noturna")
        return

    if callback.startswith("inat:"):
        # DVR desativado no painel: so o historico de imagens salvas
        achado = buscar_inativo_por_id(context, callback[5:])
        if not achado:
            await query.edit_message_text("❌ DVR não está mais desativado (ou foi excluído). Digite o código de novo.")
            return
        chave_i, d_i = achado
        await enviar_historico_ou_noturna(query.message, d_i.get("codigo_original") or chave_i, "print_antigo")
        return

    if not callback.startswith("sel:"):
        await query.edit_message_text("❌ Opção inválida.")
        return

    chave_json = callback[4:]
    if chave_json not in dados:
        await query.edit_message_text("❌ Registro não encontrado. Tente novamente.")
        return

    dvr = dados[chave_json]
    codigo_exibir = dvr.get("codigo_original") or chave_json

    try:
        await query.edit_message_text(f"✅ Selecionado: {codigo_exibir}")
    except Exception:
        pass

    modo = context.user_data.get("modo_consulta", MODO_CONSULTA_LIVE)
    if modo == MODO_CONSULTA_HISTORY:
        await enviar_historico_ou_noturna(query.message, codigo_exibir, "print_antigo")
        return
    if modo == MODO_CONSULTA_NIGHT:
        await enviar_historico_ou_noturna(query.message, codigo_exibir, "imagem_noturna")
        return
    if modo == MODO_CONSULTA_ADD_HISTORY:
        if not user or user.id not in admins:
            await query.message.reply_text("⛔ Apenas admins podem usar esta opção.")
            return
        await processar_adicionar_historico(query, context, chave_json, dvr)
        return
    if modo == MODO_CONSULTA_ADD_NIGHT:
        if not user or user.id not in admins:
            await query.message.reply_text("⛔ Apenas admins podem usar esta opção.")
            return
        await processar_adicionar_noturna(query, context, chave_json, dvr)
        return

    await processar_dvr(query, context, chave_json, dvr)


async def comando_desconhecido(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await recarregar_config(context)
    permitido, motivo = await checar_acesso(update, context)
    if not permitido:
        await enviar_mensagem_acesso_negado(update, context, motivo)
        return
    await update.message.reply_text(
        "⚠️ Comando não reconhecido. Use /start, /adicionar_historico ou digite o código do DVR."
    )


async def tratar_erro(update: object, context: ContextTypes.DEFAULT_TYPE):
    # Queda momentanea de rede com a API do Telegram (httpx.ReadError, timeout no
    # long polling do getUpdates): o PTB ja repete sozinho. Registra 1 linha, sem
    # traceback e sem responder "erro interno" ao usuario (a resposta tambem falharia).
    from telegram.error import NetworkError as _TgNetworkError, BadRequest as _TgBadRequest
    # BadRequest HERDA de NetworkError no PTB, mas e erro de codigo (mensagem longa,
    # botao invalido...) — esse continua com traceback.
    if (isinstance(context.error, _TgNetworkError)          # inclui TimedOut
            and not isinstance(context.error, _TgBadRequest)):
        logging.warning("Telegram: falha de rede transitoria (%s) — o bot tenta de novo sozinho",
                        context.error)
        return
    logging.exception("Erro não tratado no bot:", exc_info=context.error)
    try:
        if isinstance(update, Update):
            if update.message:
                await update.message.reply_text("❌ Ocorreu um erro interno no bot.")
            elif update.callback_query:
                await update.callback_query.message.reply_text("❌ Ocorreu um erro interno no bot.")
    except Exception:
        pass
