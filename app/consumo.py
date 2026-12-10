# -*- coding: utf-8 -*-
"""
app/consumo.py -- consumo dos servicos do Hermes (e do croqui externo, se ligado; sem Flask).

Coleta (thread no Hermes-Worker, `iniciar_thread_consumo()`), a cada INTERVALO_S:
  - por servico (SERVICOS; Windows/NSSM ou processo, ver consumo.modo): situacao, CPU (% de UM nucleo, soma do processo do NSSM e
    de todos os filhos -- python, conhost, ffmpeg do stream), memoria (working set, MB),
    threads, handles, PID do python principal (PID novo = reinicio);
  - maquina: CPU total, memoria, disco C:;
  - logs: linhas WARNING/ERROR/CRITICAL novas dos .log de cada servico (le so o que cresceu).
Grava em instance/consumo.db (separado do dvrs.db), guarda RETENCAO_DIAS, e cria "eventos"
(problemas detectados) pelas regras de LIMITES. A pagina /logs/consumo le daqui (`dados()`).

Croqui externo (opcional, modulos.croqui_externo no hermes.toml): pasta em CROQUI_DIR (.env)
ou croqui_externo.pasta, relativa a raiz do Hermes.
"""
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime

logger = logging.getLogger("hermes")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("HERMES_CONSUMO_DB") or os.path.join(BASE_DIR, "instance", "consumo.db")
import hermes_config as _hc
CROQUI_ATIVO = _hc.ativo("modulos.croqui_externo", False)
CROQUI_DIR = os.environ.get("CROQUI_DIR") or os.path.normpath(
    os.path.join(BASE_DIR, str(_hc.cfg("croqui_externo.pasta", "../../Bot_croqui"))))

INTERVALO_S = 30
RETENCAO_DIAS = 7

# nome do servico (Windows/NSSM, ou processo -- ver PROCESSOS) -> arquivos de log (WARNING/ERROR entram em "erros nos logs")
SERVICOS = {
    "Hermes-Painel": [os.path.join(BASE_DIR, "logs", "painel.log")],
    "Hermes-Worker": [os.path.join(BASE_DIR, "logs", "worker.log")],
}
if _hc.ativo("modulos.bot_telegram"):
    SERVICOS["Hermes-Bot"] = [os.path.join(BASE_DIR, "logs", "bot.log")]
if CROQUI_ATIVO:
    SERVICOS["Croqui-Painel"] = [os.path.join(CROQUI_DIR, "logs", "painel.log")]
    SERVICOS["Croqui-Bot"] = [os.path.join(CROQUI_DIR, "logs", "bot.log")]

# Modo processo (Linux, Docker, ou consumo.modo = "processo"): texto da linha de
# comando que identifica cada servico.
PROCESSOS = {str(k): str(v) for k, v in (_hc.cfg("consumo.processos") or {}).items()}


def usar_servico_windows():
    modo = str(_hc.cfg("consumo.modo", "auto") or "auto").strip().lower()
    if modo == "windows":
        return True
    if modo == "processo":
        return False
    return os.name == "nt"


LIMITES = {
    "cpu_servico": 80.0,       # % de um nucleo, por AMOSTRAS_SEGUIDAS (2 min)
    "mem_servico_mb": 500.0,
    "mem_subida_mb": 200.0,    # cresceu isso acima do minimo das ultimas 6 h
    "cpu_maquina": 90.0,
    "mem_maquina": 90.0,
    "disco_livre_pct": 10.0,
}
AMOSTRAS_SEGUIDAS = 4
PARADO_SEGUIDAS = 2            # fora de "running" por 2 amostras (~1 min) = parado
REPETIR_ERRO_LOG_S = 600       # no maximo 1 evento "erro no log" por servico a cada 10 min
LER_LOG_INICIAL = 512 * 1024   # 1a vez: le so o final do arquivo

