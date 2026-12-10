# -*- coding: utf-8 -*-
"""
retencao_auto.py

Thread dvr-retencao-auto: mede uma vez por dia, as 12h, quantos DIAS DE
GRAVACAO cada equipamento ainda tem em disco, e classifica a disponibilidade:

  > 30 dias  CONFORME     20 a 30  REGULAR
  10 a 20    ALERTA       ate 10   CRITICO
  EM_FORMACAO  HD trocado/formatado que ainda esta acumulando
  SEM_DADOS    nao foi possivel medir (HD em erro, sem API, timeout)
  N/A          speed dome / camera IP (sem armazenamento local)

Por que thread propria e nao dentro do diagnostico de 2h:
  - a medida muda de forma lenta (um dia inteiro), nao precisa de 12 leituras/dia;
  - unidade com internet ruim gasta segundos por canal e nao pode atrasar o
    diagnostico, que alimenta o painel de status.

O uso do HD vem de dvr_diagnostico_struct (coletado pelo diagnostico, no maximo
2h de atraso) — sem ele nao se distingue retencao curta de HD que ainda esta
enchendo. Se estiver ausente, e lido na hora.

Escreve em:
  dvr_diagnostico_struct  colunas dias_gravacao*, gravacao_*
  dvr_retencao_hist       1 linha por DVR por dia (tendencia)

Uso: importar em app/__init__.py e chamar iniciar_thread_retencao().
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
from dvr_core.config import PORTA_HTTP_PADRAO, SERIE_ISAPI, SERIE_RPC2

RET_HORA, RET_MINUTO = _hc.hora_minuto("rotinas.retencao.horario", "12:00")   # hora local
RET_PORTA_HTTP    = PORTA_HTTP_PADRAO
RET_WORKERS       = int(_hc.cfg("rotinas.retencao.workers"))
RET_HIST_DIAS     = 180      # historico mantido

# Rodadas de retentativa. Sondagem ao vivo do JFL 1005: quatro execucoes
# seguidas, tres com ReadTimeout e a quarta devolvendo 69 dias — o link e
# intermitente, nao o equipamento. Cada rodada extra reprocessa SOMENTE os
# que falharam por timeout, com orcamento maior e uma pausa antes, para dar
# tempo do link acalmar. 404, falha de autenticacao e offline nao retentam.
RET_ORCAMENTOS = (30, 45, 60)   # segundos por equipamento em cada rodada
RET_PAUSAS     = (0, 120, 300)  # segundos de espera ANTES de cada rodada
RET_TENTATIVAS = len(RET_ORCAMENTOS)

RET_ORCAMENTO_SEG = RET_ORCAMENTOS[0]   # compatibilidade / log

# Familias com API de busca de gravacao. INPEX/ONVIF fica fora.
RET_TIPOS_SUPORTADOS = SERIE_ISAPI + SERIE_RPC2

# Marcas no status do monitor que tiram o equipamento da rodada. Casadas por
# SUBSTRING porque o status vem combinado ("ERRO DE HD+DESCONFIGURADO").
#
# ERRO DE HD entra aqui: sem disco saudavel nao existe retencao para medir, a
# busca so gastaria o orcamento para devolver SEM_DADOS. O DVR volta sozinho a
# rodada quando o diagnostico limpar o status.
# ERRO_JSON = cadastro inconsistente; carregar_dvr falharia de todo jeito.
# DESCONFIGURADO NAO entra: medir e justamente o que mostra que nao ha gravacao.
STATUS_MARCAS_PULAR = ("OFFLINE", "PING ALTO", "ERRO DE HD", "ERRO_JSON")

# hd_status conclusivamente ruim (de dvr_diagnostico_struct). '' significa
# "nao lido", nao "com defeito" — esse continua na rodada.
HD_MARCAS_PULAR = ("ERRO", "ERROR", "FAIL", "UNFORMAT", "ABNORMAL",
                   "NOTEXIST", "NOT EXIST", "NAO DETECTADO", "SMART")


def _pular(mon_status, hd_status, sem_arm=False):
    """(pular, motivo) — por que o equipamento fica fora da rodada."""
    st = str(mon_status or "").strip().upper()
    if not st:
        return True, "sem status de monitor"
    for marca in STATUS_MARCAS_PULAR:
        if marca in st:
            return True, f"status {mon_status}"
    # Speed dome nao tem HD: hd_status ruim ali nao significa nada.
    if not sem_arm:
        hs = str(hd_status or "").strip().upper()
        if hs and any(m in hs for m in HD_MARCAS_PULAR):
            return True, f"HD em erro ({hd_status})"
    return False, ""

_ret_thread = None
_ret_lock   = threading.Lock()
_ret_status = {
    "ultima_rodada":  None,
    "proxima_rodada": None,
    "em_andamento":   False,
    "progresso":      0,
    "total":          0,
    "medidos":        0,
    "ultimo_erro":    None,
    "resumo":         {},
    "tentativa":      1,
    "pendentes":      0,
}

_dvr_tools_mod = None


# ---------------------------------------------------------------------------
# Loader dvr_tools (mesmo padrao do serial_auto)
# ---------------------------------------------------------------------------

def _get_mod():
    global _dvr_tools_mod
    if _dvr_tools_mod is not None:
        return _dvr_tools_mod
    try:
        from .monitor import _get_dvr_tools
        _dvr_tools_mod = _get_dvr_tools()
    except Exception as e:
        logger.warning("Retencao: falha ao importar _get_dvr_tools: %s", e)
        _dvr_tools_mod = _carregar_dvr_tools_direto()
    return _dvr_tools_mod


def _carregar_dvr_tools_direto():
    # Sem loader proprio: uma segunda copia do dvr_tools teria travas e cache
    # separados do monitor. Se o import do monitor falhou, nao ha o que fazer.
    logger.error("Retencao: dvr_tools indisponivel (import via monitor falhou)")
    return None


def _conn():
    con = conectar(timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=8000")
    return con


# ---------------------------------------------------------------------------
# Coleta de um equipamento
# ---------------------------------------------------------------------------

def _coletar(dvr_id, codigo, hd_uso_pct, hd_status, sem_arm,
             orcamento=None) -> dict:
    """
    Mede um equipamento. Nunca levanta excecao — devolve sempre um dict
    pronto para gravar, com gravacao_classe vazia quando nada foi concluido
    (o upsert preserva o ultimo valor bom nesse caso).
    """
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out = {
        "dvr_id": dvr_id, "codigo": codigo,
        "dias_gravacao": -1, "dias_gravacao_min": -1, "dias_gravacao_efetivo": -1,
        "gravacao_classe": "", "gravacao_projetado": 0, "gravacao_aprox": 0,
        "gravacao_desde": "", "gravacao_motivo": "", "gravacao_verificado_em": agora,
        "hd_uso_pct": hd_uso_pct or 0.0, "segundos": 0.0,
        "canais_sem_gravacao": "", "retentavel": False, "tentativas": 0,
        "relogio_diff_seg": 0, "descartados": 0,
    }

    mod = _get_mod()
    if mod is None:
        out["gravacao_motivo"] = "dvr_tools indisponivel"
        return out

    # speed dome / camera IP: nada a medir, mas a conclusao e valida (N/A).
    if sem_arm:
        cls = mod.classificar_retencao(None, sem_armazenamento=True)
        out["gravacao_classe"] = cls["classe"]
        out["gravacao_motivo"] = cls["motivo"]
        return out

    # Silencia os prints do dvr_tools nesta thread.
    import io as _io
    try:
        mod._set_thread_stdout(_io.StringIO())
    except Exception:
        pass

    try:
        dvr = mod.carregar_dvr(codigo)
        if not dvr:
            out["gravacao_motivo"] = "codigo nao encontrado no saida_bot.json"
            return out

        porta  = mod.porta_http_dvr(dvr, RET_PORTA_HTTP)
        acesso = mod._pre_verificar_acesso(dvr, porta)
        if acesso["status"] != "ok":
            out["gravacao_motivo"] = f"{acesso['status']}: {acesso.get('motivo','')}"[:120]
            # offline / senha errada nao mudam em minutos: o monitor cuida disso.
            return out

        auth_obj   = acesso.get("auth_obj")
        session_id = acesso.get("session_id")
        ip         = dvr["ip"]
        tipo       = dvr["tipo"]

        # HD: usa o do diagnostico; se nao houver, le agora.
        uso = float(hd_uso_pct) if hd_uso_pct else 0.0
        st  = hd_status or ""
        if uso <= 0:
            hd  = mod._hd_uso_dados(ip, porta, tipo, auth_obj, session_id)
            uso = hd.get("uso_pct") or 0.0
            st  = hd.get("status", "") or st
        out["hd_uso_pct"] = uso

        ret = mod._retencao_dados(
            ip, porta, tipo, dvr["canais"], auth_obj, session_id,
            hd_uso_pct=(uso or None), hd_status=st,
            orcamento_seg=orcamento or RET_ORCAMENTOS[0],
        )

        out["dias_gravacao"]         = -1 if ret["dias"] is None else int(ret["dias"])
        out["dias_gravacao_min"]     = -1 if ret["dias_min"] is None else int(ret["dias_min"])
        out["dias_gravacao_efetivo"] = -1 if ret["dias_efetivo"] is None else int(ret["dias_efetivo"])
        out["gravacao_classe"]       = ret["classe"]
        out["gravacao_projetado"]    = 1 if ret["projetado"] else 0
        out["gravacao_aprox"]        = 1 if ret["aprox"] else 0
        out["gravacao_desde"]        = ret["desde"] or ""
        out["gravacao_motivo"]       = (ret["motivo"] or "")[:200]
        out["segundos"]              = ret.get("segundos", 0.0)
        out["canais_sem_gravacao"]   = ",".join(str(c) for c in ret.get("canais_sem_gravacao", []))
        out["retentavel"]            = bool(ret.get("retentavel"))
        out["relogio_diff_seg"]      = int(ret.get("relogio_diff_seg") or 0)
        out["descartados"]           = int(ret.get("descartados") or 0)

        if ret.get("erro"):
            logger.debug("Retencao: %s avisos — %s", codigo, ret["erro"])
        return out

    except Exception:
        out["gravacao_motivo"] = "excecao na coleta"
        out["retentavel"]      = False
        logger.warning("Retencao: excecao em %s:\n%s", codigo, _tb.format_exc())
        return out
    finally:
        try:
            # global.logout das sessoes RPC2 abertas nesta coleta
            if hasattr(mod, "_encerrar_sessoes_thread"):
                mod._encerrar_sessoes_thread()
            mod._set_thread_stdout(None)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Gravacao
# ---------------------------------------------------------------------------

def _salvar(con, res):
    """
    Grava o resultado. Coleta sem conclusao (gravacao_classe vazia) NAO apaga
    o ultimo valor bom — um dia de internet ruim nao zera o historico.
    """
    dvr_id = res["dvr_id"]
    classe = res["gravacao_classe"]

    # Equipamento que ainda nao passou pelo diagnostico nao tem linha aqui —
    # sem isso o UPDATE afetaria 0 linhas e a medicao seria perdida.
    con.execute("""
        INSERT INTO dvr_diagnostico_struct (dvr_id, codigo)
        VALUES (?, ?) ON CONFLICT(dvr_id) DO NOTHING
    """, (dvr_id, res["codigo"]))

    con.execute("""
        UPDATE dvr_diagnostico_struct SET
            dias_gravacao          = CASE WHEN ? != '' THEN ? ELSE dias_gravacao END,
            dias_gravacao_min      = CASE WHEN ? != '' THEN ? ELSE dias_gravacao_min END,
            dias_gravacao_efetivo  = CASE WHEN ? != '' THEN ? ELSE dias_gravacao_efetivo END,
            gravacao_classe        = CASE WHEN ? != '' THEN ? ELSE gravacao_classe END,
            gravacao_projetado     = CASE WHEN ? != '' THEN ? ELSE gravacao_projetado END,
            gravacao_aprox         = CASE WHEN ? != '' THEN ? ELSE gravacao_aprox END,
            gravacao_desde         = CASE WHEN ? != '' THEN ? ELSE gravacao_desde END,
            gravacao_motivo        = ?,
            gravacao_verificado_em = ?,
            -- data_hora_diff_seg existia e nunca era preenchida (-1 em todas as
            -- linhas). A leitura do relogio feita aqui a alimenta; -1 continua
            -- significando "nao medido".
            data_hora_diff_seg     = CASE WHEN ? != '' THEN ? ELSE data_hora_diff_seg END
        WHERE dvr_id = ?
    """, (
        classe, res["dias_gravacao"],
        classe, res["dias_gravacao_min"],
        classe, res["dias_gravacao_efetivo"],
        classe, classe,
        classe, res["gravacao_projetado"],
        classe, res["gravacao_aprox"],
        classe, res["gravacao_desde"],
        res["gravacao_motivo"],
        res["gravacao_verificado_em"],
        classe, res.get("relogio_diff_seg", 0),
        dvr_id,
    ))

    # Historico: so entra medicao conclusiva e com numero (N/A e SEM_DADOS fora).
    if classe and classe not in ("N/A", "SEM_DADOS") and res["dias_gravacao"] >= 0:
        con.execute("""
            INSERT INTO dvr_retencao_hist
                (dvr_id, codigo, dia, dias_gravacao, dias_gravacao_min,
                 dias_efetivo, classe, projetado, hd_uso_pct,
                 hd_capacidade_gb, registrado_em)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(dvr_id, dia) DO UPDATE SET
                dias_gravacao     = excluded.dias_gravacao,
                dias_gravacao_min = excluded.dias_gravacao_min,
                dias_efetivo      = excluded.dias_efetivo,
                classe            = excluded.classe,
                projetado         = excluded.projetado,
                hd_uso_pct        = excluded.hd_uso_pct,
                registrado_em     = excluded.registrado_em
        """, (
            dvr_id, res["codigo"], res["gravacao_verificado_em"][:10],
            res["dias_gravacao"], res["dias_gravacao_min"],
            res["dias_gravacao_efetivo"], classe, res["gravacao_projetado"],
            res["hd_uso_pct"], 0.0, res["gravacao_verificado_em"],
        ))


def _purgar_hist():
    limite = (datetime.now() - timedelta(days=RET_HIST_DIAS)).strftime("%Y-%m-%d")
    try:
        con = _conn()
        n = con.execute("DELETE FROM dvr_retencao_hist WHERE dia < ?", (limite,)).rowcount or 0
        con.commit(); con.close()
        if n:
            logger.info("Retencao: %d linha(s) de historico anteriores a %s removidas",
                        n, limite)
    except Exception as e:
        logger.warning("Retencao: falha ao purgar historico: %s", e)


# ---------------------------------------------------------------------------
# Rodada
# ---------------------------------------------------------------------------

def _executar_rodada(pendentes, orcamento, num_tentativa, total_pendentes):
    """Executa uma passada sobre `pendentes`. Devolve lista de resultados."""
    def tarefa(r):
        # Trava por DVR (compartilhada com monitor e diagnostico). Esperar a trava
        # fica FORA do orcamento do equipamento, que so comeca no _coletar.
        mod = _get_mod()
        trava = (mod.ocupar_dvr(r["codigo"], espera=60) if mod is not None
                 and hasattr(mod, "ocupar_dvr") else __import__("contextlib").nullcontext())
        with trava:
            return _coletar(
                r["id"], r["codigo"], r["hd_uso_pct"], r["hd_status"],
                (r["tipo_equipamento"] or "").strip().lower() == "speed_dome",
                orcamento=orcamento,
            )

    resultados = []
    with ThreadPoolExecutor(max_workers=RET_WORKERS) as pool:
        futuros = {pool.submit(tarefa, r): r for r in pendentes}
        done = 0
        for fut in as_completed(futuros):
            done += 1
            # Progresso global: rodada 1 domina o total; extras sao pequenas.
            if num_tentativa == 1:
                _ret_status["progresso"] = done
            try:
                res = fut.result()
                res["tentativas"] = num_tentativa
                resultados.append(res)
            except Exception as e:
                logger.warning("Retencao: excecao inesperada: %s", e)
    return resultados


def _gravar(resultados):
    """Grava um lote numa unica transacao."""
    con = _conn()
    try:
        for res in resultados:
            try:
                _salvar(con, res)
            except Exception as e:
                logger.warning("Retencao: falha ao gravar %s: %s", res["codigo"], e)
            if res["canais_sem_gravacao"]:
                logger.info("Retencao: %s canais com camera e sem gravacao: %s",
                            res["codigo"], res["canais_sem_gravacao"])
            if abs(res.get("relogio_diff_seg", 0)) > 3600:
                logger.info("Retencao: %s relogio do DVR com %.1fh de desvio",
                            res["codigo"], res["relogio_diff_seg"] / 3600)
            if res.get("descartados"):
                logger.info("Retencao: %s %d registro(s) de gravacao com data "
                            "corrompida ignorados", res["codigo"], res["descartados"])
        con.commit()
    finally:
        con.close()


def _rodar_retencao():
    with _ret_lock:
        if _ret_status["em_andamento"]:
            logger.info("Retencao: rodada anterior em andamento — pulando.")
            return
        _ret_status["em_andamento"] = True

    inicio = datetime.now()
    logger.info("Retencao: iniciando rodada em %s", inicio.strftime("%d/%m/%Y %H:%M:%S"))

    try:
        con = _conn()
        marcas = ",".join("?" for _ in RET_TIPOS_SUPORTADOS)
        rows = con.execute(f"""
            SELECT d.id, d.codigo,
                   COALESCE(d.tipo_equipamento, '')  AS tipo_equipamento,
                   COALESCE(m.status, '')            AS mon_status,
                   COALESCE(ds.hd_uso_pct, 0.0)      AS hd_uso_pct,
                   COALESCE(ds.hd_status, '')        AS hd_status
            FROM dvrs d
            LEFT JOIN dvr_monitor m            ON m.dvr_id  = d.id
            LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
            WHERE d.ativo = 1
              AND d.tipo_stream IN ({marcas})
            ORDER BY d.id
        """, RET_TIPOS_SUPORTADOS).fetchall()
        con.close()

        elegiveis, pulados = [], {}
        for r in rows:
            sem_arm = (r["tipo_equipamento"] or "").strip().lower() == "speed_dome"
            pula, motivo = _pular(r["mon_status"], r["hd_status"], sem_arm)
            if pula:
                pulados[motivo] = pulados.get(motivo, 0) + 1
            else:
                elegiveis.append(r)
        _ret_status.update({
            "total":         len(elegiveis),
            "progresso":     0,
            "medidos":       0,
            "ultima_rodada": inicio.strftime("%d/%m/%Y %H:%M:%S"),
            "ultimo_erro":   None,
            "tentativa":     1,
        })
        logger.info("Retencao: %d/%d elegiveis | fora da rodada: %s",
                    len(elegiveis), len(rows),
                    "  ".join(f"{k}={v}" for k, v in sorted(pulados.items())) or "nenhum")

        # ── Rodadas: a 1a cobre todos; as extras so os que falharam por
        #    timeout, com orcamento maior e pausa antes.
        pendentes = list(elegiveis)
        finais    = {}    # dvr_id -> ultimo resultado (a retentativa substitui)

        for t in range(1, RET_TENTATIVAS + 1):
            if not pendentes:
                break

            pausa = RET_PAUSAS[t - 1] if t - 1 < len(RET_PAUSAS) else RET_PAUSAS[-1]
            if t > 1:
                _ret_status["tentativa"] = t
                logger.info("Retencao: tentativa %d/%d — %d equipamento(s) com "
                            "falha transitoria; aguardando %ds antes de repetir",
                            t, RET_TENTATIVAS, len(pendentes), pausa)
                _time.sleep(pausa)

            orcamento  = RET_ORCAMENTOS[t - 1] if t - 1 < len(RET_ORCAMENTOS) else RET_ORCAMENTOS[-1]
            resultados = _executar_rodada(pendentes, orcamento, t, len(pendentes))
            _gravar(resultados)

            # A retentativa SUBSTITUI o resultado anterior do equipamento — a
            # contagem sai do estado final, nunca da soma das rodadas.
            for res in resultados:
                finais[res["dvr_id"]] = res

            por_id    = {r["dvr_id"]: r for r in resultados}
            pendentes = [row for row in pendentes
                         if por_id.get(row["id"], {}).get("retentavel")]

            if t < RET_TENTATIVAS and pendentes:
                logger.info("Retencao: tentativa %d concluida — %d ainda pendente(s)",
                            t, len(pendentes))

        _purgar_hist()

        # ── Contagem final: uma entrada por equipamento ─────────────────────
        resumo, medidos, lentos, recuperados = {}, 0, [], []
        relogios, corrompidos = [], []
        for res in finais.values():
            if abs(res.get("relogio_diff_seg", 0)) > 3600:
                relogios.append(res["codigo"])
            if res.get("descartados"):
                corrompidos.append(res["codigo"])
            cl = res["gravacao_classe"] or "FALHOU"
            resumo[cl] = resumo.get(cl, 0) + 1
            if res["dias_gravacao"] >= 0:
                medidos += 1
                if res.get("tentativas", 1) > 1:
                    recuperados.append(res["codigo"])
            if res["segundos"] >= RET_ORCAMENTOS[-1]:
                lentos.append(res["codigo"])

        _ret_status["medidos"]   = medidos
        _ret_status["resumo"]    = resumo
        _ret_status["pendentes"] = len(pendentes)
        _ret_status["tentativa"] = 1

        duracao = (datetime.now() - inicio).total_seconds()
        logger.info("Retencao: rodada concluida — %d elegiveis, %d medidos em %.1fs | %s",
                    len(elegiveis), medidos, duracao,
                    "  ".join(f"{k}={v}" for k, v in sorted(resumo.items())))
        if recuperados:
            logger.info("Retencao: %d equipamento(s) recuperados nas retentativas: %s",
                        len(recuperados), ", ".join(recuperados[:20]))
        if pendentes:
            logger.info("Retencao: %d equipamento(s) sem medicao apos %d tentativas: %s",
                        len(pendentes), RET_TENTATIVAS,
                        ", ".join(r["codigo"] for r in pendentes[:20]))
        if lentos:
            logger.info("Retencao: %d equipamento(s) estouraram o orcamento "
                        "(internet ruim): %s", len(lentos),
                        ", ".join(sorted(set(lentos))[:20]))
        if relogios:
            logger.info("Retencao: %d equipamento(s) com relogio desajustado "
                        "(medida compensada pelo relogio do DVR): %s",
                        len(relogios), ", ".join(relogios[:20]))
        if corrompidos:
            logger.info("Retencao: %d equipamento(s) com registro de gravacao "
                        "em data corrompida: %s",
                        len(corrompidos), ", ".join(corrompidos[:20]))

    except Exception as e:
        _ret_status["ultimo_erro"] = str(e)
        logger.exception("Retencao: erro na rodada: %s", e)
    finally:
        _ret_status["em_andamento"] = False


# ---------------------------------------------------------------------------
# Loop diario as RET_HORA:RET_MINUTO
# ---------------------------------------------------------------------------

def _segundos_ate_proxima():
    agora = datetime.now()
    alvo  = agora.replace(hour=RET_HORA, minute=RET_MINUTO, second=0, microsecond=0)
    if alvo <= agora:
        alvo += timedelta(days=1)
    return (alvo - agora).total_seconds(), alvo


def _loop_retencao():
    while True:
        espera, alvo = _segundos_ate_proxima()
        _ret_status["proxima_rodada"] = alvo.strftime("%d/%m %H:%M")
        logger.info("Retencao: proxima rodada %s (em %.1f h)",
                    alvo.strftime("%d/%m %H:%M"), espera / 3600)
        _time.sleep(espera)
        _rodar_retencao()
        _time.sleep(60)   # evita disparo duplo no mesmo minuto


def iniciar_thread_retencao():
    """Inicia a thread dvr-retencao-auto. Chamar em create_app()."""
    global _ret_thread
    if _ret_thread and _ret_thread.is_alive():
        return
    _ret_thread = threading.Thread(
        target=_loop_retencao, name="dvr-retencao-auto", daemon=True
    )
    _ret_thread.start()
    logger.info("Retencao: thread iniciada (diaria as %02d:%02d, workers=%d, "
                "orcamentos=%s, %d tentativas)",
                RET_HORA, RET_MINUTO, RET_WORKERS,
                RET_ORCAMENTOS, RET_TENTATIVAS)


def status_retencao_auto() -> dict:
    """Retorna estado atual para /api/health."""
    return {
        "thread_alive":   bool(_ret_thread and _ret_thread.is_alive()),
        "em_andamento":   _ret_status["em_andamento"],
        "ultima_rodada":  _ret_status["ultima_rodada"],
        "proxima_rodada": _ret_status["proxima_rodada"],
        "progresso":      _ret_status["progresso"],
        "total":          _ret_status["total"],
        "medidos":        _ret_status["medidos"],
        "resumo":         dict(_ret_status["resumo"]),
        "tentativa":      _ret_status["tentativa"],
        "pendentes":      _ret_status["pendentes"],
        "ultimo_erro":    _ret_status["ultimo_erro"],
    }


def forcar_rodada():
    """Dispara rodada imediata (uso em endpoint de admin ou primeira carga)."""
    threading.Thread(
        target=_rodar_retencao, name="dvr-retencao-forcado", daemon=True
    ).start()
    logger.info("Retencao: rodada forcada iniciada.")
