# -*- coding: utf-8 -*-
"""
app/armazenamento.py -- quanto espaco os arquivos do Hermes ocupam (sem Flask).

Thread no Hermes-Worker: 1 medicao por dia e por tipo (TIPOS), gravada em
instance/consumo.db, tabela `armazenamento` (GUARDAR_DIAS; a limpeza de 7 dias do
consumo nao mexe nela). A pagina /logs/consumo le por `dados()`.

Tipo que nao pode ser lido fica SEM medida no dia (nunca zero) e e tentado de novo
a cada VERIFICAR_S. So le o disco: nao apaga nada.

Backup: a 1a pasta de HERMES_BACKUP_DIRS (.env) ou ~/Documents/Backup_DB_Hermes, como no
backup_hermes.py (nao importado porque mexe no logging). Sem nenhuma das duas, o tipo nao aparece.
"""
import fnmatch
import logging
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Iterable
from contextlib import closing
from datetime import date, timedelta
from typing import Any, NamedTuple

from . import consumo

logger = logging.getLogger("hermes")

VERIFICAR_S = 30 * 60
ESPERA_INICIAL_S = 3 * 60      # deixa o servico assentar
GUARDAR_DIAS = 400
HISTORICO_DIAS = 30
JANELA_DIAS = 7


def _pasta_backup() -> str:
    """Pasta configurada vale mesmo fora do ar (fica sem medida); a padrao, so se existir."""
    configuradas = [p for p in os.environ.get("HERMES_BACKUP_DIRS", "").split(";") if p]
    if configuradas:
        return next((p for p in configuradas if os.path.isdir(p)), configuradas[0])
    padrao = os.path.join(os.path.expanduser("~"), "Documents", "Backup_DB_Hermes")
    return padrao if os.path.isdir(padrao) else ""


_BACKUP_DIR = _pasta_backup()


class Tipo(NamedTuple):
    chave: str
    nome: str
    detalhe: str
    caminhos: tuple[str, ...]  # pastas (com subpastas) ou padroes com *
    externo: bool = False      # fora do projeto: pasta ausente = sem medida, nao zero


def _p(*partes: str) -> str:
    return os.path.join(consumo.BASE_DIR, *partes)


TIPOS = (
    Tipo("image_bank", "Banco de imagens", "prints das câmeras", (_p("storage", "image_bank"),)),
    Tipo("noturnas", "Imagens noturnas", "só registro", (_p("storage", "imagens_noturnas"),)),
    Tipo("modelos", "Modelo de imagem", "reconhece ambiente interno (P/B)", (_p("instance", "modelos"),)),
    Tipo("config_dvrs", "Configurações dos DVRs", "cópias por DVR", (_p("instance", "config_dvrs"),)),
    Tipo("logs", "Logs", "painel, worker e bot", (_p("logs"),)),
    Tipo("bancos", "Bancos de dados", "cadastro e consumo", (_p("instance", "*.db*"),)),
    Tipo("correcoes", "Correções nos DVRs", "cópias de antes de alterar",
         (_p("instance", "correcoes"),)),
    Tipo("pb_amostras", "Amostras P/B", "renovadas a cada rodada", (_p("instance", "pb_amostras"),)),
) + ((Tipo("backup", "Backups do Hermes", "cópias diárias", (_BACKUP_DIR,), externo=True),) if _BACKUP_DIR else ())


def garantir_tabela(con: sqlite3.Connection) -> None:
    con.execute("CREATE TABLE IF NOT EXISTS armazenamento (dia TEXT NOT NULL, tipo TEXT NOT NULL, "
                "arquivos INTEGER NOT NULL, bytes INTEGER NOT NULL, PRIMARY KEY (dia, tipo))")


# ---------------------------------------------------------------------------
# Medicao
# ---------------------------------------------------------------------------

def _existe_pasta(caminho: str) -> bool:
    """Como os.path.isdir, mas sem permissao da erro (isdir diria 'nao existe')."""
    try:
        return stat.S_ISDIR(os.stat(caminho).st_mode)
    except FileNotFoundError:
        return False


def _lotes(tipo: Tipo, caminho: str) -> Iterable[list[str]]:
    pasta, padrao = os.path.split(caminho) if "*" in caminho else (caminho, "")
    if not _existe_pasta(pasta):
        if tipo.externo:
            raise FileNotFoundError("pasta não encontrada: %s" % pasta)
        return []
    if padrao:
        with os.scandir(pasta) as itens:
            return [[i.path for i in itens if fnmatch.fnmatch(i.name, padrao) and i.is_file()]]
    return ([os.path.join(d, f) for f in fs] for d, _, fs in os.walk(pasta, onerror=_falha_na_pasta))


def _falha_na_pasta(erro: OSError) -> None:
    if not isinstance(erro, FileNotFoundError):     # subpasta apagada no meio da leitura: normal
        raise erro


def _somar(arquivos: list[str]) -> tuple[int, int]:
    n = total = 0
    for arq in arquivos:
        try:
            total += os.path.getsize(arq)
        except FileNotFoundError:                   # apagado no meio da leitura: normal
            continue
        n += 1
    return n, total


