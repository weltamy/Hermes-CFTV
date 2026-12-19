# -*- coding: utf-8 -*-
"""Testes do hermes_config: padroes neutros, arquivo da instalacao e fuso ISAPI."""
import os, sys, tempfile
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import hermes_config as H

falhas = 0


def ok(cond, msg):
    global falhas
    print(("  OK   " if cond else "  FALHA ") + msg)
    if not cond:
        falhas += 1


def usar(conteudo):
    """Aponta HERMES_CONFIG para um arquivo novo (ou inexistente, se None)."""
    if conteudo is None:
        os.environ["HERMES_CONFIG"] = os.path.join(tempfile.gettempdir(), "nao_existe_hermes.toml")
    else:
        f = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
        f.write(conteudo)
        f.close()
        os.environ["HERMES_CONFIG"] = f.name
    H.carregar(recarregar=True)


anterior = os.environ.get("HERMES_CONFIG")

# 1. Sem arquivo: padroes neutros
usar(None)
ok(H.cfg("dvr.porta_http_padrao") == 80, "porta padrao neutra = 80")
ok(H.cfg("dvr.portas_alternativas") == [], "sem portas alternativas")
ok(H.cfg("instalacao.fuso") == "", "fuso vazio = fuso do servidor")
ok(H.cfg("nao.existe", "x") == "x", "chave ausente -> padrao")
ac = H.acesso_bot_padrao()
ok(ac["access_weekdays_only"] == "0" and ac["access_start_time"] == "00:00"
   and ac["access_end_time"] == "23:59", "bot sem restricao de horario por padrao")

# 2. Arquivo sobrescreve so o que define (mescla profunda)
usar('[instalacao]\nfuso = "America/Manaus"\n'
     '[dvr]\nporta_http_padrao = 8080\n'
     '[rotinas.monitor]\nintervalo_min = 5\n'
     '[bot.acesso]\ndias_uteis = true\ninicio = "07:30"\nfim = "18:00"\n')
ok(H.cfg("dvr.porta_http_padrao") == 8080, "arquivo muda a porta")
ok(H.cfg("dvr.porta_fabrica") == 80, "o resto da secao [dvr] continua com o padrao")
ok(H.cfg("rotinas.monitor.intervalo_min") == 5, "rotina sobrescrita")
ok(H.cfg("rotinas.monitor.workers") == 6, "workers do monitor continua padrao")
ok(H.fuso() == "America/Manaus", "fuso do arquivo")
ok(H.fuso_isapi() == "CST+4:00:00", "Manaus (UTC-4) -> CST+4:00:00")
ac = H.acesso_bot_padrao()
ok(ac == {"access_timezone": "America/Manaus", "access_weekdays_only": "1",
          "access_start_time": "07:30", "access_end_time": "18:00"}, "acesso do bot pelo arquivo")

# 3. Fuso ISAPI
usar('[instalacao]\nfuso = "America/Sao_Paulo"\n')
ok(H.fuso_isapi() == "CST+3:00:00", "Sao Paulo (UTC-3) -> CST+3:00:00")
usar('[instalacao]\nfuso = "Asia/Kolkata"\n')
ok(H.fuso_isapi() == "CST-5:30:00", "Kolkata (UTC+5:30) -> CST-5:30:00")
usar('[instalacao]\nfuso = "America/Manaus"\n[dvr]\nfuso_isapi = "XYZ+1:00:00"\n')
ok(H.fuso_isapi() == "XYZ+1:00:00", "dvr.fuso_isapi explicito manda")

# 3b. Fuso RPC2 (Intelbras/Dahua)
usar('[instalacao]\nfuso = "America/Manaus"\n')
ok(H.fuso_rpc2() == (24, "Georgetown", ("Georgetown", "Manaus", "La Paz")), "Manaus (UTC-4) -> 24 Georgetown")
usar('[instalacao]\nfuso = "America/Sao_Paulo"\n')
ok(H.fuso_rpc2() == (22, "", ()), "Sao Paulo (UTC-3) -> 22, sem nome (nao mexe no TimeZoneDesc)")
usar('[instalacao]\nfuso = "America/Sao_Paulo"\n[dvr]\nfuso_rpc2 = 22\nfuso_rpc2_nome = "Brasilia"\n')
ok(H.fuso_rpc2() == (22, "Brasilia", ("Brasilia",)), "dvr.fuso_rpc2 e fuso_rpc2_nome explicitos mandam")

# 4. hora_minuto
usar('[rotinas.retencao]\nhorario = "07:45"\n[rotinas.pb]\nhorario = "25:99"\n')
ok(H.hora_minuto("rotinas.retencao.horario", "12:00") == (7, 45), "HH:MM valido")
ok(H.hora_minuto("rotinas.pb.horario", "10:00") == (10, 0), "HH:MM invalido -> padrao")

if anterior is None:
    os.environ.pop("HERMES_CONFIG", None)
else:
    os.environ["HERMES_CONFIG"] = anterior
H.carregar(recarregar=True)

print("\n%s" % ("TUDO OK" if not falhas else "%d FALHA(S)" % falhas))
sys.exit(1 if falhas else 0)
