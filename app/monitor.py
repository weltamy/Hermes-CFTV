# -*- coding: utf-8 -*-
"""
monitor.py

Thread de monitoramento de DVRs, watchdog e carregador de dvr_tools.
Usa conexoes SQLite proprias (fora do contexto Flask) para ser thread-safe.
"""
import os
import sqlite3
import threading
import logging
import time as _time
import traceback as _tb
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

from .database import DB_PATH, BASE_DIR, conectar

logger = logging.getLogger("hermes")

import hermes_config as _hc
from dvr_core.config import PORTA_HTTP_PADRAO

MONITOR_INTERVALO  = int(_hc.cfg("rotinas.monitor.intervalo_min")) * 60
MONITOR_PORTA_HTTP = PORTA_HTTP_PADRAO
# Portas HTTP alternativas testadas no fallback TCP, quando o dvr_tools nao
# esta disponivel ou levantou excecao (dvr.portas_alternativas).
MONITOR_PORTAS_ALT = tuple(int(p) for p in (_hc.cfg("dvr.portas_alternativas") or ())
                           if int(p) != PORTA_HTTP_PADRAO)
MONITOR_WORKERS    = int(_hc.cfg("rotinas.monitor.workers"))
GRAV_FALHAS_MAX = 99                  # teto do contador de rodadas seguidas em DESCONFIGURADO
DESCONFIG_CICLOS_CONFIRMA = 2         # ranking: so conta DESCONFIGURADO visto em 2 rodadas seguidas

_monitor_thread  = None
_monitor_rodando = False
_monitor_lock    = threading.Lock()
_monitor_status  = {
    "ultima_rodada":  None,
    "proxima_rodada": None,
    "em_andamento":   False,
    "progresso":      0,
    "total":          0,
}

# dvr_tools cache
_dvr_tools        = None
_dvr_tools_tentou = False

STATUS_OFFLINE     = {"OFFLINE", "PING ALTO", "DESCONFIGURADO",
                      "ERRO DE HD+OFFLINE", "ERRO DE HD+DESCONFIGURADO"}
STATUS_DESCONFIG   = {"DESCONFIGURADO", "ERRO DE HD+DESCONFIGURADO"}
STATUS_OPERACIONAL = {"ONLINE", "ERRO DE HD", "ERRO DE DATA/HORA", "ERRO DE HD+DATA/HORA"}


# ---------------------------------------------------------------------------
# dvr_tools loader
# ---------------------------------------------------------------------------

def _carregar_dvr_tools():
    """Import NORMAL (sys.modules): um unico modulo dvr_tools no processo, com
    as mesmas travas (ocupar_dvr), cache e sessoes para todas as threads.
    Antes era spec_from_file_location, que criava copias fora do sys.modules."""
    import importlib as _il
    import sys as _sys
    if BASE_DIR not in _sys.path:
        _sys.path.insert(0, BASE_DIR)
    try:
        mod = _il.import_module("dvr_tools")
        logger.info("Monitor: dvr_tools carregado de %s", getattr(mod, "__file__", "?"))
        # Fase 2: dados dos DVRs vem do banco (app.dvr_repo), nao do JSON.
        # Reverter sem mexer no codigo: HERMES_DVR_FONTE=json no .env + restart.
        if os.environ.get("HERMES_DVR_FONTE", "banco").strip().lower() != "json" \
                and hasattr(mod, "definir_fonte_config"):
            from . import dvr_repo
            mod.definir_fonte_config(dvr_repo.fonte_config)
            logger.info("Monitor: dvr_tools lendo DVRs do BANCO (dvr_repo)")
        else:
            logger.info("Monitor: dvr_tools lendo DVRs do saida_bot.json")
        esperado = os.path.normcase(os.path.join(BASE_DIR, "dvr_tools.py"))
        if os.path.normcase(os.path.abspath(getattr(mod, "__file__", ""))) != esperado:
            logger.warning("Monitor: dvr_tools veio de fora do BASE_DIR (%s)", BASE_DIR)
        return mod
    except Exception:
        logger.error("Monitor: falha ao importar dvr_tools:\n%s", _tb.format_exc())
        return None


_dvr_tools_lock = threading.Lock()


def _get_dvr_tools():
    # Lock: na 1a rodada os 6 workers chamavam isto juntos e o modulo (180 KB)
    # podia ser executado ate 6x, cada copia instalando seu proxy de stdout.
    global _dvr_tools, _dvr_tools_tentou
    if _dvr_tools is not None:
        return _dvr_tools
    with _dvr_tools_lock:
        if _dvr_tools is None:
            _dvr_tools        = _carregar_dvr_tools()
            _dvr_tools_tentou = True
    return _dvr_tools


# ---------------------------------------------------------------------------
# TCP check
# ---------------------------------------------------------------------------

def _tcp_ok(host: str, porta: int, timeout: float = 4.0) -> bool:
    import socket as _s
    try:
        with _s.create_connection((host, int(porta)), timeout=timeout):
            return True
    except OSError:
        return False