_LINHA = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:,\d+)?\s*\|\s*(WARNING|ERROR|CRITICAL)\s*\|\s*(.*)$")
_SEGREDO = re.compile(r"(?i)\b(senha|password|token|secret)(\s*[:=]?\s*)(['\"])[^'\"]*\3|"
                      r"\b(senha|password|token|secret)(\s*[:=]\s*)([^\s,;)]+)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS amostras (
    ts INTEGER NOT NULL, servico TEXT NOT NULL, status TEXT NOT NULL,
    cpu REAL, mem_mb REAL, threads INTEGER, handles INTEGER, pid INTEGER, inicio INTEGER,
    mem_principal REAL,    -- so o python do servico (sem ffmpeg/conhost): base dos alertas de memoria
    ffmpeg INTEGER         -- ffmpeg filhos = canais de video ao vivo abertos (Hermes-Painel)
);
CREATE INDEX IF NOT EXISTS ix_amostras ON amostras(servico, ts);
CREATE INDEX IF NOT EXISTS ix_amostras_ts ON amostras(ts);
CREATE TABLE IF NOT EXISTS maquina (
    ts INTEGER PRIMARY KEY, cpu REAL, mem_pct REAL, mem_usada_mb REAL, mem_total_mb REAL,
    disco_livre_gb REAL, disco_total_gb REAL
);
CREATE TABLE IF NOT EXISTS eventos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, nivel TEXT NOT NULL,
    servico TEXT NOT NULL DEFAULT '', tipo TEXT NOT NULL, titulo TEXT NOT NULL, detalhe TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_eventos_ts ON eventos(ts);
CREATE TABLE IF NOT EXISTS erros_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, servico TEXT NOT NULL,
    nivel TEXT NOT NULL, msg TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_erros_ts ON erros_log(ts);
