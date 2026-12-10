# -*- coding: utf-8 -*-
"""bot_core/busca.py -- BUSCA DE DVR
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""


# =============================================================================
# BUSCA DE DVR
# =============================================================================

def normalizar_codigo(valor: str) -> str:
    return (valor or "").strip().upper()


def extrair_base_codigo(codigo: str) -> str:
    codigo = normalizar_codigo(codigo)
    if " - " in codigo:
        return codigo.split(" - ", 1)[0].strip()
    return codigo


def buscar_registros_por_codigo(dvrs: dict, texto_digitado: str):
    texto_digitado = normalizar_codigo(texto_digitado)
    if texto_digitado in dvrs:
        return [(texto_digitado, dvrs[texto_digitado])]

    encontrados = []
    base_digitada = extrair_base_codigo(texto_digitado)

    for chave_json, dados in dvrs.items():
        codigo_real = normalizar_codigo(dados.get("codigo_original") or chave_json)
        if extrair_base_codigo(codigo_real) == base_digitada:
            encontrados.append((chave_json, dados))

    encontrados.sort(key=lambda x: normalizar_codigo(x[1].get("codigo_original") or x[0]))
    return encontrados


def abreviar_codigo(codigo: str, limite: int = 20) -> str:
    codigo = codigo or ""
    if len(codigo) <= limite:
        return codigo
    return codigo[:limite - 3] + "..."