def _tcp_ok_qualquer_porta(host: str, timeout: float = 4.0) -> bool:
    """
    Fallback TCP quando o dvr_tools nao pode responder. Testa a porta padrao
    e as alternativas (dvr.portas_alternativas).
    """
    if _tcp_ok(host, MONITOR_PORTA_HTTP, timeout):
        return True
    return any(_tcp_ok(host, p, timeout) for p in MONITOR_PORTAS_ALT)


# ---------------------------------------------------------------------------
# Checagem de um DVR
# ---------------------------------------------------------------------------

# Gravacao de 3 dias: o monitor usa a medicao da thread de diagnostico (ciclo
# de 2 h) em vez de refazer a busca a cada DVR. Mais velha que isto = sem dado.
GRAV_DIAG_MAX_IDADE_H = 6


_NAO_INFORMADO = object()   # sentinela: dado nao pre-carregado -> ler do banco


def _gravacao_do_diagnostico(dvr_id, row=_NAO_INFORMADO) -> dict:
    """Monta o dict no formato de dvr_tools._gravacao_3dias_dados a partir de
    dvr_diagnostico_struct. {"sem_dado": True} quando nao ha medicao recente.
    row = (verificado_em, canais_desconfig, canais_intermitentes) ja lida pela
    rodada (None = DVR sem linha no diagnostico); omitido = le do banco."""
    try:
        if row is _NAO_INFORMADO:
            con = conectar(timeout=5)
            row = con.execute(
                "SELECT verificado_em, canais_desconfig, canais_intermitentes "
                "FROM dvr_diagnostico_struct WHERE dvr_id = ?", (dvr_id,)
            ).fetchone()
            con.close()
        if not row or not row[0]:
            return {"sem_dado": True}
        idade = datetime.now() - datetime.strptime(str(row[0])[:19], "%Y-%m-%d %H:%M:%S")
        if idade > timedelta(hours=GRAV_DIAG_MAX_IDADE_H):
            return {"sem_dado": True}
    except Exception as e:
        logger.warning("Monitor: gravacao do diagnostico ilegivel dvr_id=%s (%s: %s) -> sem dado",
                       dvr_id, type(e).__name__, e)
        return {"sem_dado": True}

    def _lista(txt):
        return [int(x) for x in str(txt or "").split(",") if x.strip().isdigit()]

    return {"canais_desconfig":     _lista(row[1]),
            "canais_intermitentes": _lista(row[2]),
            "canais_ping_alto":     [],
            "fonte":                "diagnostico"}


def _diag_da_rodada(ds_em, canais_desconfig, canais_intermitentes, grav_vivo_ok_em):
    """Medicao de gravacao do diagnostico para o monitor, ou None (= sem dado,
    status nao muda) quando ela e anterior a checagem AO VIVO que tirou o DVR do
    DESCONFIGURADO. Sem isso o DVR alternava DESCONFIGURADO/ONLINE a cada rodada
    ate o diagnostico medir de novo (134 - C, 03/12) e cada volta somava no ranking."""
    if grav_vivo_ok_em and str(ds_em or "")[:19] <= str(grav_vivo_ok_em)[:19]:
        return None
    return (ds_em, canais_desconfig, canais_intermitentes)


