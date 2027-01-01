# -*- coding: utf-8 -*-
"""testar/test_armazenamento.py -- medicao diaria de espaco (app/armazenamento.py), em pasta temporaria.
Rodar da raiz:  python testar/test_armazenamento.py"""
import os
import shutil
import sys
import tempfile
from datetime import date

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
TMP = tempfile.mkdtemp(prefix="hermes_armaz_")
os.environ["HERMES_CONSUMO_DB"] = os.path.join(TMP, "consumo.db")

from app import armazenamento as A  # noqa: E402
from app import consumo as C  # noqa: E402

falhas = []


def ok(cond, nome, extra=""):
    print("  %s  %s %s" % ("OK   " if cond else "FALHA", nome, "" if cond else extra))
    if not cond:
        falhas.append(nome)


def arquivo(rel, tam):
    p = os.path.join(TMP, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"x" * tam)


IMG, BK, DB = (os.path.join(TMP, p) for p in ("img", "bk", "bd"))
TIPOS = (A.Tipo("image_bank", "Imagens", "", (IMG,)),
         A.Tipo("backup", "Backups", "", (BK,), externo=True),
         A.Tipo("bancos", "Bancos", "", (os.path.join(DB, "*.db*"),)))

print("== medicao ==")
arquivo("bd/a.db", 100); arquivo("bd/a.db-wal", 50); arquivo("bd/outro.json", 999)
ok(A.medir(TIPOS[0]) == (0, 0), "pasta do Hermes ainda nao criada = 0")
ok(A.medir(TIPOS[1]) is None, "pasta de fora que sumiu = sem medida, nao zero")
ok(A.medir(TIPOS[2]) == (2, 150), "bancos: so os .db", A.medir(TIPOS[2]))
arquivo("img/1_cena.jpg", 1000); arquivo("img/sub/2.jpg", 500)
ok(A.medir(TIPOS[0]) == (2, 1500), "soma as subpastas")
walk, A.os.walk = A.os.walk, lambda p, onerror=None: (onerror(PermissionError(13, "negado", p)), iter(()))[1]
ok(A.medir(TIPOS[0]) is None, "pasta sem permissao = sem medida, nao zero")
A.os.walk = walk


def nega(*a, **k):
    raise PermissionError(13, "negado")


for nome_, tipo_ in (("scandir", TIPOS[2]), ("stat", TIPOS[0])):
    real_ = getattr(A.os, nome_); setattr(A.os, nome_, nega)
    r_ = A.medir(tipo_); setattr(A.os, nome_, real_)
    ok(r_ is None, "%s negado = sem medida, nao zero" % nome_, r_)

print("== registro diario ==")
C.garantir_banco()
D = lambda n: date(2027, 1, n)
ok(A.dados(tipos=TIPOS)["tipos"] == [], "sem medicao: lista vazia")
ok(A.medir_dia(D(1), TIPOS) is True, "1a medicao do dia")
arquivo("img/3.jpg", 500)
ok(A.medir_dia(D(1), TIPOS) is False, "mesmo dia nao mede de novo")
d = {t["chave"]: t for t in A.dados(tipos=TIPOS)["tipos"]}
ok(d["image_bank"]["bytes"] == 1500 and d["image_bank"]["dif_7d"] is None and d["image_bank"]["media_dia"] is None, "1 dia so: sem crescimento", d)
ok("backup" in d and d["backup"]["bytes"] is None, "tipo sem medida aparece sem numero")

arquivo("bk/x.zip", 10000)
A.medir_dia(D(3), TIPOS)
r = A.dados(tipos=TIPOS); d = {t["chave"]: t for t in r["tipos"]}
ok(d["image_bank"]["dif_7d"] == 500 and d["image_bank"]["media_dia"] == 250, "crescimento dividido pelos dias passados", d["image_bank"])
ok(d["backup"]["dif_7d"] is None, "backup que voltou nao conta como crescimento")
h = r["historico"]
ok([x["dia"] for x in h] == ["2027-01-03", "2027-01-01"], "historico do mais novo para o mais antigo")
ok(h[0]["dif_total"] == 500 and h[0]["total"] == 12150, "total compara so o que foi medido nos dois dias", h[0])
ok(h[1]["dif_total"] is None and h[1]["parcial"] and not h[0]["parcial"], "dia incompleto e marcado")
ok(r["media_dia"] == 250, "media por dia do total", r["media_dia"])

