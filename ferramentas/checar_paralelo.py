# -*- coding: utf-8 -*-
"""
checar_paralelo.py -- checar_config.py para varios DVRs: coleta 6 por vez e compara com o gabarito
(agente.gabarito no hermes.toml) JA COLETADO (ele recusa login se for coletado varias vezes seguidas). SO LEITURA nos DVRs.

Uso (checkout principal): python ferramentas/checar_paralelo.py <codigo> [<codigo> ...]
Gabarito sem coleta ainda: rode uma vez  python ferramentas/checar_config.py <gabarito> <codigo>
"""
import sys
from concurrent.futures import ThreadPoolExecutor

import checar_config as cc  # mesma pasta (poe a raiz no sys.path e le o .env)
from dvr_core.repo import carregar_dvr

GABARITO = str(cc._hc.cfg("agente.gabarito") or "").strip()
SIMULTANEOS = 6


def main(codigos: list[str]) -> int:
    if not codigos:
        print(__doc__)
        return 1
    if not GABARITO:
        print("defina agente.gabarito no hermes.toml")
        return 2
    carregar_dvr(codigos[0])   # abre o cadastro do banco ANTES das threads; senao elas leem o JSON (pode estar velho)
    with ThreadPoolExecutor(SIMULTANEOS) as ex:
        erros = dict(zip(codigos, ex.map(cc.coletar, codigos)))
    bons = []
    for codigo, erro in erros.items():
        print(f"coleta {codigo}: {erro or 'ok'}")
        if not erro or erro.startswith("parcial"):
            cc._mostrar_cadastro(codigo, cc.conferir_cadastro(codigo, cc._pasta_dvr(codigo)))
            bons.append(codigo)
    if not bons:
        return 1
    saida = cc.main([GABARITO, *bons, "--sem-coletar"])
    return saida or int(len(bons) < len(erros))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
