# -*- coding: utf-8 -*-
"""
worker_estado.py -- Fase 4: rotinas de fundo fora do processo do painel.

HERMES_THREADS (no .env) decide QUEM roda monitor, diagnostico, serial e
retencao:
  painel  (padrao) -- como sempre: as threads sobem dentro do Hermes-Painel e
                      o estado e lido da memoria.
  worker           -- as threads rodam no servico Hermes-Worker (worker.py).
                      O painel le o estado pela tabela worker_status e manda
                      "rodar agora" / "forcar diagnostico" pela worker_comandos.

Sem Flask: usado pelo painel e pelo worker.py.
"""
import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime

logger = logging.getLogger("hermes")

ROTINAS          = ("monitor", "diagnostico", "serial", "retencao", "pb")
CICLO_SEG        = 5      # worker: publica o estado e le comandos a cada N s
WORKER_MORTO_SEG = 120    # heartbeat mais velho que isto = worker parado

COMANDOS = {   # tipo -> (rotina, descricao)
    "monitor_rodar":      ("monitor",     "rodada do monitor agora"),
    "diagnostico_forcar": ("diagnostico", "rodada de diagnostico agora"),
    "serial_forcar":      ("serial",      "rodada do serial agora"),
    "retencao_forcar":    ("retencao",    "rodada de retencao agora"),
    "pb_forcar":          ("pb",          "varredura de canais P/B agora"),
    "pb_rechecar":        ("pb",          "recheckagem so dos canais P/B"),
}


def modo() -> str:
    return "worker" if os.environ.get("HERMES_THREADS", "painel").strip().lower() == "worker" else "painel"


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _con(timeout=10):
    from .database import conectar
    con = conectar(timeout=timeout)
    con.row_factory = sqlite3.Row
    return con


