# -*- coding: utf-8 -*-
"""Registro de marcas (dvr_core/marcas.py): embutidas, marca nova pelo
hermes.toml, familias de protocolo, padrao RTSP e autodeteccao pelo modelo."""
import importlib, os, sys, tempfile
TMP = tempfile.mkdtemp(prefix="hermes_marcas_")
os.environ["HERMES_DB_PATH"] = os.path.join(TMP, "dvrs.db")
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(__file__), "hermes.teste.toml"))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import logging; logging.getLogger("hermes").addHandler(logging.NullHandler())
import hermes_config as H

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
    import dvr_core.marcas as M
    import dvr_core.config as C
    importlib.reload(M)
    importlib.reload(C)
    return M, C


# 1. So as embutidas: mesmo comportamento de antes
M, C = usar("")
ok(set(M.MARCAS) == {"hikvision", "jfl", "intelbras", "inpex"}, "4 marcas embutidas")
ok(C.SERIE_ISAPI == ("hikvision", "jfl"), "familia isapi = hikvision, jfl")
ok(C.SERIE_RPC2 == ("intelbras",), "familia rpc2 = intelbras")
ok(C.SERIE_ONVIF == ("inpex",), "familia onvif = inpex")
ok(M.PADRAO == "hikvision", "marca padrao = hikvision")
ok(M.normalizar("") == "hikvision" and M.normalizar("xyz") == "hikvision", "vazia/desconhecida -> padrao")
ok(M.normalizar(" JFL ") == "jfl", "normaliza caixa e espacos")
ok(M.nome("intelbras") == "INTELBRAS" and M.nome("abc") == "ABC", "nome de exibicao")

# 2. Autodeteccao pelo modelo
casos = {"DS-7208HGHI-M1": "hikvision", "iDS-7216HGHI": "hikvision", "DHD-3108": "jfl",
         "WD-1004": "jfl", "MHDX 3108-C": "intelbras", "iNVD 1008": "intelbras",
         "IPX-NVR3008DP": "inpex", "": "", "XPTO-123": ""}
for modelo, esperado in casos.items():
    ok(M.por_modelo(modelo) == esperado, f"modelo {modelo!r} -> {esperado!r}")

# 3. Marca nova pelo hermes.toml, sem codigo
M, C = usar('[dvr]\nmarca_padrao = "intelbras"\n'
            '[marcas.dahua]\nnome = "DAHUA"\nfamilia = "rpc2"\nrtsp = "intelbras"\nmodelos = ["DH-", "XVR"]\n'
            '[marcas.ruim]\nfamilia = "sip"\nrtsp = "intelbras"\n'
            '[marcas.ruim2]\nfamilia = "isapi"\nrtsp = "nada"\n')
ok("dahua" in M.MARCAS, "marca dahua carregada do TOML")
ok("ruim" not in M.MARCAS and "ruim2" not in M.MARCAS, "familia/rtsp invalidos sao ignorados")
ok(C.SERIE_RPC2 == ("intelbras", "dahua"), "dahua entra na familia rpc2")
ok(M.PADRAO == "intelbras", "dvr.marca_padrao do TOML")
ok(M.normalizar("") == "intelbras", "padrao novo vale para cadastro vazio")
ok(M.perfil_rtsp("dahua") == "intelbras", "dahua usa o padrao RTSP da intelbras")
ok(M.por_modelo("DH-XVR5108") == "dahua", "modelo DH-XVR... -> dahua")
ok(M.nome("dahua") == "DAHUA", "nome de exibicao da marca nova")

from app import pb_auto
importlib.reload(pb_auto)
urls = pb_auto.rtsp_urls("dahua", "10.99.0.1", 554, "admin", "x", 1)
ok(urls and "/cam/realmonitor" in urls[0], "P/B monta a URL da dahua pelo padrao intelbras")

from app import utils
importlib.reload(utils)
ok("dahua" in utils.TIPOS_STREAM_VALIDOS, "cadastro aceita a marca nova")

# 4. Marca embutida pode ser renomeada, mas nao muda de familia invalida
M, C = usar('[marcas.jfl]\nnome = "JFL ALARMES"\n')
ok(M.nome("jfl") == "JFL ALARMES" and M.familia("jfl") == "isapi", "renomear embutida mantem a familia")

# volta ao perfil de testes
os.environ["HERMES_CONFIG"] = os.path.join(os.path.dirname(__file__), "hermes.teste.toml")
H.carregar(recarregar=True)

print()
print("RESULTADO:", "OK" if not falhas else f"{falhas} FALHA(S)")
sys.exit(1 if falhas else 0)
