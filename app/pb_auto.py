# -*- coding: utf-8 -*-
"""
pb_auto.py -- thread dvr-pb-auto: uma vez por dia (PB_HORA) captura 1 frame do
SUBSTREAM de cada canal dos DVRs online e marca os canais PRETO E BRANCO
(camera presa no IR) e os com barra preta lateral. O detector e o canal_pb.py
(raiz); os limiares vem do aprendizado (instance/pb_limiares.json).

Por que diario e de dia: a noite o IR e normal e tudo sai P/B. A rodada se
recusa a rodar fora de PB_JANELA (inclusive a forcada).

Escreve em:
  dvr_canal_pb   1 linha por (dvr, canal): estado da ultima captura OK e
                 pb_desde (quando o canal ficou P/B; zera ao voltar a cor)
  instance/pb_amostras/atual/<dvr_id>_ch<N>.jpg   miniatura dos canais P/B

Canal P/B em ambiente INTERNO (sala escura: IR normal) nao conta -- nota do
modelo em ambiente_pb.py (ext_nota) + correcao manual (ambiente_manual);
regra em sql_ignorado().

Sem Flask: roda no painel ou no Hermes-Worker (HERMES_THREADS).
"""
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from urllib.parse import quote

from .database import BASE_DIR, conectar

logger = logging.getLogger("hermes")

import hermes_config as _hc
from dvr_core import marcas as _marcas
PB_HORA, PB_MINUTO = _hc.hora_minuto("rotinas.pb.horario", "10:00")
PB_JANELA = tuple(int(h) for h in _hc.cfg("rotinas.pb.janela"))   # horas com luz do dia
PB_WORKERS = int(_hc.cfg("rotinas.pb.workers"))   # DVRs em paralelo; canais em sequencia no DVR
PB_TIMEOUT_CANAL = 12          # s de ffmpeg por tentativa
PB_MINI = (480, 270)
PASTA_ATUAL = os.path.join(BASE_DIR, "instance", "pb_amostras", "atual")

# Estado P/B mais velho que isto nao aparece no painel (DVR que caiu e nao
# foi mais capturado nao deve ficar "P/B" para sempre). Contado a partir da
# ULTIMA RODADA (MAX(verificado_em)), nao de "agora": maquina desligada no fim
# de semana nao pode zerar o chip antes de haver captura nova.
PB_VALIDADE_DIAS = 2


def sql_recente(prefixo=""):
    """Condicao SQL: captura com ate PB_VALIDADE_DIAS antes da ultima rodada."""
    return ("{p}verificado_em >= datetime((SELECT MAX(verificado_em) FROM dvr_canal_pb), "
            "'-{d} days')").format(p=prefixo, d=int(PB_VALIDADE_DIAS))

# Canal P/B em AMBIENTE INTERNO (sala escura, IR normal) nao conta como
# defeito. Ordem: correcao manual > barra lateral (sempre defeito) > nota do
# modelo (ambiente_pb.py; NULL = nao avaliado -> conta).
def sql_ignorado(corte=None, prefixo=""):
    if corte is None:
        from ambiente_pb import CORTE_INTERNO as corte
    p = prefixo
    return ("(CASE WHEN {p}ambiente_manual = 'interno' THEN 1 "
            "WHEN {p}ambiente_manual = 'externo' THEN 0 WHEN {p}barra THEN 0 "
            "WHEN {p}ext_nota IS NOT NULL AND {p}ext_nota <= {c} THEN 1 ELSE 0 END)"
            ).format(p=p, c=float(corte))


# Subconsulta para LEFT JOIN: canais P/B atuais por DVR (n, nb = com barra,
# chs = lista de canais, desde = dia do P/B mais novo), SEM os internos. Usada pelo
# /api/dashboard/devices.
SQL_PB_POR_DVR = ("(SELECT dvr_id, COUNT(*) AS n, SUM(barra) AS nb, "
                  "GROUP_CONCAT(canal || CASE WHEN barra THEN '*' ELSE '' END) AS chs, "
                  "MAX(substr(COALESCE(pb_desde, verificado_em), 1, 10)) AS desde "
                  "FROM dvr_canal_pb WHERE classe = 'pb' "
                  "AND %s AND %s = 0 "
                  "GROUP BY dvr_id)" % (sql_recente(), sql_ignorado()))


