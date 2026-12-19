# -*- coding: utf-8 -*-
"""Regras de status do monitoramento (dvr_core.status) -- sem rede.
Rodar da raiz:  python testar/test_status.py"""
import os, sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
from dvr_core import status as S

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:58s} {info}")
    if not cond: falhas.append(nome)

print("\n== sem conexao na porta HTTP ==")
ok(S.status_sem_conexao(8080, 554, True, False)[0] == "DESCONFIGURADO", "DVR responde na 80 -> DESCONFIGURADO")
ok(S.status_sem_conexao(8080, 554, True, True, "ERRO DE HD")[0] == "ERRO DE HD+DESCONFIGURADO", "... herdando ERRO DE HD")
ok(S.status_sem_conexao(8080, 554, False, True)[0] == "PING ALTO", "so RTSP responde -> PING ALTO")
ok(S.status_sem_conexao(8080, 554, False, True, "ERRO DE HD")[0] == "PING ALTO", "PING ALTO nao herda ERRO DE HD")
ok(S.status_sem_conexao(8080, 554, False, False)[0] == "OFFLINE", "nada responde -> OFFLINE")
ok(S.status_sem_conexao(8080, 554, False, False, "ERRO DE HD+OFFLINE")[0] == "ERRO DE HD+OFFLINE", "... herdando ERRO DE HD")
ok("8080" in S.status_sem_conexao(8080, 554, False, False)[1], "detalhe cita a porta")

print("\n== falha de autenticacao ==")
ok(S.status_falha_auth(8080, True)[0] == "PING ALTO", "DVR identificado (senha errada) -> PING ALTO")
ok(S.status_falha_auth(8080, True, "ERRO DE HD")[0] == "PING ALTO", "senha errada nao herda ERRO DE HD")
ok(S.status_falha_auth(8080, False)[0] == "OFFLINE", "outro equipamento no IP -> OFFLINE")
ok(S.status_falha_auth(8080, False, "ERRO DE HD")[0] == "ERRO DE HD+OFFLINE", "... herdando ERRO DE HD")

print("\n== HD ISAPI ==")
ok(S.classificar_hd_isapi([{"nome": "hdd1", "status": "ok", "cap_mb": 953869}]) == (False, "ok (hdd1)"), "HD ok")
ok(S.classificar_hd_isapi([{"nome": "hdd1", "status": "", "cap_mb": 1}])[0] is False, "status vazio conta como ok")
ok(S.classificar_hd_isapi([{"nome": "hdd1", "status": "unformatted", "cap_mb": 1907729}]) == (True, "HD com erro: hdd1(unformatted)"), "HD nao formatado = erro (caso 619)")
ok(S.classificar_hd_isapi([{"nome": "hdd1", "status": "ok", "cap_mb": 0}]) == (True, "HD com erro: hdd1(sem capacidade)"), "capacidade 0 = erro")
ok(S.classificar_hd_isapi([]) == (True, "nenhum HD detectado"), "sem HD")
ok(S.classificar_hd_isapi([{"nome": "a", "status": "ok", "cap_mb": 1}, {"nome": "b", "status": "error", "cap_mb": 1}])
   == (True, "HD com erro: b(error)"), "um HD ruim entre varios")

print("\n== HD RPC2 Intelbras ==")
dev = {"Name": "/dev/sda", "State": "Running", "Partitions": [{"Status": "LvAvailable"}], "Capacity": 4e12}
ok(S.classificar_hd_rpc2([dev], False, 0) == (False, "ok (/dev/sda)"), "HD ok")
ok(S.classificar_hd_rpc2([dev], True, 0)[1] == "HD com erro: /dev/sda(IsError)", "workDirectory IsError manda")
ok(S.classificar_hd_rpc2([dict(dev, State="Error")], False, 0)[1] == "HD com erro: /dev/sda(error)", "State fora do esperado")
ok(S.classificar_hd_rpc2([dict(dev, Capacity=0)], False, 0)[1] == "HD com erro: /dev/sda(sem capacidade)", "sem capacidade em nenhuma fonte")
ok(S.classificar_hd_rpc2([dict(dev, Capacity=0)], False, 1000)[0] is False, "TotalSpace salva Capacity 0")
ok(S.classificar_hd_rpc2([dict(dev, State="", Partitions=[{"Status": "Bad"}])], False, 0)[0] is False, "State vazio nao acusa (so a particao ruim)")
ok(S.classificar_hd_rpc2([], False, 0) == (True, "nenhum HD detectado"), "sem HD")

print("\n== data/hora ==")
ok(S.classificar_datahora(180, "3min 0s") == (False, "ok (diff=3min 0s)"), "3 min exatos ainda ok")
ok(S.classificar_datahora(181, "3min 1s") == (True, "diferenca de 3min 1s (limite: 3min)"), "acima de 3 min = erro")

print("\n== gravacao 3 dias ==")
ok(S.classificar_gravacao({"canais_desconfig": [2, 3]}) == (True, False, "sem gravacao 3 dias: Cam 2, Cam 3"), "desconfig")
ok(S.classificar_gravacao({"canais_desconfig": [1], "canais_ping_alto": [2]})[0] is True, "desconfig tem prioridade")
ok(S.classificar_gravacao({"canais_ping_alto": [1]}) == (False, True, "consulta falhou: Cam 1"), "busca falhou inteira")
ok(S.classificar_gravacao({"canais_ping_alto": [1], "canais_intermitentes": [4]}) == (False, False, "intermitente: Cam 4"), "intermitente com falha parcial")
ok(S.classificar_gravacao({}) == (False, False, ""), "tudo ok")

print("\n== status final ==")
ok(S.status_final(True, True, True) == "ERRO DE HD+DATA/HORA", "HD + relogio")
ok(S.status_final(True, False, True) == "ERRO DE HD", "HD tem prioridade sobre gravacao")
ok(S.status_final(False, True, True) == "ERRO DE DATA/HORA", "relogio antes de gravacao")
ok(S.status_final(False, False, True) == "DESCONFIGURADO", "so gravacao -> DESCONFIGURADO")
ok(S.status_final(False, False, False) == "ONLINE", "nada -> ONLINE (consulta falhou NAO rebaixa)")

print("\n== ONVIF ==")
ok(S.status_falha_auth_onvif(8080, True, "credencial rejeitada")[0] == "PING ALTO", "gravador identificado -> PING ALTO")
ok("credencial rejeitada" in S.status_falha_auth_onvif(8080, True, "credencial rejeitada")[1], "detalhe leva o erro do ONVIF")
ok(S.status_falha_auth_onvif(8080, False)[0] == "OFFLINE", "sem ONVIF no IP -> OFFLINE")
ok(S.status_falha_auth_onvif(8080, False, "", "ERRO DE HD")[0] == "ERRO DE HD+OFFLINE", "... herdando ERRO DE HD")
ok(S.gravacao_onvif_parada(True, 8, 0) is True, "nenhum canal gravando -> parada")
ok(S.gravacao_onvif_parada(True, 8, 7) is False, "1 canal parado nao e gravador parado")
ok(S.gravacao_onvif_parada(False, 0, 0) is False, "sem consulta nao acusa")
ok(S.gravacao_onvif_parada(True, 0, 0) is False, "0 canais nao acusa")

print("\n" + "=" * 62)
print("  TODOS OS TESTES PASSARAM" if not falhas else f"  {len(falhas)} FALHA(S): {falhas}")
print("=" * 62)
sys.exit(1 if falhas else 0)
