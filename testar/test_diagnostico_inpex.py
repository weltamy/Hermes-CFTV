"""
test_diagnostico_inpex.py - fluxo do diagnostico para a familia ONVIF (INPEX)
=============================================================================
Exercita _coletar_dvr_body com dvr_tools e LAPI dublados, usando as respostas
REAIS do IPX-NVR3008DP (10.99.6.19, 2026-10-09). Nao toca a rede nem o banco.

    python testar/test_diagnostico_inpex.py
"""
import os, sys, types
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))

import onvif_tools as O

falhas = []
def ck(nome, obtido, esperado):
    if obtido == esperado: print("  OK    %-46s %r" % (nome, obtido))
    else:
        print("  FALHA %-46s obtido=%r esperado=%r" % (nome, obtido, esperado)); falhas.append(nome)
def ck_true(nome, cond, det=""):
    if cond: print("  OK    %-46s %s" % (nome, det))
    else: print("  FALHA %-46s %s" % (nome, det)); falhas.append(nome)

# ---------------------------------------------------------------- fixtures
DISCO = {"LocalHDDNum":1,"LocalHDDList":[{"ID":1,"RemainCapacity":0,
    "TotalCapacity":1907729,"Manufacturer":"SEAGATE","Status":3,"Property":0,
    "FormatProgress":0,"GroupID":1}],"SDNum":0,"ExtendCabinet1HDDNum":0,
    "ExtendCabinet2HDDNum":0,"ArrayNum":0,"NASNum":0,"eSATANum":0}
GRAV = {"Nums":8,"Statuses":[{"ID":i,"StreamType":1,"RecordType":3 if i==1 else 1,
    "RecordStatus":1,"Diagnosis":255,"FrameRate":25,"BitRate":2000+i,
    "Width":1920,"Height":1080} for i in range(1,9)]}
CANAIS = {"Nums":8,"DetailInfos":[{"ID":i,"Name":"cam%d"%i,"Status":1,
    "StreamNums":2,"DeviceType":0} for i in range(1,9)]}

ROTAS = {"/LAPI/V1.0/Storage/Containers/DetailInfos": DISCO,
         "/LAPI/V1.0/Channels/System/RecordStatus": GRAV,
         "/LAPI/V1.0/Channels/System/ChannelDetailInfos": CANAIS}

def lapi_dublado(ip, porta, path, u, s, timeout=None):
    return ROTAS.get(path)
O._lapi_get = lapi_dublado

# ------------------------------------------------- dvr_tools dublado (leve)
mod = types.SimpleNamespace()
mod.SERIE_ONVIF = ("inpex",)
mod.SERIE_ISAPI = ("hikvision", "jfl")
mod.ONVIF = O
mod.porta_http_dvr = lambda dvr, padrao: padrao   # (16/10) porta por equipamento
mod.carregar_dvr = lambda c: {"ip":"10.99.6.19","tipo":"inpex","canais":8,
    "usuario":"admin","fila_senhas":["x"],"sem_armazenamento":False,
    "tipo_equipamento":"dvr","modelo":"IPX-NVR3008DP"}
mod._pre_verificar_acesso = lambda dvr, porta: {"status":"ok","auth_obj":None,
    "session_id":None,"senha_ok":"x",
    "onvif_info":{"modelo":"IPX-NVR3008DP","serial":"210235U0633229000051",
                  "firmware":"NVR-B3801.19.15.200522"}}
def _nao_chamar(*a, **k):
    raise AssertionError("caminho ISAPI/RPC2 chamado para um inpex!")
mod._grav_videoinput = _nao_chamar
mod._grav_intelbras = _nao_chamar
mod._gravacao_3dias_dados = _nao_chamar
mod._serial_isapi = _nao_chamar
mod._serial_intelbras = _nao_chamar

# Importa app.diagnostico sem subir o Flask: montamos um pacote "app" minimo
# com __path__ (para o `from .database import ...` resolver) e dublamos
# app.database, que e o unico import relativo do modulo.
import importlib.util
pkg = types.ModuleType("app")
pkg.__path__ = [os.path.join(RAIZ, "app")]
sys.modules["app"] = pkg
db = types.ModuleType("app.database")
db.DB_PATH = ":memory:"
db.BASE_DIR = RAIZ
import sqlite3 as _sq
db.conectar = lambda timeout=10: _sq.connect(":memory:")
sys.modules["app.database"] = db

spec = importlib.util.spec_from_file_location(
    "app.diagnostico", os.path.join(RAIZ, "app", "diagnostico.py"))
diag = importlib.util.module_from_spec(spec)
sys.modules["app.diagnostico"] = diag
spec.loader.exec_module(diag)   # se quebrar, o teste DEVE falhar, nao mascarar

print("\n== o inpex saiu da lista de excluidos ==")
ck("TIPOS_SEM_DIAGNOSTICO vazio", diag.TIPOS_SEM_DIAGNOSTICO, set())