def _checar_dvr_completo(dvr_id, codigo, ip, rtsp_port, gravacao_ao_vivo=False,
                         anterior=_NAO_INFORMADO, diag=_NAO_INFORMADO) -> dict:
    """anterior = (offline_desde, status, hd_erro_desde) e diag = linha do
    dvr_diagnostico_struct, pre-carregados pela rodada (None = sem linha).
    Omitidos (checagem avulsa da API) = le do banco, como antes."""
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        if anterior is _NAO_INFORMADO:
            _con = conectar(timeout=5)
            _row = _con.execute(
                "SELECT offline_desde, status, hd_erro_desde FROM dvr_monitor WHERE dvr_id = ?", (dvr_id,)
            ).fetchone()
            _con.close()
        else:
            _row = anterior
        anterior_offline_desde = _row[0] if _row and _row[0] else ""
        status_anterior_db     = _row[1] if _row and _row[1] else ""
        anterior_hd_erro_desde = _row[2] if _row and _row[2] else ""
    except Exception as e:
        # Sem o estado anterior o "offline desde" recomeca do zero: deixar rastro.
        logger.warning("Monitor: estado anterior ilegivel dvr_id=%s (%s: %s) -> offline_desde zerado",
                       dvr_id, type(e).__name__, e)
        anterior_offline_desde = ""
        status_anterior_db     = None   # leitura falhou -> monitorar() usa o JSON
        anterior_hd_erro_desde = ""

    # Retry com timeouts crescentes só faz sentido para DVRs que estavam online
    era_online = status_anterior_db not in STATUS_OFFLINE and bool(status_anterior_db)

    status = "OFFLINE"
    detalhe_hd = detalhe_datetime = detalhe_grav = senha_ok = ""
    verificado_em = agora

    mod = _get_dvr_tools()
    if mod is not None:
        try:
            # status_anterior vem do banco (dvr_monitor), nao do JSON: o monitor
            # nao reexporta o JSON, entao status_monitoramento la fica defasado.
            # DESCONFIGURADO por gravacao: o diagnostico pula esse status, entao a
            # medicao dele congelaria o DVR em DESCONFIGURADO — refaz ao vivo.
            if gravacao_ao_vivo or "DESCONFIGURADO" in (status_anterior_db or ""):
                dados_grav = None
            else:
                dados_grav = _gravacao_do_diagnostico(dvr_id, diag)
            with mod.ocupar_dvr(codigo, espera=20):
                r = mod.monitorar(codigo, porta_http=MONITOR_PORTA_HTTP,
                                   retry_on_fail=era_online,
                                   status_anterior=status_anterior_db,
                                   dados_gravacao=dados_grav)
            status           = r.get("status", "OFFLINE")
            detalhe_hd       = r.get("detalhe_hd") or ""
            detalhe_datetime = r.get("detalhe_datetime") or ""
            detalhe_grav     = r.get("detalhe_gravacao") or ""
            senha_ok         = r.get("senha_ok") or ""
            verificado_em    = r.get("verificado_em") or agora
        except Exception as e:
            logger.warning("Monitor: monitorar(%s) falhou: %s", codigo, e)
            ok_http = _tcp_ok_qualquer_porta(ip)
            ok_rtsp = _tcp_ok(ip, rtsp_port, timeout=3)
            status     = "ONLINE" if ok_http else ("PING ALTO" if ok_rtsp else "OFFLINE")
            detalhe_hd = "(fallback TCP)"
    else:
        ok_http = _tcp_ok_qualquer_porta(ip)
        ok_rtsp = _tcp_ok(ip, rtsp_port, timeout=3)
        status     = "ONLINE" if ok_http else ("PING ALTO" if ok_rtsp else "OFFLINE")
        detalhe_hd = "(dvr_tools indisponivel)"

    status_offline = status in STATUS_OFFLINE
    offline_desde  = (anterior_offline_desde if anterior_offline_desde else agora) \
                     if status_offline else ""

    status_hd_erro = "ERRO DE HD" in status
    hd_erro_desde  = (anterior_hd_erro_desde if anterior_hd_erro_desde else agora) \
                     if status_hd_erro else ""

    return {
        "dvr_id": dvr_id, "codigo": codigo, "status": status,
        "detalhe_hd": detalhe_hd, "detalhe_datetime": detalhe_datetime,
        "detalhe_grav": detalhe_grav, "senha_ok": senha_ok,
        "verificado_em": verificado_em, "offline_desde": offline_desde,
        "hd_erro_desde": hd_erro_desde,
    }


# ---------------------------------------------------------------------------
# Helpers de ranking
# ---------------------------------------------------------------------------

def _incrementar_ranking(con, dvr_id: int, coluna: str, agora: str):
    """Garante linha em dvr_ranking_eventos e incrementa a coluna pedida."""
    con.execute(
        "INSERT INTO dvr_ranking_eventos (dvr_id) VALUES (?) ON CONFLICT(dvr_id) DO NOTHING",
        (dvr_id,)
    )
    con.execute(
        f"UPDATE dvr_ranking_eventos SET {coluna} = {coluna} + 1 WHERE dvr_id = ?",
        (dvr_id,)
    )


def _verificar_e_contar_data_hora(con, dvr_id: int, resultado: dict, agora: str):
    """
    Usa o detalhe_datetime já calculado pelo monitorar() para detectar
    transição de ok→erro e incrementar data_hora_count no ranking.
    Não faz chamada HTTP adicional.
    """
    detalhe_dt = (resultado.get("detalhe_datetime") or "").lower()

    # erro quando monitorar() registrou diferença fora do limite; "ok" so com a
    # hora LIDA. Sem leitura (vazio, "erro ao ler...") mantem o status anterior:
    # antes virava "ok" e o proximo erro contava de novo.
    if detalhe_dt.startswith("diferenca"):
        status_novo = "erro"
    elif detalhe_dt.startswith("ok"):
        status_novo = "ok"
    else:
        return

    # estado anterior salvo no diagnóstico
    row = con.execute(
        "SELECT data_hora_status FROM dvr_diagnostico_struct WHERE dvr_id = ?", (dvr_id,)
    ).fetchone()
    status_ant = (row[0] or "") if row else ""

    # persiste novo status
    con.execute(
        "UPDATE dvr_diagnostico_struct SET data_hora_status = ? WHERE dvr_id = ?",
        (status_novo, dvr_id)
    )

    # incrementa somente na transição ok → erro
    if status_novo == "erro" and status_ant != "erro":
        _incrementar_ranking(con, dvr_id, "data_hora_count", agora)
        con.execute(
            "UPDATE dvr_ranking_eventos SET ultima_data_hora_em = ? WHERE dvr_id = ?",
            (agora, dvr_id)
        )
        logger.info("Monitor: data_hora erro detectado dvr_id=%s detalhe=%s",
                    dvr_id, detalhe_dt)


# ---------------------------------------------------------------------------
# Salvar resultado
# ---------------------------------------------------------------------------