os.remove(os.path.join(TMP, "img", "1_cena.jpg"))
A.medir_dia(D(12), TIPOS)
d = {t["chave"]: t for t in A.dados(tipos=TIPOS)["tipos"]}
ok(d["image_bank"]["dif_7d"] == -1000 and round(d["image_bank"]["media_dia"]) == -111, "sem medida ha 7 dias: usa a ultima antes disso; queda e negativa", d["image_bank"])

shutil.rmtree(BK)
A.medir_dia(D(13), TIPOS)
d = {t["chave"]: t for t in A.dados(tipos=TIPOS)["tipos"]}
ok(d["backup"]["bytes"] == 10000 and d["backup"]["dia"] == "2027-01-12", "falhou hoje: mostra a ultima medida com a data dela", d["backup"])

h = A.dados(tipos=TIPOS)["historico"]
ok(h[0]["total"] == h[1]["total"] == 11150 and h[0]["parcial"] and h[0]["dif_total"] == 0, "backup sem leitura hoje: o total nao despenca", h[:2])
arquivo("bk/x.zip", 13000)
A.medir_dia(D(14), TIPOS)
h = A.dados(tipos=TIPOS)["historico"]
ok(h[0]["dif_total"] == 3000, "dia incompleto no meio: o crescimento do backup aparece quando ele volta", h[0])

C.Coletor().limpar(4e9)
ok(len(A.dados(tipos=TIPOS)["historico"]) == 5, "limpeza de 7 dias do consumo nao apaga o historico")
A.medir_dia(date(2029, 1, 1), TIPOS)
ok(len(A.dados(tipos=TIPOS)["historico"]) == 1, "guarda ate GUARDAR_DIAS")

db_ = C.DB_PATH
C.DB_PATH = os.path.join(TMP, "estragado.db"); arquivo("estragado.db", 5000)
A.ESPERA_INICIAL_S = 3600
try:
    A.iniciar_thread_armazenamento(); certo = True
except Exception as e:
    certo = repr(e)
ok(certo is True, "banco danificado nao derruba o Worker", certo)
C.DB_PATH = db_

print("== lista de verdade ==")
chaves = [t.chave for t in A.TIPOS]
ok(chaves[0] == "image_bank" and len(set(chaves)) == len(chaves) >= 8, "tipos sem repetir, imagens primeiro", chaves)
ok([t.chave for t in A.TIPOS if t.externo] in ([], ["backup"]), "so o backup fica fora do projeto")

print("== pagina ==")
from flask import Blueprint, Flask
app = Flask(__name__, template_folder=os.path.join(RAIZ, "templates"), static_folder=os.path.join(RAIZ, "static"))
app.config.update(SECRET_KEY="x", LOGIN_DISABLED=True)
from app.extensions import login_manager
from flask_login import AnonymousUserMixin


class Admin(AnonymousUserMixin):
    is_admin = True
    username = "t"


login_manager.init_app(app); login_manager.anonymous_user = Admin
from app.logs import bp
app.register_blueprint(bp)
c = app.test_client()
j = c.get("/logs/consumo/dados").get_json()
ok(j["ok"] and j["armazenamento"]["tipos"][0]["chave"] == "image_bank", "os dados levam o armazenamento", j.get("armazenamento"))
dados_, A.dados = A.dados, lambda *a, **k: 1 / 0
j = c.get("/logs/consumo/dados").get_json()
ok(j["ok"] and j["armazenamento"] is None, "erro no armazenamento nao derruba o consumo")
A.dados = dados_
Admin.is_admin = False
ok(c.get("/logs/consumo/dados").status_code == 403, "so admin")

shutil.rmtree(TMP, ignore_errors=True)
print("\n" + ("TUDO OK" if not falhas else "%d FALHA(S): %s" % (len(falhas), falhas)))
sys.exit(1 if falhas else 0)
