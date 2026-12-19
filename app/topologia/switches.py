# -*- coding: utf-8 -*-
"""
Status dos switches dos croquis da Topologia (online/offline).

O campo "switch" de cada DVR do croqui tem 1+ IPs ("10.99.0.14 / 10.99.0.16").
Uma thread de fundo pinga todos (ICMP; se falhar, tenta TCP 80) e guarda em memoria.
A rota /estado so le o cache: nunca espera ping. O cache e renovado quando alguem
abre a Topologia e o ultimo ciclo tem mais de INTERVALO_S (sem pagina aberta, nada roda).
"""
import ipaddress
import logging
import platform
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

logger = logging.getLogger("hermes")

INTERVALO_S = 60          # idade maxima do cache antes de pingar de novo
PING_TIMEOUT_MS = 1000
TCP_PORTA = 80            # switches gerenciaveis respondem web mesmo com ICMP bloqueado
TCP_TIMEOUT_S = 1.2
MAX_PARALELO = 10
MAX_SWITCHES = 200        # teto de seguranca (croqui editavel pelo admin)

_cache = {}               # ip -> {"online": bool, "ms": str, "em": str}
_ultimo_ciclo = 0.0
_rodando = False
_lock = threading.Lock()

_EH_WINDOWS = platform.system().lower().startswith("win")
_RE_TEMPO = re.compile(r"(?:tempo|time)[=<]\s*([\d.,]+)\s*ms", re.I)


def ips_do_campo(texto: str | None) -> list[str]:
    """'10.99.0.14 / 10.99.0.16' -> ['10.99.0.14', '10.99.0.16'].
    So IPv4/IPv6 validos (o valor vai para o ping)."""
    ips = []
    for parte in re.split(r"[/,;\s]+", texto or ""):
        try:
            ips.append(str(ipaddress.ip_address(parte.strip())))
        except ValueError:
            continue
    return ips


def _ping(ip: str) -> tuple[bool, str]:
    if _EH_WINDOWS:
        cmd = ["ping", "-n", "1", "-w", str(PING_TIMEOUT_MS), ip]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, PING_TIMEOUT_MS // 1000)), ip]
        flags = 0
    try:
        saida = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                               timeout=PING_TIMEOUT_MS / 1000 + 2, creationflags=flags).stdout
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("switches: ping %s falhou: %s", ip, e)
        return False, ""
    m = _RE_TEMPO.search(saida)
    if m:
        return True, m.group(1).replace(",", ".") + " ms"
    alto = saida.upper()
    ok = "TTL=" in alto and "INACESS" not in alto and "UNREACHABLE" not in alto
    return ok, ""


def _tcp(ip: str) -> bool:
    try:
        with socket.create_connection((ip, TCP_PORTA), timeout=TCP_TIMEOUT_S):
            return True
    except OSError:
        return False


def _verificar(ip: str) -> tuple[str, dict]:
    ok, ms = _ping(ip)
    if not ok and _tcp(ip):
        ok, ms = True, ""
    return ip, {"online": ok, "ms": ms, "em": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def _ciclo(ips: list[str]) -> None:
    global _rodando, _ultimo_ciclo
    try:
        with ThreadPoolExecutor(max_workers=MAX_PARALELO) as ex:
            novos = dict(ex.map(_verificar, ips))
        with _lock:
            _cache.update(novos)   # update, nao clear: outro croqui pode ter outros IPs
        fora = sorted(ip for ip, r in novos.items() if not r["online"])
        logger.debug("switches: %d verificados, sem resposta: %s", len(novos), fora or "nenhum")
    except Exception:
        logger.exception("switches: erro no ciclo de ping")
    finally:
        with _lock:
            _ultimo_ciclo = time.monotonic()
            _rodando = False


def status_switches(ips: list[str]) -> dict:
    """Devolve o cache {ip: status} dos IPs pedidos e, se estiver velho, dispara
    um ciclo em segundo plano. IP ainda nao verificado fica fora do resultado."""
    global _rodando
    ips = sorted(set(ips))[:MAX_SWITCHES]
    with _lock:
        velho = time.monotonic() - _ultimo_ciclo > INTERVALO_S or not set(ips) <= set(_cache)
        disparar = bool(ips) and velho and not _rodando
        if disparar:
            _rodando = True
        atual = {ip: dict(_cache[ip]) for ip in ips if ip in _cache}
    if disparar:
        threading.Thread(target=_ciclo, args=(ips,), name="topologia-switches", daemon=True).start()
    return atual
