# -*- coding: utf-8 -*-
"""
agente_agendado.py -- roda o agente_lote ate acabar a fila, sem janela (pythonw), com log.
ESCREVE NOS DVRs. So roda com agente.ativo = true no hermes.toml.
Tarefa "Hermes - Agente Configuracao", 11h e 15h (agendar_agente_config.ps1;
no Linux, cron ou timer): checa, corrige e reinicia quando preciso os DVRs que faltam checar porque estavam offline.
Travas, freio e horario: agente_lote.py. Log: instance/agente_lote/agendado.log.
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime

_AQUI = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(os.path.dirname(_AQUI), "instance", "agente_lote", "agendado.log")
MAX_LOG = 2_000_000


def abrir_log(caminho: str):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    if os.path.exists(caminho) and os.path.getsize(caminho) > MAX_LOG:
        os.replace(caminho, caminho + ".1")
    return open(caminho, "a", encoding="utf-8", buffering=1)


def main() -> int:
    # pythonw nao tem stdout: precisa existir antes de importar o dvr_core
    sys.stdout = sys.stderr = abrir_log(LOG)
    print(f"\n##### {datetime.now():%d/%m/%Y %H:%M} rodada agendada", flush=True)
    sys.argv = ["agente_lote.py", "--lotes", "0", *sys.argv[1:]]
    try:
        sys.path.insert(0, _AQUI)
        import agente_lote
        codigo = agente_lote.main()
    except SystemExit as exc:   # argparse ou "ja existe um agente rodando"
        print(f"nao rodou: {exc.code}", flush=True)
        codigo = 1
    except Exception:  # noqa: BLE001 -- sem janela, o log e o unico lugar onde o erro aparece
        traceback.print_exc()
        codigo = 1
    print(f"##### fim {datetime.now():%H:%M}, saida {codigo}", flush=True)
    return codigo


if __name__ == "__main__":
    sys.exit(main())