CREATE TABLE IF NOT EXISTS estado (chave TEXT PRIMARY KEY, valor TEXT NOT NULL);
"""


def conectar(caminho=None):
    con = sqlite3.connect(caminho or DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def garantir_banco(caminho=None):
    os.makedirs(os.path.dirname(caminho or DB_PATH), exist_ok=True)
    con = conectar(caminho)
    try:
        con.executescript(SCHEMA)
        tem = {r[1] for r in con.execute("PRAGMA table_info(amostras)")}
        for col, tipo in (("mem_principal", "REAL"), ("ffmpeg", "INTEGER")):   # banco de 02/12
            if col not in tem:
                con.execute(f"ALTER TABLE amostras ADD COLUMN {col} {tipo}")
        con.commit()
    finally:
        con.close()


_URL_CRED = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s@]+@", re.I)   # rtsp://user:senha@host


def mascarar(texto):
    def _sub(m):
        if m.group(1):
            return f"{m.group(1)}{m.group(2)}{m.group(3)}••••••{m.group(3)}"
        return f"{m.group(4)}{m.group(5)}••••••"
    return _URL_CRED.sub(r"\1***@", _SEGREDO.sub(_sub, texto or ""))


def _estado_get(con, chave, padrao=None):
    r = con.execute("SELECT valor FROM estado WHERE chave = ?", (chave,)).fetchone()
    return r["valor"] if r else padrao


def _estado_set(con, chave, valor):
    con.execute("INSERT INTO estado (chave, valor) VALUES (?, ?) ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor",
                (chave, str(valor)))


def evento(con, nivel, servico, tipo, titulo, detalhe="", ts=None):
    con.execute("INSERT INTO eventos (ts, nivel, servico, tipo, titulo, detalhe) VALUES (?,?,?,?,?,?)",
                (int(ts or time.time()), nivel, servico, tipo, titulo, mascarar(detalhe)[:500]))


# ---------------------------------------------------------------------------
# Medicao
# ---------------------------------------------------------------------------
class Coletor:
    """Guarda o estado entre amostras (tempos de CPU, contadores de alerta)."""

    def __init__(self, caminho_db=None, servicos=None):
        self.caminho_db = caminho_db
        self.servicos = servicos if servicos is not None else SERVICOS
        self._cpu_ant = {}       # pid -> (cpu_total_s, t)
        self._seguidas = {}      # chave de alerta -> amostras seguidas acima
        self._ativos = set()     # alertas ja avisados (so avisa de novo depois de normalizar)
        self._ultimo_erro_log = {}

    def _cpu_proc(self, p, agora):
        try:
            t = p.cpu_times()
            total = t.user + t.system
        except Exception:
            return 0.0
        ant = self._cpu_ant.get(p.pid)
        self._cpu_ant[p.pid] = (total, agora)
        if not ant or agora <= ant[1]:
            return 0.0
        return max(0.0, (total - ant[0]) / (agora - ant[1]) * 100.0)

    def _pid_do_servico(self, nome):
        """-> (status, pid). Servico Windows (NSSM) ou processo pela linha de comando
        (consumo.modo no hermes.toml). status "ausente" quando nao acha."""
        import psutil
        if usar_servico_windows():
            try:
                svc = psutil.win_service_get(nome)
                return svc.status(), svc.pid()
            except Exception:
                return "ausente", None
        marca = PROCESSOS.get(nome)
        if not marca:
            return "ausente", None
        achados = []
        for p in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
            try:
                cmd = p.info.get("cmdline") or []
                if not cmd or not (p.info.get("name") or "").lower().startswith("python"):
                    continue
                if any(os.path.basename(c) == marca or c.endswith(os.sep + marca) for c in cmd[1:]):
                    achados.append((p.info.get("create_time") or 0, p.info["pid"]))
            except Exception:
                continue
        if not achados:
            return "ausente", None
        return "running", min(achados)[1]   # o mais antigo: o processo principal

    def medir_servico(self, nome, agora):
        import psutil
        status, pid_svc = self._pid_do_servico(nome)
        if status == "ausente":
            return {"servico": nome, "status": "ausente", "cpu": None, "mem_mb": None,
                    "threads": None, "handles": None, "pid": None, "inicio": None}
        if status != "running" or not pid_svc:
            return {"servico": nome, "status": status or "parado", "cpu": None, "mem_mb": None,
                    "threads": None, "handles": None, "pid": None, "inicio": None}
        try:
            raiz = psutil.Process(pid_svc)
            procs = [raiz] + raiz.children(recursive=True)
        except Exception:
            return {"servico": nome, "status": "sem_processo", "cpu": None, "mem_mb": None,
                    "threads": None, "handles": None, "pid": None, "inicio": None}
        cpu = mem = 0.0
        threads = handles = ffmpeg = 0
        principal = None
        mem_principal = None
        for p in procs:
            cpu += self._cpu_proc(p, agora)
            try:
                rss = p.memory_info().rss / 1048576.0
                mem += rss
                threads += p.num_threads()
                # handles no Windows, descritores de arquivo nos outros SO
                handles += p.num_handles() if hasattr(p, "num_handles") else p.num_fds()
                nome_p = p.name().lower()
                if nome_p.startswith("ffmpeg"):
                    ffmpeg += 1
                if principal is None and nome_p.startswith("python") and (
                        p.ppid() == pid_svc or (p.pid == pid_svc and not usar_servico_windows())):
                    principal, mem_principal = p, rss
            except Exception:
                pass
        pid = principal.pid if principal else pid_svc
        try:
            inicio = int((principal or raiz).create_time())
        except Exception:
            inicio = None
        return {"servico": nome, "status": "running", "cpu": round(cpu, 2), "mem_mb": round(mem, 1),
                "threads": threads, "handles": handles, "pid": pid, "inicio": inicio,
                "mem_principal": round(mem_principal, 1) if mem_principal is not None else None,
                "ffmpeg": ffmpeg}

    def medir_maquina(self):
        import psutil
        vm = psutil.virtual_memory()
        try:
            du = psutil.disk_usage(os.path.splitdrive(BASE_DIR)[0] + "\\" if os.name == "nt" else "/")
            livre, total = du.free / 1073741824.0, du.total / 1073741824.0
        except Exception:
            livre = total = None
        return {"cpu": psutil.cpu_percent(interval=None), "mem_pct": vm.percent,
                "mem_usada_mb": round((vm.total - vm.available) / 1048576.0), "mem_total_mb": round(vm.total / 1048576.0),
                "disco_livre_gb": round(livre, 1) if livre is not None else None,
                "disco_total_gb": round(total, 1) if total is not None else None}

    # ---- regras -------------------------------------------------------------
    def _limiar(self, con, chave, acima, nivel, servico, tipo, titulo, detalhe, seguidas=1):
        n = self._seguidas.get(chave, 0) + 1 if acima else 0
        self._seguidas[chave] = n
        if acima and n >= seguidas and chave not in self._ativos:
            self._ativos.add(chave)
            evento(con, nivel, servico, tipo, titulo, detalhe)
        elif not acima and chave in self._ativos:
            self._ativos.discard(chave)

    def _regras_servico(self, con, a, agora):
        nome = a["servico"]
        parado = a["status"] != "running"
        # "start_pending"/"stop_pending" duram segundos num reinicio normal: so vira "parado"
        # depois de PARADO_SEGUIDAS amostras seguidas fora de "running" (~1 min).
        n = self._seguidas.get(f"parado:{nome}", 0) + 1 if parado else 0
        self._seguidas[f"parado:{nome}"] = n
        if parado and n >= PARADO_SEGUIDAS and f"parado:{nome}" not in self._ativos:
            self._ativos.add(f"parado:{nome}")
            evento(con, "erro", nome, "parado", f"{nome} parado", f"situacao do servico: {a['status']}")
        elif not parado and f"parado:{nome}" in self._ativos:
            self._ativos.discard(f"parado:{nome}")
            evento(con, "info", nome, "voltou", f"{nome} voltou a rodar", f"PID {a['pid']}")
        if parado:
            return
        pid_ant = _estado_get(con, f"pid:{nome}")
        if pid_ant and str(a["pid"]) != pid_ant:
            evento(con, "aviso", nome, "reiniciado", f"{nome} reiniciado",
                   f"processo novo (PID {pid_ant} -> {a['pid']})")
        _estado_set(con, f"pid:{nome}", a["pid"])
        self._limiar(con, f"cpu:{nome}", (a["cpu"] or 0) > LIMITES["cpu_servico"], "aviso", nome, "cpu_alta",
                     f"{nome}: CPU alta", f"{a['cpu']:.0f}% de um nucleo por 2 min", AMOSTRAS_SEGUIDAS)
        # Memoria: so do python do servico. O ffmpeg do video ao vivo (filho do Hermes-Painel) sobe e
        # desce com quem esta assistindo -- em 02/12 13:10 levou o total a 817 MB e gerou alarme falso.
        mem = a.get("mem_principal")
        if mem is None:
            mem = a["mem_mb"] or 0
        self._limiar(con, f"mem:{nome}", mem > LIMITES["mem_servico_mb"], "aviso", nome, "mem_alta",
                     f"{nome}: memoria alta", f"{mem:.0f} MB no processo principal "
                     f"(limite {LIMITES['mem_servico_mb']:.0f} MB)", 2)
        r = con.execute("SELECT min(coalesce(mem_principal, mem_mb)) FROM amostras WHERE servico = ? AND ts >= ?"
                        " AND coalesce(mem_principal, mem_mb) IS NOT NULL", (nome, int(agora) - 6 * 3600)).fetchone()
        base = r[0] if r and r[0] is not None else None
        subiu = base is not None and mem - base > LIMITES["mem_subida_mb"]
        self._limiar(con, f"subida:{nome}", subiu, "aviso", nome, "mem_subindo", f"{nome}: memoria subindo",
                     f"processo principal de {base or 0:.0f} para {mem:.0f} MB nas ultimas 6 h", 4)

    def _regras_maquina(self, con, m):
        self._limiar(con, "maq:cpu", (m["cpu"] or 0) > LIMITES["cpu_maquina"], "aviso", "", "maq_cpu",
                     "CPU da maquina alta", f"{m['cpu']:.0f}% por 2 min", AMOSTRAS_SEGUIDAS)
        self._limiar(con, "maq:mem", (m["mem_pct"] or 0) > LIMITES["mem_maquina"], "aviso", "", "maq_mem",
                     "Memoria da maquina alta", f"{m['mem_pct']:.0f}% em uso", AMOSTRAS_SEGUIDAS)
        if m["disco_total_gb"]:
            pct = m["disco_livre_gb"] * 100.0 / m["disco_total_gb"]
            self._limiar(con, "maq:disco", pct < LIMITES["disco_livre_pct"], "aviso", "", "disco",
                         "Pouco espaco no disco", f"{m['disco_livre_gb']:.0f} GB livres ({pct:.0f}%)")

    # ---- logs ---------------------------------------------------------------
    def ler_logs(self, con, agora):
        for nome, arquivos in self.servicos.items():
            for arq in arquivos:
                try:
                    tam = os.path.getsize(arq)
                except OSError:
                    continue
                chave = f"log:{arq}"
                pos = _estado_get(con, chave)
                pos = int(pos) if pos is not None else max(0, tam - LER_LOG_INICIAL)
                if tam < pos:              # arquivo girou (RotatingFileHandler)
                    pos = 0
                if tam == pos:
                    continue
                with open(arq, "rb") as f:
                    f.seek(pos)
                    bruto = f.read(min(tam - pos, 4 * 1024 * 1024))
                fim = bruto.rfind(b"\n")
                if fim < 0:
                    continue
                novo_pos = pos + fim + 1
                corte = int(agora) - RETENCAO_DIAS * 86400
                for crua in bruto[:fim].splitlines():
                    try:                    # logs antigos/stderr misturam UTF-8 e cp1252
                        linha = crua.decode("utf-8")
                    except UnicodeDecodeError:
                        linha = crua.decode("cp1252", errors="replace")
                    m = _LINHA.match(linha)
                    if not m:
                        continue
                    try:
                        ts = int(datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp())
                    except ValueError:
                        continue
                    if ts < corte:
                        continue
                    msg = mascarar(m.group(3).strip())[:500]
                    con.execute("INSERT INTO erros_log (ts, servico, nivel, msg) VALUES (?,?,?,?)",
                                (ts, nome, m.group(2), msg))
                    if m.group(2) in ("ERROR", "CRITICAL") and ts - self._ultimo_erro_log.get(nome, 0) >= REPETIR_ERRO_LOG_S:
                        self._ultimo_erro_log[nome] = ts
                        evento(con, "erro", nome, "erro_log", f"{nome}: erro no log", msg, ts=ts)
                _estado_set(con, chave, novo_pos)

    # ---- ciclo --------------------------------------------------------------
    def amostrar(self, agora=None):
        agora = agora or time.time()
        con = conectar(self.caminho_db)
        try:
            for nome in self.servicos:
                a = self.medir_servico(nome, agora)
                con.execute("INSERT INTO amostras (ts, servico, status, cpu, mem_mb, threads, handles, pid, inicio,"
                            " mem_principal, ffmpeg) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (int(agora), nome, a["status"], a["cpu"], a["mem_mb"], a["threads"], a["handles"],
                             a["pid"], a["inicio"], a.get("mem_principal"), a.get("ffmpeg")))
                self._regras_servico(con, a, agora)
            m = self.medir_maquina()
            con.execute("INSERT OR REPLACE INTO maquina (ts, cpu, mem_pct, mem_usada_mb, mem_total_mb, disco_livre_gb,"
                        " disco_total_gb) VALUES (?,?,?,?,?,?,?)",
                        (int(agora), m["cpu"], m["mem_pct"], m["mem_usada_mb"], m["mem_total_mb"],
                         m["disco_livre_gb"], m["disco_total_gb"]))
            self._regras_maquina(con, m)
            self.ler_logs(con, agora)
            _estado_set(con, "ultima_coleta", int(agora))
            con.commit()
        finally:
            con.close()

    def limpar(self, agora=None):
        corte = int(agora or time.time()) - RETENCAO_DIAS * 86400
        con = conectar(self.caminho_db)
        try:
            for t in ("amostras", "maquina", "eventos", "erros_log"):
                con.execute(f"DELETE FROM {t} WHERE ts < ?", (corte,))
            con.commit()
        finally:
            con.close()


def _loop():
    garantir_banco()
    col = Coletor()
    con = conectar()
    try:
        evento(con, "info", "Hermes-Worker", "coleta", "Coleta de consumo iniciada",
               f"a cada {INTERVALO_S} s, historico de {RETENCAO_DIAS} dias")
        con.commit()
    finally:
        con.close()
    ultima_limpeza = 0
    while True:
        t0 = time.time()
        try:
            col.amostrar(t0)
            if t0 - ultima_limpeza > 3600:
                col.limpar(t0)
                ultima_limpeza = t0
        except Exception as e:
            logger.warning("Consumo: falha na coleta (%s: %s)", type(e).__name__, e)
        time.sleep(max(1.0, INTERVALO_S - (time.time() - t0)))


def iniciar_thread_consumo():
    try:
        import psutil  # noqa: F401
    except ImportError:
        logger.error("Consumo: psutil nao instalado (pip install psutil) -- coleta desligada.")
        return None
    t = threading.Thread(target=_loop, name="consumo", daemon=True)
    t.start()
    logger.info("Consumo: thread iniciada (a cada %d s, %d dias, banco %s)", INTERVALO_S, RETENCAO_DIAS, DB_PATH)
    return t


# ---------------------------------------------------------------------------
# Leitura para a pagina
# ---------------------------------------------------------------------------
PERIODOS = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400}
PONTOS = 240


def dados(periodo="1h", agora=None, caminho=None):
    agora = int(agora or time.time())
    seg = PERIODOS.get(periodo, 3600)
    desde = agora - seg
    balde = max(INTERVALO_S, seg // PONTOS)
    if not os.path.isfile(caminho or DB_PATH):
        return {"ok": True, "sem_dados": True, "servicos": list(SERVICOS), "periodo": periodo}
    con = conectar(caminho)
    try:
        ultima = _estado_get(con, "ultima_coleta")
        ultima = int(ultima) if ultima else None
        servicos = []
        for nome in SERVICOS:
            u = con.execute("SELECT * FROM amostras WHERE servico = ? ORDER BY ts DESC LIMIT 1", (nome,)).fetchone()
            pico = con.execute("SELECT max(cpu) AS cpu, max(mem_mb) AS mem, max(ffmpeg) AS ffmpeg FROM amostras"
                               " WHERE servico = ? AND ts >= ?",
                               (nome, desde)).fetchone()
            rein = con.execute("SELECT count(*) FROM eventos WHERE servico = ? AND tipo = 'reiniciado' AND ts >= ?",
                               (nome, desde)).fetchone()[0]
            errs = con.execute("SELECT count(*) FROM erros_log WHERE servico = ? AND nivel IN ('ERROR','CRITICAL')"
                               " AND ts >= ?", (nome, desde)).fetchone()[0]
            avisos = con.execute("SELECT count(*) FROM erros_log WHERE servico = ? AND nivel = 'WARNING' AND ts >= ?",
                                 (nome, desde)).fetchone()[0]
            servicos.append({
                "nome": nome, "status": u["status"] if u else "sem_dados",
                "cpu": u["cpu"] if u else None, "mem_mb": u["mem_mb"] if u else None,
                "threads": u["threads"] if u else None, "pid": u["pid"] if u else None,
                "mem_principal": u["mem_principal"] if u else None, "ffmpeg": (u["ffmpeg"] or 0) if u else 0,
                "inicio": u["inicio"] if u else None,
                "cpu_pico": pico["cpu"], "mem_pico": pico["mem"], "ffmpeg_pico": pico["ffmpeg"] or 0,
                "reinicios": rein, "erros": errs, "avisos": avisos,
            })
        serie = {n: [] for n in SERVICOS}
        for r in con.execute("SELECT servico, (ts / ?) * ? AS b, avg(cpu) AS cpu, max(cpu) AS cpu_max,"
                             " avg(mem_mb) AS mem, max(ffmpeg) AS ffmpeg FROM amostras WHERE ts >= ?"
                             " GROUP BY servico, b ORDER BY b", (balde, balde, desde)):
            if r["servico"] in serie:   # [t, cpu media, cpu max, mem media, videos ao vivo (max)]
                serie[r["servico"]].append([r["b"], _r(r["cpu"]), _r(r["cpu_max"]), _r(r["mem"]), r["ffmpeg"] or 0])
        maq = con.execute("SELECT * FROM maquina ORDER BY ts DESC LIMIT 1").fetchone()
        maq_pico = con.execute("SELECT max(cpu) AS cpu FROM maquina WHERE ts >= ?", (desde,)).fetchone()
        maq_pico_ts = None
        if maq_pico and maq_pico["cpu"] is not None:
            p = con.execute("SELECT ts FROM maquina WHERE ts >= ? AND cpu = ? LIMIT 1", (desde, maq_pico["cpu"])).fetchone()
            maq_pico_ts = p["ts"] if p else None
        eventos = [dict(r) for r in con.execute(
            "SELECT ts, nivel, servico, tipo, titulo, detalhe FROM eventos WHERE ts >= ? ORDER BY ts DESC, id DESC LIMIT 100",
            (agora - RETENCAO_DIAS * 86400,))]
        cont = con.execute("SELECT sum(nivel='erro') AS e, sum(nivel='aviso') AS a FROM eventos WHERE ts >= ?",
                           (agora - 86400,)).fetchone()
        erros = [dict(r) for r in con.execute(
            "SELECT ts, servico, nivel, msg FROM erros_log WHERE ts >= ? ORDER BY ts DESC, id DESC LIMIT 50", (desde,))]
    finally:
        con.close()
    return {
        "ok": True, "agora": agora, "periodo": periodo, "inicio": desde, "fim": agora, "balde": balde,
        "intervalo": INTERVALO_S, "ultima_coleta": ultima,
        "coleta_ok": bool(ultima and agora - ultima < INTERVALO_S * 4),
        "servicos": servicos, "serie": serie,
        "maquina": dict(maq) if maq else None,
        "maquina_pico_cpu": maq_pico["cpu"] if maq_pico else None, "maquina_pico_ts": maq_pico_ts,
        "problemas_24h": {"erros": cont["e"] or 0, "avisos": cont["a"] or 0},
        "eventos": eventos, "erros_log": erros, "limites": LIMITES,
    }


def _r(v):
    return None if v is None else round(v, 2)
