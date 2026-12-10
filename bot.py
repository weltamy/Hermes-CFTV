# -*- coding: utf-8 -*-
"""
bot.py -- entrada do bot do Telegram (servico Hermes-Bot via NSSM).
O codigo mora em bot_core/ (dividido em 27/11/2026; ver bot_core/__init__.py).
Modulo opcional: modulos.bot_telegram = false no hermes.toml desliga.
"""
import sys

import hermes_config as _hc

if __name__ == "__main__":
    if not _hc.ativo("modulos.bot_telegram"):
        print("Bot Telegram desligado no hermes.toml (modulos.bot_telegram = false). "
              "Se ele roda como servico, remova o servico Hermes-Bot.")
        sys.exit(0)
    from bot_core.main import main
    main()