def _salvar_resultado_monitor(resultado: dict, con=None):
    """
    Grava um resultado. Sem `con`: conexao e commit proprios (API, "Checar").
    Com `con` (lote da rodada): usa SAVEPOINT — um resultado com erro e
    desfeito sozinho — e quem chamou faz o commit.
    """
    proprio = con is None
    try:
        if proprio:
            con = conectar(timeout=10)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA busy_timeout=10000")
            con.row_factory = sqlite3.Row
        else:
            con.execute("SAVEPOINT resultado")
        dvr_id = resultado["dvr_id"]
        agora  = resultado["verificado_em"]

        anterior = con.execute(
            "SELECT status, offline_desde, grav_falhas, hd_erro_desde, grav_vivo_ok_em"
            " FROM dvr_monitor WHERE dvr_id = ?",
            (dvr_id,)
        ).fetchone()

        # ── DESCONFIGURADO: ciclos seguidos ───────────────────────────────────
        # grav_falhas = rodadas SEGUIDAS em DESCONFIGURADO (qualquer causa). O 1o
        # ciclo pode vir da medicao do diagnostico (ate 6 h); o 2o e ao vivo
        # (_checar_dvr_completo refaz a busca quando o anterior e DESCONFIGURADO).
        # O ranking so conta episodio confirmado (>= DESCONFIG_CICLOS_CONFIRMA).
        status_bruto      = resultado.get("status_bruto", resultado.get("status", ""))
        grav_falhas_atual = int(anterior["grav_falhas"]) if anterior and anterior["grav_falhas"] else 0
        if status_bruto in STATUS_DESCONFIG:
            grav_falhas_novo = min(grav_falhas_atual + 1, GRAV_FALHAS_MAX)
            logger.info("Monitor: %s — DESCONFIGURADO (%d rodada(s) seguida(s))",
                        resultado["codigo"], grav_falhas_novo)
        else:
            grav_falhas_novo = 0

        # Checagem ao vivo tirou o DVR do DESCONFIGURADO: registra a hora para a
        # medicao antiga do diagnostico nao derruba-lo de novo (_diag_da_rodada).
        status_ant_db   = (anterior["status"] if anterior else "") or ""
        grav_vivo_ok_em = (anterior["grav_vivo_ok_em"] if anterior else "") or ""
        if status_ant_db in STATUS_DESCONFIG and resultado["status"] not in STATUS_OFFLINE:
            grav_vivo_ok_em = agora

        status = resultado["status"]
        status_offline = status in STATUS_OFFLINE
        if status_offline:
            offline_desde = (anterior["offline_desde"] if anterior and anterior["offline_desde"]
                             else agora)
        else:
            offline_desde = ""

        status_hd_erro = "ERRO DE HD" in status
        if status_hd_erro:
            hd_erro_desde = (anterior["hd_erro_desde"] if anterior and anterior["hd_erro_desde"]
                             else agora)
        else:
            hd_erro_desde = ""

        con.execute(
            """
            INSERT INTO dvr_monitor
                (dvr_id, codigo, status, detalhe_hd, detalhe_datetime,
                 senha_ok, verificado_em, offline_desde, detalhe_grav, grav_falhas,
                 hd_erro_desde, grav_vivo_ok_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dvr_id) DO UPDATE SET
                status=excluded.status, detalhe_hd=excluded.detalhe_hd,
                detalhe_datetime=excluded.detalhe_datetime,
                senha_ok=excluded.senha_ok, verificado_em=excluded.verificado_em,
                offline_desde=excluded.offline_desde, detalhe_grav=excluded.detalhe_grav,
                grav_falhas=excluded.grav_falhas,
                hd_erro_desde=excluded.hd_erro_desde,
                grav_vivo_ok_em=excluded.grav_vivo_ok_em
            """,
            (dvr_id, resultado.get("codigo", ""), status,
             resultado.get("detalhe_hd", ""), resultado.get("detalhe_datetime", ""),
             resultado.get("senha_ok", ""), agora, offline_desde,
             resultado.get("detalhe_grav", ""), grav_falhas_novo, hd_erro_desde,
             grav_vivo_ok_em),
        )

        if status == "ONLINE":
            con.execute("UPDATE dvrs SET ultimo_sucesso_em = ? WHERE id = ?", (agora, dvr_id))

        if proprio:
            con.commit()

        # dvr_offline_relacao
        if status_offline and offline_desde:
            try:
                desde_dt   = datetime.strptime(offline_desde, "%Y-%m-%d %H:%M:%S")
                horas_off  = (datetime.now() - desde_dt).total_seconds() / 3600
                if horas_off >= 24:
                    dvr_row = con.execute(
                        "SELECT nome_local, bairro, zona, ip FROM dvrs WHERE id = ?", (dvr_id,)
                    ).fetchone()
                    if dvr_row:
                        # Verifica se já existe episódio aberto (fechado=0).
                        # Se não existe ou estava fechado → novo episódio → conta no ranking.
                        existente = con.execute(
                            "SELECT fechado FROM dvr_offline_relacao WHERE dvr_id = ?", (dvr_id,)
                        ).fetchone()
                        novo_episodio = existente is None or existente["fechado"] != 0

                        con.execute(
                            """
                            INSERT INTO dvr_offline_relacao
                                (dvr_id, codigo, nome_local, bairro, zona, ip,
                                 offline_desde, fechado)
                            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                            ON CONFLICT(dvr_id) DO UPDATE SET
                                offline_desde = CASE
                                    WHEN fechado != 0
                                         OR excluded.offline_desde < offline_desde
                                         OR offline_desde = ''
                                    THEN excluded.offline_desde
                                    ELSE offline_desde
                                END,
                                -- episodio NOVO (linha estava fechada): nao herda
                                -- observacao/falha do anterior (4291: "SEM ENERGIA"
                                -- de setembro numa queda de novembro)
                                observacao     = CASE WHEN fechado != 0 THEN '' ELSE observacao END,
                                tipo_falha     = CASE WHEN fechado != 0 THEN '' ELSE tipo_falha END,
                                falha_grupo_id = CASE WHEN fechado != 0 THEN NULL ELSE falha_grupo_id END,
                                fechado_em     = CASE WHEN fechado != 0 THEN NULL ELSE fechado_em END,
                                fechado = 0
                            """,
                            (dvr_id, resultado.get("codigo", ""),
                             dvr_row["nome_local"] or "", dvr_row["bairro"] or "",
                             dvr_row["zona"] or "", dvr_row["ip"] or "", offline_desde),
                        )

                        # Conta no ranking na primeira vez que atinge ≥24h (entrada na lista)
                        if novo_episodio:
                            _incrementar_ranking(con, dvr_id, "offline_count", agora)
                            logger.info("Monitor: offline_count +1 dvr_id=%s (%.0fh)", dvr_id, horas_off)
            except Exception as e:
                logger.warning("Monitor: falha relacao offline dvr_id=%s: %s", dvr_id, e)
        elif not status_offline:
            try:
                con.execute(
                    "UPDATE dvr_offline_relacao SET fechado = 2 WHERE dvr_id = ? AND fechado = 0",
                    (dvr_id,)
                )
            except Exception as e:
                logger.warning("Monitor: falha fechado=2 dvr_id=%s: %s", dvr_id, e)

            # ── ranking desconfigurado: transição DESCONFIGURADO → online ─────
            # So episodio confirmado (2+ rodadas seguidas): 1 rodada so = medicao
            # velha do diagnostico desmentida pela checagem ao vivo.
            try:
                status_ant = anterior["status"] if anterior else ""
                ciclos_ant = int(anterior["grav_falhas"] or 0) if anterior else 0
                if status_ant in STATUS_DESCONFIG and ciclos_ant >= DESCONFIG_CICLOS_CONFIRMA:
                    _incrementar_ranking(con, dvr_id, "desconfigurado_count", agora)
                    logger.info("Monitor: desconfigurado resolvido dvr_id=%s", dvr_id)
            except Exception as e:
                logger.warning("Monitor: falha desconfig_count dvr_id=%s: %s", dvr_id, e)

        # ── ranking: verificação de data/hora quando ONLINE ──────────────────
        if not status_offline:
            try:
                _verificar_e_contar_data_hora(con, dvr_id, resultado, agora)
            except Exception as e:
                logger.warning("Monitor: falha data_hora dvr_id=%s: %s", dvr_id, e)

        if proprio:
            con.commit()
            con.close()
        else:
            con.execute("RELEASE resultado")
        return True
    except Exception as e:
        logger.warning("Monitor: falha ao salvar dvr_id=%s: %s", resultado.get("dvr_id"), e)
        if not proprio:
            try:
                con.execute("ROLLBACK TO resultado")
                con.execute("RELEASE resultado")
            except Exception:
                pass
        elif con is not None:
            try:
                con.close()
            except Exception:
                pass
        return False