def canais_pb_txt(chs):
    """'4,2*,3' -> '2 (barra), 3, 4' (ordenado)."""
    itens = []
    for c in str(chs or "").split(","):
        c = c.strip()
        if c:
            itens.append((int(c.rstrip("*")), c.endswith("*")))
    return ", ".join("%d%s" % (n, " (barra)" if b else "") for n, b in sorted(itens))


# Mesmas marcas da retencao: sem conexao nao ha frame para capturar.
STATUS_MARCAS_PULAR = ("OFFLINE", "PING ALTO", "ERRO_JSON")

_thread = None
_lock = threading.Lock()
_status = {"ultima_rodada": None, "proxima_rodada": None, "em_andamento": False,
           "progresso": 0, "total": 0, "canais": 0, "pb": 0, "barra": 0,
           "internos": 0, "dvrs_pb": 0, "ultimo_erro": None, "tipo": "completa"}


# ---------------------------------------------------------------------------
# Captura (usada tambem por ferramentas/varrer_pb.py)
# ---------------------------------------------------------------------------

def rtsp_urls(tipo, ip, porta, usuario, senha, canal):
    """SUBSTREAM. Espelha app/stream._rtsp_urls (que importa Flask)."""
    u, p = quote(usuario or "", safe=""), quote(senha or "", safe="")
    hik = "rtsp://%s:%s@%s:%s/Streaming/Channels/%d" % (u, p, ip, porta, canal * 100 + 2)
    cam = "rtsp://%s:%s@%s:%s/cam/realmonitor?channel=%d&subtype=1" % (u, p, ip, porta, canal)
    h26 = "rtsp://%s:%s@%s:%s/h264/ch%02d/sub/av_stream" % (u, p, ip, porta, canal)
    unv = "rtsp://%s:%s@%s:%s/unicast/c%d/s1/live" % (u, p, ip, porta, canal)
    tipo = _marcas.perfil_rtsp((tipo or _marcas.PADRAO).lower())
    return {"hikvision": [hik], "intelbras": [cam, h26, hik], "jfl": [h26, cam, hik],
            "inpex": [unv]}.get(tipo, [cam, hik, h26, unv])


def capturar_frame(ffmpeg, url, destino, timeout_s=PB_TIMEOUT_CANAL):
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
           "-i", url, "-frames:v", "1", "-q:v", "3", "-y", destino]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              timeout=timeout_s,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "erro_ffmpeg"
    if proc.returncode == 0 and os.path.isfile(destino) and os.path.getsize(destino) > 0:
        return "ok"
    err = (proc.stderr or b"").decode("utf-8", "replace").lower()
    if "401" in err or "unauthorized" in err:
        return "auth"
    if "404" in err or "not found" in err:
        return "404"
    return "falha"


