# -*- coding: utf-8 -*-
"""
bot_core -- o bot do Telegram do Hermes, dividido do antigo bot.py (2.346 linhas) em 27/11/2026.
O servico continua rodando `python bot.py` (entrada fina). Ordem de dependencia (cada modulo so
importa dos anteriores): base, config, acesso, imagem, busca, menus, contexto, painel, consulta,
print_vivo, historico, noturna, topologia_mapa, topologia, comandos, handlers, main.
Importar bot_core.base trava a porta 47891 (instancia unica) e configura o logs/bot.log.
"""
