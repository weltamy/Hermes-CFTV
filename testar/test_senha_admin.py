# -*- coding: utf-8 -*-
"""Estrategia da senha do admin (dvr.senha_admin no hermes.toml), sem rede.
Carrega uma copia do configurar_dvr.py ao lado de um credentials.json de teste."""
import importlib.util, json, os, shutil, sys, tempfile
RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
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


tmp = tempfile.mkdtemp(prefix="hermes_senha_")
shutil.copy(os.path.join(RAIZ, "configurar_dvr.py"), tmp)
creds = json.load(open(os.path.join(RAIZ, "credentials.example.json"), encoding="utf-8"))
creds["admin"]["prefixo_senha_admin"] = "Pfx"
creds["admin"]["senha_admin_fixa"] = "Fixa123"
creds.pop("usuarios_terceirizado", None)
json.dump(creds, open(os.path.join(tmp, "credentials.json"), "w", encoding="utf-8"))
spec = importlib.util.spec_from_file_location("cfg_dvr_teste", os.path.join(tmp, "configurar_dvr.py"))
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)

SERIAL = "DS-7204HGHI-K1/CVBS0420210505CCWRF95407601WCVU"
usar("")
ok(C.senha_admin_para(SERIAL) is None, "padrao: manter (nao troca a senha)")
usar('[dvr.senha_admin]\nestrategia = "prefixo_serial"\n')
ok(C.senha_admin_para(SERIAL) == "Pfx601", "prefixo_serial com 3 digitos")
usar('[dvr.senha_admin]\nestrategia = "prefixo_serial"\ndigitos_serial = 5\n')
ok(C.senha_admin_para(SERIAL) == "Pfx07601", "prefixo_serial com 5 digitos")
usar('[dvr.senha_admin]\nestrategia = "fixa"\n')
ok(C.senha_admin_para(SERIAL) == "Fixa123", "fixa: admin.senha_admin_fixa")
usar('[dvr.senha_admin]\nestrategia = "outra"\n')
try:
    C.senha_admin_para(SERIAL)
    ok(False, "estrategia invalida deveria falhar")
except RuntimeError:
    ok(True, "estrategia invalida -> erro claro")
ok(C._USUARIOS_TERCEIRIZADO == C.USUARIOS_NOVOS, "sem usuarios_terceirizado: usa usuarios_padrao")

shutil.rmtree(tmp, ignore_errors=True)
print("\n%s" % ("TUDO OK" if not falhas else "%d FALHA(S)" % falhas))
sys.exit(1 if falhas else 0)