def medir(tipo: Tipo) -> tuple[int, int] | None:
    """(arquivos, bytes) ou None quando nao deu para ler."""
    n = total = 0
    try:
        for caminho in tipo.caminhos:
            for lote in _lotes(tipo, caminho):
                a, b = _somar(lote)
                n, total = n + a, total + b
    except OSError as e:
        logger.warning("Armazenamento: %s nao medido (%s)", tipo.nome, e)
        return None
    return n, total


def medir_dia(dia: date, tipos: tuple[Tipo, ...] = TIPOS) -> bool:
    """Mede o que ainda falta no dia. True = gravou algo."""
    hoje = dia.isoformat()
    with closing(consumo.conectar()) as con:
        garantir_tabela(con)
        feitos = {r["tipo"] for r in con.execute("SELECT tipo FROM armazenamento WHERE dia = ?", (hoje,))}
        con.commit()
    # A leitura do disco pode levar dezenas de segundos: banco livre enquanto isso.
    medidas = [(hoje, t.chave, *m) for t in tipos if t.chave not in feitos for m in [medir(t)] if m]
    if not medidas:
        return False
    with closing(consumo.conectar()) as con:
        con.executemany("INSERT OR REPLACE INTO armazenamento (dia, tipo, arquivos, bytes) VALUES (?,?,?,?)", medidas)
        con.execute("DELETE FROM armazenamento WHERE dia < ?", ((dia - timedelta(days=GUARDAR_DIAS)).isoformat(),))
        con.commit()
    return True


def _loop() -> None:
    time.sleep(ESPERA_INICIAL_S)
    while True:
        try:
            if medir_dia(date.today()):
                logger.info("Armazenamento: medicao do dia gravada")
        except Exception as e:
            logger.warning("Armazenamento: falha na medicao (%s: %s)", type(e).__name__, e)
        time.sleep(VERIFICAR_S)


def iniciar_thread_armazenamento() -> threading.Thread:
    t = threading.Thread(target=_loop, name="armazenamento", daemon=True)
    t.start()
    logger.info("Armazenamento: thread iniciada (1 medicao por dia, %d dias)", GUARDAR_DIAS)
    return t


# ---------------------------------------------------------------------------
# Leitura para a pagina
# ---------------------------------------------------------------------------

def _dias_entre(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def _resumo_tipo(tipo: Tipo, serie: dict[str, tuple[int, int]]) -> dict[str, Any]:
    """Crescimento contra a medicao de JANELA_DIAS atras (ou a mais proxima antes; sem ela, a 1a)."""
    base = {"chave": tipo.chave, "nome": tipo.nome, "detalhe": tipo.detalhe, "dia": None,
            "arquivos": None, "bytes": None, "dif_7d": None, "desde": None, "dias": None, "media_dia": None}
    if not serie:
        return base
    dias = sorted(serie)
    ultimo = dias[-1]
    atual = {**base, "dia": ultimo, "arquivos": serie[ultimo][0], "bytes": serie[ultimo][1]}
    if len(dias) == 1:
        return atual
    antigos = [d for d in dias if _dias_entre(d, ultimo) >= JANELA_DIAS]
    ref = antigos[-1] if antigos else dias[0]
    dif = serie[ultimo][1] - serie[ref][1]
    dias_passados = _dias_entre(ref, ultimo)
    return {**atual, "dif_7d": dif, "desde": ref, "dias": dias_passados, "media_dia": dif / dias_passados}


def _historico(por_dia: dict[str, dict[str, int]], n_tipos: int) -> list[dict[str, Any]]:
    """1 linha por dia medido. Cada tipo e comparado com a ULTIMA medida dele, e essa
    medida entra no total do dia sem leitura (`parcial`): pasta ilegivel nao parece queda."""
    linhas = []
    anterior: dict[str, int] = {}
    for dia in sorted(por_dia):
        hoje = por_dia[dia]
        difs = {t: b - anterior[t] for t, b in hoje.items() if t in anterior}
        anterior = {**anterior, **hoje}
        linhas.append({
            "dia": dia, "total": sum(anterior.values()), "parcial": len(hoje) < n_tipos,
            "dif_total": sum(difs.values()) if difs else None})
    return linhas[::-1][:HISTORICO_DIAS]


def dados(tipos: tuple[Tipo, ...] = TIPOS) -> dict[str, Any]:
    """{tipos, historico, total, media_dia}. Listas vazias = ainda sem medicao."""
    vazio = {"tipos": [], "historico": [], "total": None, "media_dia": None}
    if not os.path.isfile(consumo.DB_PATH):
        return vazio
    with closing(consumo.conectar()) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='armazenamento'").fetchone():
            return vazio
        linhas = con.execute("SELECT dia, tipo, arquivos, bytes FROM armazenamento").fetchall()
    if not linhas:
        return vazio
    series: dict[str, dict[str, tuple[int, int]]] = {t.chave: {} for t in tipos}
    por_dia: dict[str, dict[str, int]] = {}
    for r in linhas:
        if r["tipo"] in series:
            series[r["tipo"]][r["dia"]] = (r["arquivos"], r["bytes"])
            por_dia.setdefault(r["dia"], {})[r["tipo"]] = r["bytes"]
    resumo = [_resumo_tipo(t, series[t.chave]) for t in tipos]
    medias = [t["media_dia"] for t in resumo if t["media_dia"] is not None]
    return {"tipos": resumo, "historico": _historico(por_dia, len(tipos)),
            "total": sum(t["bytes"] or 0 for t in resumo), "media_dia": sum(medias) if medias else None}