def varrer_dvr(dvr, ffmpeg, lim, ao_capturar=None, canais=None):
    """dvr: saida de dvr_tools.carregar_dvr(). Para cada canal (todos, ou so a
    lista `canais`) captura 1 frame
    e avalia; ao_capturar(canal, PIL.Image, metricas) e chamado com a imagem
    ainda aberta (para gravar miniatura). Devolve lista de dicts por canal com
    'captura' ('ok' | motivo) e, se ok, as metricas do canal_pb + 'resolucao'.
    Para no 1o canal se todas as senhas derem 401."""
    import canal_pb
    from PIL import Image
    tmp = tempfile.mkdtemp(prefix="hermes_pb_")
    linhas = []
    senhas = list(dvr["fila_senhas"])[:3]
    url_boa = None                      # indice do padrao de URL que funcionou
    try:
        lista = list(canais) if canais else range(1, max(1, min(int(dvr["canais"]), 64)) + 1)
        primeiro = lista[0] if lista else 1
        for canal in lista:
            destino = os.path.join(tmp, "ch%d.jpg" % canal)
            motivo = "falha"
            for senha in list(senhas):
                urls = rtsp_urls(dvr["tipo"], dvr["ip"], dvr["rtsp_port"],
                                 dvr["usuario"], senha, canal)
                ordem = list(range(len(urls)))
                if url_boa is not None:
                    ordem.remove(url_boa)
                    ordem.insert(0, url_boa)
                for i in ordem:
                    motivo = capturar_frame(ffmpeg, urls[i], destino)
                    if motivo == "ok":
                        url_boa, senhas = i, [senha]
                        break
                    if motivo == "auth":
                        break                   # senha errada: proxima senha
                if motivo != "auth":
                    break
            linha = {"canal": canal, "captura": motivo,
                     "hora": datetime.now().strftime("%H:%M")}
            if motivo == "ok":
                try:
                    with Image.open(destino) as im:
                        im = im.convert("RGB")
                        linha["resolucao"] = "%dx%d" % im.size
                        linha.update(canal_pb.avaliar(im, lim))
                        if ao_capturar:
                            ao_capturar(canal, im, linha)
                except Exception as e:
                    linha["captura"] = "imagem_invalida: %s" % e
            linhas.append(linha)
            if motivo == "auth" and canal == primeiro:
                break
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return linhas


def miniatura(im):
    from PIL import Image
    return im.resize(PB_MINI, Image.BILINEAR)


# ---------------------------------------------------------------------------
# Banco
# ---------------------------------------------------------------------------