MONITOR_LOTE = 25   # resultados por transacao na rodada


def _salvar_lote_monitor(resultados: list):
    """Uma conexao e uma transacao para N resultados (antes: 1 conexao + 2 commits
    por DVR, 78 'database is locked' em 24/09). Se o lote falhar no commit, cai
    para a gravacao individual."""
    if not resultados:
        return
    falhos = list(resultados)
    try:
        con = conectar(timeout=30)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=15000")
        con.row_factory = sqlite3.Row
        try:
            # IMMEDIATE: pega a trava de escrita ja no inicio (espera o
            # busy_timeout se outra thread estiver gravando). Com BEGIN comum o
            # lote lia primeiro; se o diagnostico gravasse nesse meio-tempo, a
            # 1a escrita falhava NA HORA ("database is locked", sem esperar) e
            # os 25 resultados do lote se perdiam.
            con.execute("BEGIN IMMEDIATE")
            falhos = [res for res in resultados
                      if not _salvar_resultado_monitor(res, con=con)]
            con.commit()
        finally:
            con.close()
    except Exception as e:
        logger.warning("Monitor: lote de %d falhou (%s) — gravando individualmente",
                       len(resultados), e)
        falhos = list(resultados)
    # rede de seguranca: o que nao entrou no lote e gravado um a um
    if falhos and len(falhos) < len(resultados):
        logger.info("Monitor: regravando %d resultado(s) fora do lote", len(falhos))
    for res in falhos:
        _salvar_resultado_monitor(res)