def garantir_tabelas(db):
    """Idempotente. Chamado pelo init_db (painel) e pelo worker.py."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS worker_status (
            rotina        TEXT PRIMARY KEY,
            dados         TEXT NOT NULL DEFAULT '{}',
            atualizado_em TEXT NOT NULL DEFAULT ''
        )""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS worker_comandos (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            tipo       TEXT NOT NULL,
            criado_em  TEXT NOT NULL,
            criado_por TEXT NOT NULL DEFAULT '',
            feito_em   TEXT,
            resultado  TEXT
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_worker_comandos_pend "
               "ON worker_comandos(feito_em, id)")


# ── estado local (processo que roda as threads) ──────────────────────────────
def _estado_local(rotina: str) -> dict:
    if rotina == "monitor":
        from . import monitor as M
        d = dict(M._monitor_status)
        d["thread_alive"] = bool(M._monitor_thread and M._monitor_thread.is_alive())
        return d
    if rotina == "diagnostico":
        from .diagnostico import status_diagnostico
        return dict(status_diagnostico())
    if rotina == "serial":
        from .serial_auto import status_serial_auto
        return dict(status_serial_auto())
    if rotina == "retencao":
        from .retencao_auto import status_retencao_auto
        return dict(status_retencao_auto())
    if rotina == "pb":
        from .pb_auto import status_pb_auto
        return dict(status_pb_auto())
    raise ValueError(rotina)


def publicar(iniciado_em: str = ""):
    """Worker: grava o estado das 4 rotinas + o heartbeat numa transacao."""
    agora = _agora()
    linhas = []
    for r in ROTINAS:
        try:
            linhas.append((r, json.dumps(_estado_local(r), default=str, ensure_ascii=False), agora))
        except Exception as e:
            linhas.append((r, json.dumps({"erro_estado": str(e)}), agora))
    linhas.append(("worker", json.dumps({"pid": os.getpid(), "iniciado_em": iniciado_em,
                                         "heartbeat": agora}), agora))
    con = _con()
    try:
        con.executemany("INSERT INTO worker_status (rotina, dados, atualizado_em) VALUES (?,?,?) "
                        "ON CONFLICT(rotina) DO UPDATE SET dados=excluded.dados, "
                        "atualizado_em=excluded.atualizado_em", linhas)
        con.commit()
    finally:
        con.close()


# ── leitura (painel) ─────────────────────────────────────────────────────────
def worker_vivo():
    """-> (vivo, idade_seg | None, dados do heartbeat)"""
    try:
        con = _con(5)
        try:
            row = con.execute("SELECT dados, atualizado_em FROM worker_status WHERE rotina='worker'").fetchone()
        finally:
            con.close()
    except Exception:
        return False, None, {}
    if not row or not row["atualizado_em"]:
        return False, None, {}
    idade = (datetime.now() - datetime.strptime(row["atualizado_em"], "%Y-%m-%d %H:%M:%S")).total_seconds()
    return idade <= WORKER_MORTO_SEG, int(idade), json.loads(row["dados"] or "{}")


def estado(rotina: str) -> dict:
    """Estado de uma rotina no formato de sempre (em_andamento, ultima_rodada,
    proxima_rodada, progresso, total, thread_alive...), venha de onde vier."""
    if modo() == "painel":
        d = _estado_local(rotina)
        d["fonte"] = "painel"
        return d
    vivo, idade, _hb = worker_vivo()
    d = {}
    try:
        con = _con(5)
        try:
            row = con.execute("SELECT dados FROM worker_status WHERE rotina=?", (rotina,)).fetchone()
        finally:
            con.close()
        if row:
            d = json.loads(row["dados"] or "{}")
    except Exception as e:
        d = {"erro_estado": str(e)}
    for k, v in (("ultima_rodada", None), ("proxima_rodada", None), ("em_andamento", False),
                 ("progresso", 0), ("total", 0)):
        d.setdefault(k, v)
    # worker parado: a thread pode ter "estado" antigo gravado, mas nao esta viva
    d["thread_alive"] = bool(d.get("thread_alive", True)) and vivo
    d["fonte"] = "worker"
    d["worker_vivo"] = vivo
    d["worker_idade_seg"] = idade
    return d


# ── comandos ─────────────────────────────────────────────────────────────────
def enfileirar(tipo: str, por: str = "") -> int:
    if tipo not in COMANDOS:
        raise ValueError(f"comando desconhecido: {tipo}")
    con = _con()
    try:
        pend = con.execute("SELECT id FROM worker_comandos WHERE tipo=? AND feito_em IS NULL "
                           "ORDER BY id LIMIT 1", (tipo,)).fetchone()
        if pend:                       # ja tem um igual na fila: nao duplica
            return int(pend["id"])
        cur = con.execute("INSERT INTO worker_comandos (tipo, criado_em, criado_por) VALUES (?,?,?)",
                          (tipo, _agora(), por or ""))
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


def _executar(tipo: str) -> str:
    rotina = COMANDOS[tipo][0]
    if _estado_local(rotina).get("em_andamento"):
        return "ignorado: rodada ja em andamento"
    if tipo == "monitor_rodar":
        from .monitor import _rodar_monitoramento
        threading.Thread(target=_rodar_monitoramento, name="dvr-monitor-agora", daemon=True).start()
    elif tipo == "diagnostico_forcar":
        from .diagnostico import forcar_rodada
        forcar_rodada()
    elif tipo == "serial_forcar":
        from .serial_auto import forcar_rodada
        forcar_rodada()
    elif tipo == "retencao_forcar":
        from .retencao_auto import forcar_rodada
        forcar_rodada()
    elif tipo == "pb_forcar":
        from .pb_auto import forcar_rodada
        forcar_rodada()
    elif tipo == "pb_rechecar":
        from .pb_auto import rechecar_pb
        rechecar_pb()
    return "iniciado"


def processar_comandos() -> int:
    """Worker: executa os comandos pendentes (mais antigos primeiro)."""
    con = _con()
    try:
        pend = con.execute("SELECT id, tipo, criado_por FROM worker_comandos "
                           "WHERE feito_em IS NULL ORDER BY id LIMIT 20").fetchall()
    finally:
        con.close()
    for c in pend:
        try:
            res = _executar(c["tipo"]) if c["tipo"] in COMANDOS else "ignorado: tipo desconhecido"
        except Exception as e:
            res = f"erro: {type(e).__name__}: {e}"[:200]
            logger.exception("Worker: comando %s falhou", c["tipo"])
        logger.info("Worker: comando #%d %s (por %s) -> %s", c["id"], c["tipo"], c["criado_por"] or "?", res)
        con = _con()
        try:
            con.execute("UPDATE worker_comandos SET feito_em=?, resultado=? WHERE id=?",
                        (_agora(), res, c["id"]))
            con.commit()
        finally:
            con.close()
    return len(pend)


def loop_worker(iniciado_em: str, parar: threading.Event):
    """Ciclo do worker: estado + heartbeat + comandos, a cada CICLO_SEG."""
    while not parar.is_set():
        try:
            publicar(iniciado_em)
            processar_comandos()
        except Exception:
            logger.exception("Worker: ciclo de estado/comandos falhou")
        parar.wait(CICLO_SEG)