def garantir_tabela(db):
    """Idempotente. Chamado pelo init_db e no inicio de cada rodada (o worker
    nao roda o init_db)."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_canal_pb (
            dvr_id        INTEGER NOT NULL,
            canal         INTEGER NOT NULL,
            codigo        TEXT NOT NULL DEFAULT '',
            classe        TEXT NOT NULL DEFAULT '',
            barra         INTEGER NOT NULL DEFAULT 0,
            croma_rel     REAL DEFAULT 0,
            frac_cor      REAL DEFAULT 0,
            frac_escuro   REAL DEFAULT 0,
            barra_esq     REAL DEFAULT 0,
            resolucao     TEXT DEFAULT '',
            verificado_em TEXT NOT NULL DEFAULT '',
            pb_desde      TEXT,
            PRIMARY KEY (dvr_id, canal)
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_dvr_canal_pb_classe "
               "ON dvr_canal_pb(classe, verificado_em)")
    # 03/12: ambiente interno x externo (ambiente_pb.py) + correcao manual
    cols = {r[1] for r in db.execute("PRAGMA table_info(dvr_canal_pb)")}
    if "ext_nota" not in cols:
        db.execute("ALTER TABLE dvr_canal_pb ADD COLUMN ext_nota REAL")
    if "ambiente_manual" not in cols:
        db.execute("ALTER TABLE dvr_canal_pb ADD COLUMN ambiente_manual TEXT")


def gravar_dvr(con, dvr_id, codigo, linhas, agora):
    """Upsert das capturas OK. pb_desde: mantem se ja era P/B, senao agora;
    vira NULL quando o canal volta a cor/sem_video. Canal que falhou a
    captura fica com o estado anterior (verificado_em velho). ext_nota: a nova
    se veio, senao a anterior; ambiente_manual nunca e tocado aqui."""
    for l in linhas:
        if l.get("captura") != "ok" or "classe" not in l:
            continue
        con.execute("""
            INSERT INTO dvr_canal_pb (dvr_id, canal, codigo, classe, barra, croma_rel,
                frac_cor, frac_escuro, barra_esq, resolucao, verificado_em, pb_desde, ext_nota)
            VALUES (?,?,?,?,?,?,?,?,?,?,?, CASE WHEN ?='pb' THEN ? END, ?)
            ON CONFLICT(dvr_id, canal) DO UPDATE SET
                codigo=excluded.codigo, barra=excluded.barra,
                ext_nota=COALESCE(excluded.ext_nota, dvr_canal_pb.ext_nota),
                croma_rel=excluded.croma_rel, frac_cor=excluded.frac_cor,
                frac_escuro=excluded.frac_escuro, barra_esq=excluded.barra_esq,
                resolucao=excluded.resolucao, verificado_em=excluded.verificado_em,
                pb_desde = CASE WHEN excluded.classe <> 'pb' THEN NULL
                                WHEN dvr_canal_pb.classe = 'pb' AND dvr_canal_pb.pb_desde IS NOT NULL
                                     THEN dvr_canal_pb.pb_desde
                                ELSE excluded.verificado_em END,
                classe=excluded.classe
        """, (dvr_id, l["canal"], codigo, l["classe"], int(bool(l.get("barra"))),
              l.get("croma_rel", 0), l.get("frac_cor", 0), l.get("frac_escuro", 0),
              l.get("barra_esq", 0), l.get("resolucao", ""), agora,
              l["classe"], agora, l.get("ext_nota")))


def definir_ambiente(con, dvr_id, canal, valor):
    """Correcao manual: 'interno' | 'externo' | None (volta ao automatico)."""
    if valor not in ("interno", "externo", None):
        raise ValueError("ambiente invalido")
    cur = con.execute("UPDATE dvr_canal_pb SET ambiente_manual=? WHERE dvr_id=? AND canal=?",
                      (valor, dvr_id, canal))
    return cur.rowcount


def reavaliar_ambiente(somente_sem_nota=True):
    """Calcula ext_nota dos canais P/B a partir das miniaturas ja gravadas
    (instance/pb_amostras/atual). Para usar sem esperar a proxima rodada."""
    import ambiente_pb
    if not ambiente_pb.disponivel():
        raise RuntimeError("modelo de ambiente indisponivel: %s" % ambiente_pb.erro())
    sql = "SELECT dvr_id, canal FROM dvr_canal_pb WHERE classe='pb'"
    if somente_sem_nota:
        sql += " AND ext_nota IS NULL"
    con = conectar(timeout=10)
    try:
        garantir_tabela(con)
        con.commit()
        alvos = con.execute(sql).fetchall()
    finally:
        con.close()
    # o modelo leva ~0,2 s por imagem: calcula FORA da transacao (senao o
    # banco fica travado e o monitor/diagnostico perdem gravacoes)
    notas = []
    for dvr_id, canal in alvos:
        arq = os.path.join(PASTA_ATUAL, "%d_ch%d.jpg" % (dvr_id, canal))
        nota = ambiente_pb.nota_externo(arq) if os.path.isfile(arq) else None
        if nota is not None:
            notas.append((nota, dvr_id, canal))
    con = conectar(timeout=10)
    try:
        con.execute("PRAGMA busy_timeout=8000")
        con.executemany("UPDATE dvr_canal_pb SET ext_nota=? WHERE dvr_id=? AND canal=?", notas)
        con.commit()
    finally:
        con.close()
    return len(notas)


# ---------------------------------------------------------------------------
# Rodada
# ---------------------------------------------------------------------------

def _pular(mon_status):
    st = str(mon_status or "").upper()
    return any(m in st for m in STATUS_MARCAS_PULAR)


def _alvos_so_pb(con):
    """{(dvr_id, codigo): [canais]} dos P/B que aparecem no painel (recentes,
    sem os internos) -- a recheckagem depois da correcao em campo."""
    rows = con.execute("""
        SELECT p.dvr_id, d.codigo, p.canal FROM dvr_canal_pb p JOIN dvrs d ON d.id = p.dvr_id
        WHERE d.ativo = 1 AND p.classe = 'pb' AND %s AND %s = 0
        ORDER BY p.dvr_id, p.canal""" % (sql_recente("p."), sql_ignorado(prefixo="p."))).fetchall()
    alvos = {}
    for r in rows:
        alvos.setdefault((r[0], r[1]), []).append(int(r[2]))
    return alvos


def _rodar(so_pb=False):
    """Rodada completa (todos os canais) ou, com so_pb, so os canais hoje P/B."""
    with _lock:
        if _status["em_andamento"]:
            logger.info("P/B: rodada anterior em andamento -- pulando.")
            return
        _status["em_andamento"] = True
    inicio = datetime.now()
    try:
        if not (PB_JANELA[0] <= inicio.hour < PB_JANELA[1]):
            logger.info("P/B: %s fora da janela %dh-%dh (a noite o IR e normal) -- rodada nao feita.",
                        inicio.strftime("%H:%M"), *PB_JANELA)
            return
        ffmpeg = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or ""
        if not (ffmpeg and (os.path.isfile(ffmpeg) or shutil.which(ffmpeg))):
            raise RuntimeError("ffmpeg nao encontrado (FFMPEG_BIN)")
        import canal_pb
        import ambiente_pb
        from .monitor import _get_dvr_tools
        mod = _get_dvr_tools()
        if mod is None:
            raise RuntimeError("dvr_tools indisponivel")
        lim = canal_pb.carregar_limiares()

        con = conectar(timeout=10)
        con.row_factory = sqlite3.Row
        try:
            garantir_tabela(con); con.commit()
            rows = con.execute("""
                SELECT d.id, d.codigo, COALESCE(m.status, '') AS st
                FROM dvrs d LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
                WHERE d.ativo = 1 ORDER BY d.id""").fetchall()
            so = _alvos_so_pb(con) if so_pb else {}
        finally:
            con.close()
        alvos = [(r["id"], r["codigo"]) for r in rows if r["st"] and not _pular(r["st"])]
        canais_de = {i: chs for (i, _c), chs in so.items()}
        if so_pb:
            alvos = [(i, c) for i, c in alvos if i in canais_de]
        _status.update(ultima_rodada=inicio.strftime("%d/%m/%Y %H:%M:%S"), total=len(alvos),
                       progresso=0, canais=0, pb=0, barra=0, internos=0, dvrs_pb=0, ultimo_erro=None,
                       tipo="so_pb" if so_pb else "completa")
        logger.info("P/B: iniciando %s -- %d DVR(s) (de %d %s), limiares %s",
                    "recheckagem SO DOS P/B" if so_pb else "rodada", len(alvos),
                    len(canais_de) if so_pb else len(rows), "com P/B" if so_pb else "ativos",
                    "aprendidos" if os.path.isfile(canal_pb.ARQ_LIMIARES) else "PADRAO")
        if not ambiente_pb.disponivel():
            logger.warning("P/B: modelo interno/externo indisponivel (%s) -- todos os P/B contam.",
                           ambiente_pb.erro())
        os.makedirs(PASTA_ATUAL, exist_ok=True)

        def tarefa(dvr_id, codigo):
            dvr = mod.carregar_dvr(codigo)
            if not dvr:
                return dvr_id, codigo, []

            def salvar(canal, im, m):
                arq = os.path.join(PASTA_ATUAL, "%d_ch%d.jpg" % (dvr_id, canal))
                if m["classe"] == "pb":
                    mini = miniatura(im)
                    mini.save(arq, quality=80)
                    # interno x externo: na miniatura, igual a calibracao
                    m["ext_nota"] = ambiente_pb.nota_externo(mini)
                    if ambiente_pb.e_interno(m["ext_nota"]) and not m.get("barra"):
                        m["interno"] = True
                elif os.path.exists(arq):
                    os.remove(arq)
            return dvr_id, codigo, varrer_dvr(dvr, ffmpeg, lim, salvar, canais_de.get(dvr_id))

        with ThreadPoolExecutor(max_workers=PB_WORKERS) as pool:
            futs = [pool.submit(tarefa, i, c) for i, c in alvos]
            for fut in as_completed(futs):
                try:
                    dvr_id, codigo, linhas = fut.result()
                except Exception as e:
                    logger.warning("P/B: falha em um DVR: %s", e)
                    linhas = []
                else:
                    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    con = conectar(timeout=10)
                    try:
                        con.execute("PRAGMA busy_timeout=8000")
                        gravar_dvr(con, dvr_id, codigo, linhas, agora)
                        con.commit()
                    finally:
                        con.close()
                ok = [l for l in linhas if l.get("captura") == "ok" and "classe" in l]
                nint = sum(1 for l in ok if l["classe"] == "pb" and l.get("interno"))
                npb = sum(1 for l in ok if l["classe"] == "pb") - nint
                _status["progresso"] += 1
                _status["canais"] += len(ok)
                _status["pb"] += npb
                _status["barra"] += sum(1 for l in ok if l["classe"] == "pb" and l.get("barra"))
                _status["internos"] += nint
                _status["dvrs_pb"] += 1 if npb else 0

        logger.info("P/B: " + ("recheckagem" if so_pb else "rodada") + " concluida em %.0f s -- %d DVR(s), %d canais capturados, "
                    "%d P/B (%d com barra) em %d DVR(s), %d interno(s) ignorado(s)",
                    (datetime.now() - inicio).total_seconds(), len(alvos), _status["canais"],
                    _status["pb"], _status["barra"], _status["dvrs_pb"], _status["internos"])
    except Exception as e:
        _status["ultimo_erro"] = str(e)
        logger.exception("P/B: erro na rodada: %s", e)
    finally:
        _status["em_andamento"] = False


def _segundos_ate_proxima():
    agora = datetime.now()
    alvo = agora.replace(hour=PB_HORA, minute=PB_MINUTO, second=0, microsecond=0)
    if alvo <= agora:
        alvo += timedelta(days=1)
    return (alvo - agora).total_seconds(), alvo


def _rodada_pendente_hoje():
    """True se ja passou da hora da rodada, ainda esta na janela e hoje nao
    houve captura (maquina desligada / servico reiniciado depois das 10h)."""
    agora = datetime.now()
    hora_alvo = agora.replace(hour=PB_HORA, minute=PB_MINUTO, second=0, microsecond=0)
    if not (agora >= hora_alvo and PB_JANELA[0] <= agora.hour < PB_JANELA[1]):
        return False
    try:
        con = conectar(timeout=10)
        try:
            garantir_tabela(con); con.commit()
            ultima = con.execute("SELECT MAX(verificado_em) FROM dvr_canal_pb").fetchone()[0]
        finally:
            con.close()
    except Exception as e:
        logger.warning("P/B: nao consegui ver a ultima rodada: %s", e)
        return False
    return not ultima or str(ultima)[:10] < agora.strftime("%Y-%m-%d")


def _loop():
    _time.sleep(120)                  # deixa o servico assentar antes de capturar
    if _rodada_pendente_hoje():
        logger.info("P/B: rodada de hoje nao feita (maquina desligada/reinicio) -- rodando agora.")
        _rodar()
    while True:
        espera, alvo = _segundos_ate_proxima()
        _status["proxima_rodada"] = alvo.strftime("%d/%m %H:%M")
        logger.info("P/B: proxima rodada %s (em %.1f h)", alvo.strftime("%d/%m %H:%M"), espera / 3600)
        _time.sleep(espera)
        _rodar()
        _time.sleep(60)


def iniciar_thread_pb():
    global _thread
    if _thread and _thread.is_alive():
        return
    _thread = threading.Thread(target=_loop, name="dvr-pb-auto", daemon=True)
    _thread.start()
    logger.info("P/B: thread iniciada (diaria as %02d:%02d, workers=%d)", PB_HORA, PB_MINUTO, PB_WORKERS)


def status_pb_auto() -> dict:
    d = dict(_status)
    d["thread_alive"] = bool(_thread and _thread.is_alive())
    return d


def forcar_rodada():
    threading.Thread(target=_rodar, name="dvr-pb-forcado", daemon=True).start()


def na_janela(agora=None):
    h = (agora or datetime.now()).hour
    return PB_JANELA[0] <= h < PB_JANELA[1]


def rechecar_pb():
    """So os canais hoje P/B (botao do relatorio, depois da correcao em campo)."""
    threading.Thread(target=_rodar, kwargs={"so_pb": True}, name="dvr-pb-rechecar",
                     daemon=True).start()
    logger.info("P/B: rodada forcada iniciada.")
