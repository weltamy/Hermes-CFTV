# -*- coding: utf-8 -*-
"""Consumo em modo processo (Linux/Docker): acha o servico pela linha de comando."""
import os, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
cfg = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
cfg.write('[consumo]\nmodo = "processo"\n[consumo.processos]\n"Hermes-Worker" = "falso_worker.py"\n')
cfg.close()
os.environ["HERMES_CONFIG"] = cfg.name
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())
from app import consumo as C

falhas = 0


def ok(cond, msg):
    global falhas
    print(("  OK   " if cond else "  FALHA ") + msg)
    if not cond:
        falhas += 1


ok(not C.usar_servico_windows(), "modo processo nao usa servico Windows")
pasta = tempfile.mkdtemp()
script = os.path.join(pasta, "falso_worker.py")
with open(script, "w") as f:
    f.write("import time\nwhile True: time.sleep(0.2)\n")
proc = subprocess.Popen([sys.executable, script])
try:
    time.sleep(0.5)
    col = C.Coletor(servicos={"Hermes-Worker": [], "Hermes-Bot": []})
    m = col.medir_servico("Hermes-Worker", time.time())
    ok(m["status"] == "running" and m["pid"] == proc.pid, "acha o processo pela linha de comando")
    ok(m["mem_mb"] and m["mem_mb"] > 0, "mede memoria")
    ok(m["handles"] is not None and m["handles"] >= 0, "descritores de arquivo no lugar de handles")
    ok(col.medir_servico("Hermes-Bot", time.time())["status"] == "ausente", "servico sem processo -> ausente")
finally:
    proc.kill()
    proc.wait()

print("\n%s" % ("TUDO OK" if not falhas else "%d FALHA(S)" % falhas))
sys.exit(1 if falhas else 0)
