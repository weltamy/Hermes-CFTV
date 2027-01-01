# -*- coding: utf-8 -*-
"""Testes dos modulos opcionais e do registro unico de rotinas (app/rotinas.py)."""
import os, sys, tempfile, types
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())
import hermes_config as H
from app import rotinas as R

falhas = 0


def ok(cond, msg):
    global falhas
    print(("  OK   " if cond else "  FALHA ") + msg)
    if not cond:
        falhas += 1


def usar(conteudo):
    f = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
    f.write(conteudo)
    f.close()
    os.environ["HERMES_CONFIG"] = f.name
    H.carregar(recarregar=True)


# Modulos falsos: registram quais funcoes de partida foram chamadas
chamadas = []
_import_real = R.importlib.import_module


def _import_falso(caminho):
    mod = types.SimpleNamespace()
    for _n, c, funcoes, _m, _p in R.ROTINAS:
        if c == caminho:
            for f in funcoes:
                setattr(mod, f, (lambda f=f: chamadas.append(f)))
    return mod


R.importlib.import_module = _import_falso
anterior = os.environ.get("HERMES_CONFIG")

# 1. Padrao: tudo ligado; consumo so no worker
usar("")
ok(R.iniciar("painel") == ["monitor", "diagnostico", "serial", "retencao", "pb"],
   "painel sobe as 5 rotinas, sem consumo nem armazenamento")
ok("iniciar_watchdog" in chamadas, "monitor tambem sobe o watchdog")
chamadas.clear()
ok(R.iniciar("worker") == ["monitor", "diagnostico", "serial", "retencao", "pb", "consumo", "armazenamento"],
   "worker sobe as 7 rotinas")

# 2. Desligar rotina e modulo
chamadas.clear()
usar("[rotinas.pb]\nativo = false\n[rotinas.serial]\nativo = false\n[modulos]\nconsumo = false\n")
ok(R.iniciar("worker") == ["monitor", "diagnostico", "retencao"], "pb, serial e consumo desligados")
ok("iniciar_thread_pb" not in chamadas and "iniciar_thread_consumo" not in chamadas,
   "funcoes das rotinas desligadas nao sao chamadas")

R.importlib.import_module = _import_real

# 3. Painel: blueprint e menu do modulo desligado somem
base = tempfile.mkdtemp()
os.environ.update(HERMES_DB_PATH=os.path.join(base, "dvrs.db"), HERMES_THREADS="worker",
                  FLASK_SECRET_KEY="teste", PANEL_API_TOKEN="teste")
usar("[modulos]\ntopologia = false\nmobile = false\n")
from app import create_app
app = create_app()
regras = {r.rule for r in app.url_map.iter_rules()}
ok(not any(r.startswith("/topologia") for r in regras), "topologia desligada: sem rotas /topologia")
ok(not any(r.startswith("/m/") or r == "/m" for r in regras), "mobile desligado: sem rotas /m")
with app.test_request_context("/"):
    from flask import render_template_string
    html = render_template_string("{% extends 'base.html' %}")
ok("Topologia" not in html, "menu sem o item Topologia")
ok("Painel CFTV" in html, "titulo usa instalacao.nome")

if anterior is None:
    os.environ.pop("HERMES_CONFIG", None)
else:
    os.environ["HERMES_CONFIG"] = anterior
H.carregar(recarregar=True)

print("\n%s" % ("TUDO OK" if not falhas else "%d FALHA(S)" % falhas))
sys.exit(1 if falhas else 0)