if True:
    diag._ler_estado_anterior = lambda dvr_id: None
    diag._get_mod = lambda: mod

    base = {"dvr_id":1,"codigo":"4185","verificado_em":"2026-10-09 09:00:00",
            "canais_total":8,"canais_ativos":0,"canais_ignorados":0,
            "cameras_sem_sinal":0,"gravando_hoje":0,"gravando_3dias":0,
            "canais_desconfig":"","canais_intermitentes":"",
            "hd_capacidade_gb":0.0,"hd_livre_gb":0.0,"hd_uso_pct":0.0,
            "hd_status":"","firmware":"","build_fw":"","serial":"",
            "erro_coleta":"","hd_evento":"","hd_evento_em":"",
            "hd_cap_anterior":0.0,"_secoes_ok":set()}
    r = diag._coletar_dvr_body(mod, dict(base, _secoes_ok=set()), "4185", 1)

    print("\n== coleta completa de um INPEX saudavel ==")
    ck("sem erro de coleta", r["erro_coleta"], "")
    ck("secoes coletadas", sorted(r["_secoes_ok"]), ["cameras","gravacao","hd"])
    print("\n  -- cameras --")
    ck("canais_ativos", r["canais_ativos"], 8)
    ck("cameras_sem_sinal", r["cameras_sem_sinal"], 0)
    ck("canais_ignorados", r["canais_ignorados"], 0)
    print("\n  -- gravacao --")
    ck("gravando_3dias", r["gravando_3dias"], 8)
    ck("canais_desconfig", r["canais_desconfig"], "")
    print("\n  -- hd --")
    ck("hd_capacidade_gb", r["hd_capacidade_gb"], 1863.0)
    ck("hd_livre_gb", r["hd_livre_gb"], 0.0)
    ck("hd_uso_pct (cheio = normal)", r["hd_uso_pct"], 100.0)
    # ESSENCIAL: _detectar_evento_hd so entende "ok"/"normal" como saudavel
    ck("hd_status e token curto", r["hd_status"], "ok")
    print("\n  -- firmware/serial (reaproveitado do pre_verificar) --")
    ck("serial", r["serial"], "210235U0633229000051")
    ck("firmware", r["firmware"], "NVR-B3801.19.15.200522")

    print("\n== canal sem camera ==")
    ROTAS["/LAPI/V1.0/Channels/System/ChannelDetailInfos"] = {"Nums":8,
        "DetailInfos":[dict(c, Status=0 if c["ID"] in (4,7) else 1)
                       for c in CANAIS["DetailInfos"]]}
    r2 = diag._coletar_dvr_body(mod, dict(base, _secoes_ok=set()), "4185", 1)
    ck("2 sem sinal", r2["cameras_sem_sinal"], 2)
    ck("6 ativas", r2["canais_ativos"], 6)

    print("\n== status de canal desconhecido NAO vira camera apagada ==")
    ROTAS["/LAPI/V1.0/Channels/System/ChannelDetailInfos"] = {"Nums":8,
        "DetailInfos":[dict(c, Status=9 if c["ID"]==2 else 1)
                       for c in CANAIS["DetailInfos"]]}
    r3 = diag._coletar_dvr_body(mod, dict(base, _secoes_ok=set()), "4185", 1)
    ck("sem_sinal continua 0", r3["cameras_sem_sinal"], 0)
    ck("o desconhecido virou ignorado", r3["canais_ignorados"], 1)

    print("\n== gravador parou: canais_desconfig preenchido ==")
    ROTAS["/LAPI/V1.0/Channels/System/ChannelDetailInfos"] = CANAIS
    ROTAS["/LAPI/V1.0/Channels/System/RecordStatus"] = {"Nums":8,
        "Statuses":[dict(s, RecordStatus=0) for s in GRAV["Statuses"]]}
    r4 = diag._coletar_dvr_body(mod, dict(base, _secoes_ok=set()), "4185", 1)
    ck("gravando 0", r4["gravando_3dias"], 0)
    ck("todos desconfigurados", r4["canais_desconfig"], "1,2,3,4,5,6,7,8")

    print("\n== HD ilegivel nao apaga o valor bom do banco ==")
    ROTAS["/LAPI/V1.0/Channels/System/RecordStatus"] = GRAV
    del ROTAS["/LAPI/V1.0/Storage/Containers/DetailInfos"]
    r5 = diag._coletar_dvr_body(mod, dict(base, _secoes_ok=set()), "4185", 1)
    ck_true("hd fora de _secoes_ok", "hd" not in r5["_secoes_ok"],
            "secoes=%s" % sorted(r5["_secoes_ok"]))
    ck_true("erro registrado", "hd:" in r5["erro_coleta"], r5["erro_coleta"])

print("\n" + "=" * 62)
if falhas:
    print("  %d FALHA(S): %s" % (len(falhas), ", ".join(falhas))); sys.exit(1)
print("  TODOS OS TESTES PASSARAM")
print("=" * 62)
