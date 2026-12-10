# -*- coding: utf-8 -*-
"""bot_core/print_vivo.py -- PROCESSAR DVR -- PRINT AO VIVO
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (ContextTypes, GLOBAL_TO_PER_CH, asyncio, combinar_mosaico, imagem_erro, 
    logging)  # noqa: F401
from .imagem import (animacao_processando, capturar_canal_com_tipos_e_senhas, dvr_online, 
    enviar_foto_com_retry, montar_fila_senhas, montar_texto_offline, obter_tipos_teste, 
    texto_erro_canal)  # noqa: F401
from .menus import (montar_botoes_pos_consulta, obter_message_obj)  # noqa: F401
from .painel import (enviar_aprendizado_para_painel)  # noqa: F401

# =============================================================================
# PROCESSAR DVR — PRINT AO VIVO
# =============================================================================

# Canais do MESMO DVR capturados ao mesmo tempo. Era 4: DVR pequeno (ex.: 193 - B,
# DS-7204HGHI-K1) nao entrega 4 mainstreams simultaneos a tempo e canais caiam
# por timeout. 2 + repescagem serial dos que falharem.
BOT_CANAIS_PARALELOS = 2


async def capturar_canais(dvr, codigo, usuario, senhas, tipos_teste, canais, imagens):
    """
    Preenche `imagens` na ordem dos canais. Canal a canal ate o primeiro frame
    (descobre senha/tipo sem multiplicar tentativas de login por canal — risco
    de bloqueio); o restante em paralelo (BOT_CANAIS_PARALELOS por DVR, e o
    _SEM_FFMPEG global) com a senha/tipo descobertos no inicio da fila.
    Antes era tudo serial: DVR de 16 canais levava 25-50 s.
    Canais ainda em captura ficam None (combinar_mosaico mostra "SEM IMAGEM"),
    o que permite o mosaico parcial no timeout.
    """
    cod = codigo.replace(" ", "_")
    senha_usada = tipo_usado = None
    canal = 1
    while canal <= canais and senha_usada is None:
        img, status, s_ok, t_ok = await asyncio.to_thread(
            capturar_canal_com_tipos_e_senhas, dvr, canal, cod, usuario, senhas, tipos_teste)
        if img:
            imagens.append(img)
            senha_usada, tipo_usado = s_ok, t_ok
        else:
            imagens.append(imagem_erro(texto_erro_canal(canal, status)))
            logging.warning("capturar_canais: %s canal %d falhou (%s)", codigo, canal, status)
        canal += 1
    if canal > canais:
        return senha_usada, tipo_usado

    senhas_p = [senha_usada] + [x for x in senhas if x != senha_usada]
    tipos_p  = [tipo_usado] + [x for x in tipos_teste if x != tipo_usado]
    restantes = list(range(canal, canais + 1))
    base = len(imagens)
    imagens.extend([None] * len(restantes))
    sem = asyncio.Semaphore(BOT_CANAIS_PARALELOS)

    falhos = {}   # indice -> (canal, status)

    async def _um(i, c):
        async with sem:
            img, status, _s, _t = await asyncio.to_thread(
                capturar_canal_com_tipos_e_senhas, dvr, c, cod, usuario, senhas_p, tipos_p)
        if img:
            imagens[base + i] = img
        else:
            imagens[base + i] = imagem_erro(texto_erro_canal(c, status))
            falhos[i] = (c, status)

    await asyncio.gather(*(_um(i, c) for i, c in enumerate(restantes)))

    # Repescagem: canal que falhou com o DVR ja respondendo (timeout/fail) quase
    # sempre e disputa de banda/sessao com os outros canais. Tenta de novo, um
    # por vez. Falha de senha nao repete (evita bloqueio de conta).
    for i, (c, status) in sorted(falhos.items()):
        if status == "auth_fail":
            continue
        img, status2, _s, _t = await asyncio.to_thread(
            capturar_canal_com_tipos_e_senhas, dvr, c, cod, usuario, senhas_p, tipos_p)
        if img:
            imagens[base + i] = img
            logging.info("capturar_canais: %s canal %d recuperado na repescagem (%s)",
                         codigo, c, status)
        else:
            logging.warning("capturar_canais: %s canal %d falhou (%s; repescagem: %s)",
                            codigo, c, status, status2)
    return senha_usada, tipo_usado


async def processar_dvr(update_or_query, context: ContextTypes.DEFAULT_TYPE, chave_json: str, dvr: dict):
    msg = obter_message_obj(update_or_query)
    if not msg:
        return

    codigo = dvr.get("codigo_original") or chave_json
    usuario = dvr.get("usuario_login") or context.bot_data.get("global_user", "admin")
    senhas = montar_fila_senhas(dvr, context.bot_data.get("global_passwords", []))
    tipos_teste = obter_tipos_teste(dvr)

    if not dvr_online(dvr["ip"], int(dvr.get("rtsp_port", 554))):
        await msg.reply_text(montar_texto_offline(codigo, dvr), reply_markup=montar_botoes_pos_consulta(chave_json))
        return

    status_msg = await msg.reply_text("🔄 Processando...")
    anim_task = asyncio.create_task(animacao_processando(status_msg))

    imagens = []
    senha_usada = None
    tipo_usado = None

    # Timeout global: 15 s por canal, mínimo 60 s, máximo 120 s
    _n_canais_est = max(1, int(dvr.get("canais", 1)))
    _timeout_global = max(60, min(120, _n_canais_est * GLOBAL_TO_PER_CH))

    try:
        async with asyncio.timeout(_timeout_global):
            canais = max(1, int(dvr.get("canais", 1)))
            senha_usada, tipo_usado = await capturar_canais(
                dvr, codigo, usuario, senhas, tipos_teste, canais, imagens
            )

            await asyncio.to_thread(
                enviar_aprendizado_para_painel,
                codigo, dvr["ip"], None, None, "", canais
            )

            mosaico = combinar_mosaico(imagens)
            await enviar_foto_com_retry(
                msg, mosaico,
                caption=f"Imagens — {codigo}",
                reply_markup=montar_botoes_pos_consulta(chave_json),
            )
    except asyncio.TimeoutError:
        logging.warning("processar_dvr: timeout global (%ds) para %s", _timeout_global, codigo)
        if any(i is not None for i in imagens):
            # Envia o que capturou até agora (canais ainda em captura saem "SEM IMAGEM")
            try:
                mosaico_parcial = combinar_mosaico(imagens)
                await enviar_foto_com_retry(
                    msg, mosaico_parcial,
                    caption=(
                        f"⏱ {codigo} — Tempo esgotado ({_timeout_global}s)\n"
                        f"Capturados {sum(1 for i in imagens if i is not None)}/{_n_canais_est} canal(is)."
                    ),
                    reply_markup=montar_botoes_pos_consulta(chave_json),
                )
            except Exception:
                await msg.reply_text(
                    f"⏱ {codigo} — Tempo esgotado. Tente novamente.",
                    reply_markup=montar_botoes_pos_consulta(chave_json)
                )
        else:
            await msg.reply_text(
                f"⏱ {codigo} — Tempo esgotado sem captura ({_timeout_global}s).\n"
                "O DVR pode estar lento ou congestionado.",
                reply_markup=montar_botoes_pos_consulta(chave_json)
            )
    except Exception as e:
        logging.exception("Erro ao processar DVR %s: %s", codigo, e)
        await msg.reply_text(
            f"❌ Falha ao capturar imagens de {codigo}.",
            reply_markup=montar_botoes_pos_consulta(chave_json)
        )
    finally:
        anim_task.cancel()
        try:
            await status_msg.delete()
        except Exception:
            pass