# ---------------------------------------------------------------------------
# Detecção de falhas coletivas (dvr_falha_grupo)
# ---------------------------------------------------------------------------
# Limiar: >= FALHA_GRUPO_MIN_DVRS DVRs no grupo E >= FALHA_GRUPO_PCT_LIMIAR % offline
# para abrir um evento. Tipos: ZONA | CLIENTE | GERAL
FALHA_GRUPO_PCT_LIMIAR = 0.40   # 40 % dos DVRs do grupo offline → falha coletiva
FALHA_GRUPO_MIN_DVRS   = 3      # grupos menores são ignorados (evita falso positivo)
# Histerese: evento aberto so fecha abaixo deste %. Com um limiar so, 1 DVR
# oscilando abria/fechava a falha (48% dos eventos duravam < 30 min; SUL 4x em 10/11).
FALHA_GRUPO_PCT_FECHAR = 0.30


def _acao_falha_grupo(pct: float, ativo: bool):
    """-> 'abrir' | 'manter' | 'fechar' | None (nada a fazer)."""
    if ativo:
        return "manter" if pct >= FALHA_GRUPO_PCT_FECHAR else "fechar"
    return "abrir" if pct >= FALHA_GRUPO_PCT_LIMIAR else None

# Status que indicam falha de alcance (não são falhas isoladas de hardware)
_STATUS_FALHA = {"OFFLINE", "PING ALTO"}


def _eh_falha_alcance(status) -> bool:
    # Inclui os combinados (ERRO DE HD+OFFLINE): o DVR tambem esta fora do ar.
    s = (status or "").upper()
    return s in _STATUS_FALHA or s.endswith("+OFFLINE")


