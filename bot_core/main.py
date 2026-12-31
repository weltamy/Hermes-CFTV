# -*- coding: utf-8 -*-
"""bot_core/main.py -- MAIN: monta o Application e registra os handlers
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (ARQUIVO_DVRS, ApplicationBuilder, CallbackQueryHandler, CommandHandler, 
    MessageHandler, TOKEN, filters, logging)  # noqa: F401
from .config import (carregar_config)  # noqa: F401
from .comandos import (comando_adicionar_historico,
    comando_verificar_noturna, set_commands, start)  # noqa: F401
from .handlers import (comando_desconhecido, escolher_opcao, receber_texto, tratar_erro)  # noqa: F401

# =============================================================================
# MAIN
# =============================================================================

def main():
    if not TOKEN or ":" not in TOKEN:
        raise RuntimeError("Defina BOT_TOKEN antes de iniciar o bot.")

    try:
        carregar_config()       # painel; contingencia: saida_bot.json
    except Exception as e:
        raise RuntimeError(f"Sem configuracao: painel fora do ar e {ARQUIVO_DVRS} ausente ({e})")

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .read_timeout(60)
        .write_timeout(60)
        .connect_timeout(10)
        .pool_timeout(10)
        .get_updates_read_timeout(30)
        # Processa updates em paralelo: uma captura longa (60-180 s) nao
        # trava mais os outros usuarios. ffmpeg limitado por _SEM_FFMPEG.
        .concurrent_updates(8)
        .build()
    )
    app.post_init = set_commands

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("adicionar_historico", comando_adicionar_historico))
    app.add_handler(CommandHandler("verificar_imagens_noturnas", comando_verificar_noturna))
    app.add_handler(CallbackQueryHandler(escolher_opcao))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receber_texto))
    app.add_handler(MessageHandler(filters.COMMAND, comando_desconhecido))
    app.add_error_handler(tratar_erro)

    # -1: Telegram fora do ar no inicio -> insiste ate conectar (o padrao 0 derrubava o servico
    # no 1o timeout). Token invalido continua parando na hora.
    logging.info("Conectando ao Telegram...")
    app.run_polling(drop_pending_updates=True, bootstrap_retries=-1)


if __name__ == "__main__":
    main()
