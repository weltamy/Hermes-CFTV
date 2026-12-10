"""
test_onvif_lapi.py - testes offline do HD e da gravacao (INPEX/Uniview)
=======================================================================
Fixtures sao as respostas REAIS do IPX-NVR3008DP em 10.99.6.19,
capturadas em 2026-10-09. Nao tocam a rede.

    python testar/test_onvif_lapi.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import onvif_tools as O

falhas = []
def ck(nome, obtido, esperado):
    if obtido == esperado: print("  OK    %-50s %r" % (nome, obtido))
    else:
        print("  FALHA %-50s obtido=%r esperado=%r" % (nome, obtido, esperado)); falhas.append(nome)
def ck_true(nome, cond, det=""):
    if cond: print("  OK    %-50s %s" % (nome, det))
    else: print("  FALHA %-50s %s" % (nome, det)); falhas.append(nome)

# resposta real do equipamento
DISCO_REAL = {"LocalHDDNum":1,"LocalHDDList":[{"ID":1,"RemainCapacity":0,
    "TotalCapacity":1907729,"Manufacturer":"SEAGATE","Status":3,"Property":0,
    "FormatProgress":0,"GroupID":1}],"SDNum":0,"ExtendCabinet1HDDNum":0,
    "ExtendCabinet2HDDNum":0,"ArrayNum":0,"NASNum":0,"eSATANum":0}

GRAV_REAL = {"Nums":8,"Statuses":[
    {"ID":i,"StreamType":1,"RecordType":3 if i==1 else 1,"RecordStatus":1,
     "Diagnosis":255,"FrameRate":25,"BitRate":2000+i,"Width":1920,"Height":1080}
    for i in range(1,9)]}


def com_data(data, fn):
    """Injeta a fixture no lugar da chamada de rede."""
    orig = O._lapi_get
    O._lapi_get = lambda *a, **k: data
    try: return fn()
    finally: O._lapi_get = orig


print("\n== HD: disco real, saudavel ==")
hd = com_data(DISCO_REAL, lambda: O.discos("x", 8080, "u", "p"))
ck("consultou", hd["consultou"], True)
ck("erro_hd", hd["erro_hd"], False)
ck("total_gb", hd["total_gb"], 1863.0)
ck_true("detalhe menciona SEAGATE", "SEAGATE" in hd["detalhe"], hd["detalhe"])
# a armadilha central: livre=0 NAO pode virar erro
ck_true("RemainCapacity=0 nao vira erro", hd["erro_hd"] is False,
        "livre_mb=%s" % hd["discos"][0]["livre_mb"])

print("\n== HD: casos de erro de verdade ==")
vazio = dict(DISCO_REAL, LocalHDDNum=0, LocalHDDList=[])
hd2 = com_data(vazio, lambda: O.discos("x", 8080, "u", "p"))
ck("sem disco -> erro", hd2["erro_hd"], True)
ck("sem disco -> detalhe", hd2["detalhe"], "nenhum HD detectado")

semcap = {"LocalHDDNum":1,"LocalHDDList":[dict(DISCO_REAL["LocalHDDList"][0], TotalCapacity=0)],
          "SDNum":0,"NASNum":0,"eSATANum":0,"ArrayNum":0,
          "ExtendCabinet1HDDNum":0,"ExtendCabinet2HDDNum":0}
hd3 = com_data(semcap, lambda: O.discos("x", 8080, "u", "p"))
ck("capacidade 0 -> erro", hd3["erro_hd"], True)

print("\n== HD: status desconhecido NAO pode virar erro ==")
estranho = {"LocalHDDNum":1,"LocalHDDList":[dict(DISCO_REAL["LocalHDDList"][0], Status=7)],
            "SDNum":0,"NASNum":0,"eSATANum":0,"ArrayNum":0,
            "ExtendCabinet1HDDNum":0,"ExtendCabinet2HDDNum":0}
hd4 = com_data(estranho, lambda: O.discos("x", 8080, "u", "p"))
ck("status 7 -> sem erro", hd4["erro_hd"], False)
ck_true("status 7 e reportado", "nao mapeado" in hd4["detalhe"], hd4["detalhe"])

print("\n== HD: sem leitura -> nao concluir nada ==")
hd5 = com_data(None, lambda: O.discos("x", 8080, "u", "p"))
ck("consultou=False", hd5["consultou"], False)
ck("nao inventa erro", hd5["erro_hd"], False)

print("\n== Gravacao ==")
gr = com_data(GRAV_REAL, lambda: O.gravacao_canais("x", 8080, "u", "p"))
ck("total", gr["total"], 8)
ck("gravando", gr["gravando"], 8)
ck("parados", gr["parados"], [])
ck_true("detalhe ok", "8/8" in gr["detalhe"], gr["detalhe"])

parado = {"Nums":8,"Statuses":[dict(s, RecordStatus=0 if s["ID"] in (3,5) else 1)
                               for s in GRAV_REAL["Statuses"]]}
gr2 = com_data(parado, lambda: O.gravacao_canais("x", 8080, "u", "p"))
ck("2 parados", gr2["parados"], [3, 5])
ck("6 gravando", gr2["gravando"], 6)

nenhum = {"Nums":8,"Statuses":[dict(s, RecordStatus=0) for s in GRAV_REAL["Statuses"]]}
gr3 = com_data(nenhum, lambda: O.gravacao_canais("x", 8080, "u", "p"))
ck("nenhum gravando", gr3["gravando"], 0)
ck_true("detalhe alerta", "NENHUM" in gr3["detalhe"], gr3["detalhe"])

print("\n== Token de gravacao e URL de replay ==")
ck("token valido", O._token_gravacao("C1/B1791461769/E1791461772"),
   (1, 1791461769, 1791461772))
ck("token de outro canal", O._token_gravacao("C8/B100/E200"), (8, 100, 200))
ck("token invalido", O._token_gravacao("lixo"), None)
ck("token vazio", O._token_gravacao(""), None)
# confere com a URL que o GetReplayUri realmente devolveu
ck("url replay == GetReplayUri",
   O.url_replay("10.99.6.19", 554, 1, 1791461769, 1791461772),
   "rtsp://10.99.6.19:554/c1/b1791461769/e1791461772/replay/")
ck("url replay com senha escapada",
   O.url_replay("10.0.0.5", 554, 2, 1, 2, "admin", "@Exemplo123"),
   "rtsp://admin:%40Exemplo123@10.0.0.5:554/c2/b1/e2/replay/")

print("\n== Guardas de seguranca ==")
ck_true("rotas que travam estao listadas",
        "/LAPI/V1.0/Storage/RAID" in O.LAPI_ENDPOINTS_QUE_TRAVAM
        and len(O.LAPI_ENDPOINTS_QUE_TRAVAM) == 4)
ck_true("timeout do LAPI e curto", O.LAPI_TIMEOUT <= 8, "%ss" % O.LAPI_TIMEOUT)
ck("status 3 e o unico OK conhecido", O.HDD_STATUS_OK, {3})

print("\n" + "=" * 62)
if falhas:
    print("  %d FALHA(S): %s" % (len(falhas), ", ".join(falhas))); sys.exit(1)
print("  TODOS OS TESTES PASSARAM")
print("=" * 62)