def _detectar_falhas_grupo():
    """
    Executada ao final de cada rodada do monitor.

    Lógica:
      1. Carrega todos os DVRs ativos com seus status atuais, zona e cliente.
      2. Para cada agrupamento (ZONA / CLIENTE / GERAL), calcula pct offline.
      3. Se pct >= limiar E grupo tem >= min_dvrs:
           - Abre evento em dvr_falha_grupo se não houver um ativo.
           - Atualiza pct_afetado se já existir (pode variar entre rodadas).
           - Vincula falha_grupo_id nos registros de dvr_offline_relacao dos DVRs afetados.
      4. Fecha (ativo=0) eventos que não se sustentam mais (pct caiu abaixo do limiar).
    """
    try:
        con = conectar(timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # ── 1. Estado atual ─────────────────────────────────────────────────
        rows = con.execute("""
            SELECT d.id, d.zona, d.cliente, m.status
            FROM   dvrs d
            JOIN   dvr_monitor m ON m.dvr_id = d.id
            WHERE  d.ativo = 1
        """).fetchall()

        if not rows:
            con.close()
            return

        # ── 2. Calcular pct por agrupamento ──────────────────────────────────
        def _pct(grupo_rows):
            total = len(grupo_rows)
            falhos = sum(1 for r in grupo_rows if _eh_falha_alcance(r[3]))
            return falhos, total, (falhos / total if total else 0.0)

        # Campos de agrupamento: unidades.agrupar_falha_por (hermes.toml)
        # (so zona e cliente: o CHECK da tabela dvr_falha_grupo aceita esses tipos)
        _col = {"zona": 1, "cliente": 2}
        grupos = []  # (tipo, nome, dvr_ids_afetados, dvrs_falhos, dvrs_total, pct)
        for campo in _hc.cfg("unidades.agrupar_falha_por") or []:
            campo = str(campo).strip().lower()
            if campo not in _col:
                continue
            por_valor = {}
            for r in rows:
                v = (r[_col[campo]] or "").strip() or "SEM " + campo.upper()
                por_valor.setdefault(v, []).append(r)
            for nome, g_rows in por_valor.items():
                falhos, total, pct = _pct(g_rows)
                ids = [r[0] for r in g_rows if _eh_falha_alcance(r[3])]
                grupos.append((campo.upper(), nome, ids, falhos, total, pct))

        # GERAL
        falhos_g, total_g, pct_g = _pct(rows)
        ids_g = [r[0] for r in rows if _eh_falha_alcance(r[3])]
        grupos.append(("GERAL", str(_hc.cfg("unidades.nome_rede", "Rede")), ids_g,
                       falhos_g, total_g, pct_g))

        # ── 3. Abrir / atualizar / fechar eventos ────────────────────────────
        for tipo, nome, ids_afetados, falhos, total, pct in grupos:
            if total < FALHA_GRUPO_MIN_DVRS:
                continue

            evento = con.execute("""
                SELECT id FROM dvr_falha_grupo
                WHERE  tipo = ? AND grupo = ? AND ativo = 1
                LIMIT 1
            """, (tipo, nome)).fetchone()

            acao = _acao_falha_grupo(pct, ativo=evento is not None)
            if acao in ("abrir", "manter"):
                if evento is None:
                    # Abrir novo evento
                    cur = con.execute("""
                        INSERT INTO dvr_falha_grupo
                            (tipo, grupo, pct_afetado, dvrs_afetados, dvrs_total_grupo,
                             dt_inicio, ativo)
                        VALUES (?, ?, ?, ?, ?, ?, 1)
                    """, (tipo, nome, round(pct * 100, 1), falhos, total, agora))
                    evento_id = cur.lastrowid
                    logger.warning(
                        "Monitor: falha de grupo ABERTA — tipo=%s grupo='%s' afetados=%d/%d (%.0f%%)",
                        tipo, nome, falhos, total, pct * 100
                    )
                else:
                    evento_id = evento[0]
                    # Atualizar contadores (pct pode variar a cada rodada)
                    con.execute("""
                        UPDATE dvr_falha_grupo
                        SET    pct_afetado = ?, dvrs_afetados = ?, dvrs_total_grupo = ?
                        WHERE  id = ?
                    """, (round(pct * 100, 1), falhos, total, evento_id))

                # Vincular falha_grupo_id nos registros offline ativos dos DVRs afetados
                if ids_afetados:
                    placeholders = ",".join("?" * len(ids_afetados))
                    con.execute(f"""
                        UPDATE dvr_offline_relacao
                        SET    falha_grupo_id = ?
                        WHERE  dvr_id IN ({placeholders})
                          AND  fechado = 0
                          AND  (falha_grupo_id IS NULL OR falha_grupo_id != ?)
                    """, [evento_id] + ids_afetados + [evento_id])

            else:
                # Fechar evento ativo se pct caiu abaixo de FALHA_GRUPO_PCT_FECHAR
                if evento is not None:
                    evento_id = evento[0]
                    dt_inicio_row = con.execute(
                        "SELECT dt_inicio FROM dvr_falha_grupo WHERE id = ?", (evento_id,)
                    ).fetchone()
                    duracao = None
                    if dt_inicio_row:
                        try:
                            dt_i = datetime.strptime(dt_inicio_row[0], "%Y-%m-%d %H:%M:%S")
                            duracao = round((datetime.now() - dt_i).total_seconds() / 3600, 2)
                        except Exception:
                            pass
                    con.execute("""
                        UPDATE dvr_falha_grupo
                        SET    ativo = 0, dt_fim = ?, duracao_horas = ?
                        WHERE  id = ?
                    """, (agora, duracao, evento_id))
                    logger.info(
                        "Monitor: falha de grupo FECHADA -- tipo=%s grupo='%s' duracao=%.1fh",
                        tipo, nome, duracao or 0
                    )

        con.commit()
        con.close()

    except Exception as e:
        logger.warning("Monitor: falha ao detectar falhas de grupo: %s", e)


# ---------------------------------------------------------------------------
# Snapshot histórico (dvr_monitor_hist)
# ---------------------------------------------------------------------------

def _salvar_snapshot_hist():
    """
    Conta DVRs por status e insere uma linha em dvr_monitor_hist.
    Chamado ao final de cada rodada do monitor.
    """
    try:
        con = conectar(timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = con.execute("SELECT m.status FROM dvr_monitor m "
                           "JOIN dvrs d ON d.id = m.dvr_id AND d.ativo = 1").fetchall()
        contagens = {"online":0,"offline":0,"ping_alto":0,"erro_hd":0,"desconfigurado":0,"outros":0}
        for (s,) in rows:
            s = (s or "").upper()
            if s == "ONLINE":                    contagens["online"] += 1
            elif s == "OFFLINE":                 contagens["offline"] += 1
            elif s == "PING ALTO":               contagens["ping_alto"] += 1
            elif "ERRO DE HD" in s:              contagens["erro_hd"] += 1
            elif "DESCONFIGURADO" in s:          contagens["desconfigurado"] += 1
            else:                                contagens["outros"] += 1
        con.execute("""
            INSERT INTO dvr_monitor_hist
                (snapshot_em, online, offline, ping_alto, erro_hd, desconfigurado, outros)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (agora,
              contagens["online"], contagens["offline"], contagens["ping_alto"],
              contagens["erro_hd"], contagens["desconfigurado"], contagens["outros"]))
        con.execute("DELETE FROM dvr_monitor_hist WHERE snapshot_em < datetime('now', '-7 days')")
        con.commit()
        con.close()
        logger.info(
            "Monitor: snapshot salvo -- online=%d offline=%d ping=%d desconf=%d erro_hd=%d",
            contagens["online"], contagens["offline"], contagens["ping_alto"],
            contagens["desconfigurado"], contagens["erro_hd"]
        )
    except Exception as e:
        logger.warning("Monitor: falha ao salvar snapshot hist: %s", e)


# ---------------------------------------------------------------------------
# Rodada principal
# ---------------------------------------------------------------------------

# Backoff para OFFLINE (sem resposta nenhuma): offline ha < 1 h -> toda rodada;
# < 24 h -> no maximo a cada 30 min; depois -> a cada 60 min. Na medicao de
# 24/09, 103 dos 115 offline estavam assim ha mais de 3 dias (~18 s de worker cada).
BACKOFF_OFFLINE = ((1, 0), (24, 30), (None, 60))   # (ate X horas offline, intervalo min)


def _pular_por_backoff(status, offline_desde, verificado_em, agora) -> bool:
    s = (status or "").upper()
    if not (s == "OFFLINE" or s.endswith("+OFFLINE")):
        return False
    try:
        fmt = "%Y-%m-%d %H:%M:%S"
        horas_off = (agora - datetime.strptime(str(offline_desde)[:19], fmt)).total_seconds() / 3600
        min_desde = (agora - datetime.strptime(str(verificado_em)[:19], fmt)).total_seconds() / 60
    except Exception:
        return False
    for limite_h, intervalo_min in BACKOFF_OFFLINE:
        if limite_h is None or horas_off < limite_h:
            return min_desde < intervalo_min
    return False


def _rodar_monitoramento():
    global _monitor_status
    with _monitor_lock:
        if _monitor_status["em_andamento"]:
            logger.info("Monitor: rodada ja em andamento, pulando.")
            return
        _monitor_status["em_andamento"] = True

    logger.info("Monitor: iniciando rodada...")
    inicio = datetime.now()
    try:
        con  = conectar(timeout=10)
        con.row_factory = sqlite3.Row
        todos = con.execute(
            "SELECT d.id, d.codigo, d.ip, d.rtsp_port, "
            "       m.dvr_id AS m_id, m.status, m.offline_desde, m.verificado_em, "
            "       m.hd_erro_desde, m.grav_vivo_ok_em, "
            "       ds.dvr_id AS ds_id, ds.verificado_em AS ds_em, "
            "       ds.canais_desconfig, ds.canais_intermitentes "
            "FROM dvrs d LEFT JOIN dvr_monitor m ON m.dvr_id = d.id "
            "LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id "
            "WHERE d.ativo = 1 ORDER BY d.id"
        ).fetchall()
        con.close()

        agora_bk = datetime.now()
        dvrs = [r for r in todos
                if not _pular_por_backoff(r["status"], r["offline_desde"],
                                          r["verificado_em"], agora_bk)]
        if len(dvrs) < len(todos):
            logger.info("Monitor: %d DVRs offline em backoff nesta rodada",
                        len(todos) - len(dvrs))

        total = len(dvrs)
        _monitor_status.update({"total": total, "progresso": 0,
                                 "ultima_rodada": inicio.strftime("%d/%m/%Y %H:%M:%S")})

        def checar(row):
            # estado anterior e gravacao do diagnostico vem da query da rodada
            # (antes: 2 conexoes ao banco por DVR dentro do worker)
            anterior = ((row["offline_desde"], row["status"], row["hd_erro_desde"])
                        if row["m_id"] is not None else None)
            diag = (_diag_da_rodada(row["ds_em"], row["canais_desconfig"],
                                    row["canais_intermitentes"], row["grav_vivo_ok_em"])
                    if row["ds_id"] is not None else None)
            return _checar_dvr_completo(row["id"], row["codigo"],
                                        row["ip"], int(row["rtsp_port"] or 554),
                                        anterior=anterior, diag=diag)

        with ThreadPoolExecutor(max_workers=MONITOR_WORKERS) as pool:
            futuros = {pool.submit(checar, dvr): dvr for dvr in dvrs}
            done = 0
            lote = []
            for fut in as_completed(futuros):
                try:
                    lote.append(fut.result())
                except Exception as e:
                    logger.warning("Monitor: erro ao checar DVR: %s", e)
                if len(lote) >= MONITOR_LOTE:
                    _salvar_lote_monitor(lote)
                    lote = []
                done += 1
                _monitor_status["progresso"] = done
            _salvar_lote_monitor(lote)

        duracao = (datetime.now() - inicio).total_seconds()
        logger.info("Monitor: rodada concluida -- %d DVRs em %.1fs", total, duracao)

        _salvar_snapshot_hist()
        _detectar_falhas_grupo()
    except Exception as e:
        logger.exception("Monitor: erro na rodada: %s", e)
    finally:
        _monitor_status["em_andamento"] = False


def _loop_monitoramento():
    _time.sleep(30)
    while True:
        t0 = _time.monotonic()
        try:
            _rodar_monitoramento()
        except Exception as e:
            logger.exception("Monitor: erro no loop: %s", e)
        # MONITOR_INTERVALO e o intervalo ENTRE INICIOS de rodada: desconta a
        # duracao (antes dormia 15 min depois de uma rodada de ~27 min).
        espera = max(60, MONITOR_INTERVALO - (_time.monotonic() - t0))
        proxima = (datetime.now() + timedelta(seconds=espera)).strftime("%d/%m/%Y %H:%M:%S")
        _monitor_status["proxima_rodada"] = proxima
        _time.sleep(espera)


def iniciar_thread_monitor():
    global _monitor_thread, _monitor_rodando
    if _monitor_rodando:
        return
    _monitor_rodando = True
    t = threading.Thread(target=_loop_monitoramento, name="dvr-monitor", daemon=True)
    _monitor_thread = t
    t.start()
    logger.info("Monitor: thread iniciada.")


def _watchdog_monitor():
    global _monitor_rodando
    _time.sleep(60)
    while True:
        _time.sleep(120)
        try:
            if _monitor_thread and not _monitor_thread.is_alive():
                logger.warning("Monitor: thread morreu, reiniciando...")
                # Libera a trava de instancia unica — sem isso
                # iniciar_thread_monitor() retorna sem fazer nada.
                _monitor_rodando = False
                iniciar_thread_monitor()
        except Exception:
            logger.exception("Monitor: watchdog falhou ao reiniciar a thread")


def iniciar_watchdog():
    t = threading.Thread(target=_watchdog_monitor, name="dvr-watchdog", daemon=True)
    t.start()
    logger.info("Monitor: watchdog iniciado.")
