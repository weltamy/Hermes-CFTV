# -*- coding: utf-8 -*-
r"""
testar/comparar_relatorios.py -- prova que uma mudanca em app/relatorios nao alterou a saida.

Renderiza as 21 saidas de /relatorios (paginas, filtros, redirects, planilhas Excel, erros)
numa COPIA do banco, com o relogio congelado, e grava resumo.json (sha1 de cada saida).

  1) copie o banco:     copy instance\dvrs.db %TEMP%\rel.db
  2) antes da mudanca:  python testar/comparar_relatorios.py %TEMP%\rel.db %TEMP%\antes
  3) depois:            python testar/comparar_relatorios.py %TEMP%\rel.db %TEMP%\depois
  4) comparar:          python testar/comparar_relatorios.py --comparar %TEMP%\antes %TEMP%\depois

Usado na divisao do relatorios/routes.py em modulos (27/11/2026): 21/21 iguais.
"""
import os, sys, io, json, hashlib, datetime as _dt
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
if sys.argv[1] == "--comparar":
    a = json.load(open(os.path.join(sys.argv[2], "resumo.json"), encoding="utf-8"))
    b = json.load(open(os.path.join(sys.argv[3], "resumo.json"), encoding="utf-8"))
    dif = [k for k in a if a[k] != b.get(k)]
    print("rotas:", len(a), "| iguais:", len(a) - len(dif), "| diferentes:", dif or "nenhuma")
    sys.exit(1 if dif else 0)
os.environ["HERMES_DB_PATH"] = sys.argv[1]; os.environ["HERMES_THREADS"] = "worker"
OUT = sys.argv[2]; os.makedirs(OUT, exist_ok=True)
FIXO = _dt.datetime(2026, 11, 27, 10, 30, 0)
class Congelado(_dt.datetime):
    @classmethod
    def now(cls, tz=None): return FIXO if tz is None else FIXO.replace(tzinfo=tz)
    @classmethod
    def today(cls): return FIXO
class DataCongelada(_dt.date):
    @classmethod
    def today(cls): return FIXO.date()
from app import create_app
from app.models import load_user
app = create_app()
import app.relatorios as _pkg, importlib, pkgutil
for m in pkgutil.iter_modules(_pkg.__path__):
    importlib.import_module("app.relatorios." + m.name)
for nome, mod in list(sys.modules.items()):
    if nome.startswith("app.relatorios"):
        if getattr(mod, "datetime", None) is _dt.datetime: mod.datetime = Congelado
        if getattr(mod, "date", None) is _dt.date: mod.date = DataCongelada
from app.database import get_db
from flask_login import login_user
@app.route("/__tst")
def _t():
    db = get_db(); db.execute("DELETE FROM painel_users WHERE username='tst_rel'")
    db.execute("INSERT INTO painel_users(username,senha_hash,is_admin,ativo,nivel) VALUES('tst_rel','x',1,1,3)"); db.commit()
    login_user(load_user(str(db.execute("SELECT id FROM painel_users WHERE username='tst_rel'").fetchone()[0]))); return "ok"
c = app.test_client(); c.get("/__tst")
URLS = ["/relatorios/disponibilidade", "/relatorios/manutencao", "/relatorios/manutencao?zona=SUL",
        "/relatorios/manutencao?status_atend=pendente", "/relatorios/equipamentos", "/relatorios/cameras",
        "/relatorios/interferencia", "/relatorios/cameras_gravacao", "/relatorios/interferencia_legado",
        "/relatorios/busca", "/relatorios/busca?q=14&tipo=codigo", "/relatorios/busca?q=CLIENTE&tipo=cliente",
        "/relatorios/busca?q=SUL", "/relatorios/erros"]
EXP = ["disponibilidade", "cameras", "manutencao", "equipamentos", "interferencia", "naoexiste"]
res = {}
for u in URLS:
    r = c.get(u); corpo = r.data
    res[u] = {"status": r.status_code, "loc": r.headers.get("Location"), "sha": hashlib.sha1(corpo).hexdigest(), "len": len(corpo)}
    open(os.path.join(OUT, hashlib.md5(u.encode()).hexdigest() + ".html"), "wb").write(corpo)
import openpyxl
for t in EXP:
    u = "/relatorios/exportar/" + t; r = c.get(u)
    ent = {"status": r.status_code, "tipo": r.mimetype}
    if r.status_code == 200 and "spreadsheet" in (r.mimetype or ""):
        wb = openpyxl.load_workbook(io.BytesIO(r.data))
        cel = [[ws.title] + [[str(v) for v in row] for row in ws.iter_rows(values_only=True)] for ws in wb.worksheets]
        ent["sha"] = hashlib.sha1(json.dumps(cel, ensure_ascii=False).encode()).hexdigest()
        ent["abas"] = [ws.title for ws in wb.worksheets]
    res[u] = ent
# POST manutencao/agendar com id inexistente (so o comportamento de erro)
r = c.post("/relatorios/manutencao/agendar/999999999", data={})
res["POST agendar inexistente"] = {"status": r.status_code, "sha": hashlib.sha1(r.data).hexdigest()}
json.dump(res, open(os.path.join(OUT, "resumo.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
for k, v in res.items(): print(f"{v['status']} {k} {v.get('len','')} {v.get('abas','')}")
