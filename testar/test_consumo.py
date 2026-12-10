# -*- coding: utf-8 -*-
"""testar/test_consumo.py -- regras do coletor de consumo (app/consumo.py), sem rede e sem
tocar nos servicos: medir_servico/medir_maquina sao trocados por valores falsos.
Rodar da raiz:  python testar/test_consumo.py"""
import os
import sys
import tempfile
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
_TMP = tempfile.mkdtemp(prefix="hermes_consumo_")
os.environ["HERMES_CONSUMO_DB"] = os.path.join(_TMP, "consumo.db")

from app import consumo as C  # noqa: E402

falhas = []


def checar(cond, msg):
    print(("OK   " if cond else "FALHA ") + msg)
    if not cond:
        falhas.append(msg)


LOG_A = os.path.join(_TMP, "a.log")
LOG_B = os.path.join(_TMP, "b.log")


class Falso(C.Coletor):
    def __init__(self):
        super().__init__(servicos={"Svc-A": [LOG_A], "Svc-B": [LOG_B]})
        self.val = {"Svc-A": dict(status="running", cpu=1.0, mem_mb=40.0, pid=100),
                    "Svc-B": dict(status="running", cpu=0.5, mem_mb=30.0, pid=200)}
        self.maq = dict(cpu=10.0, mem_pct=50.0, mem_usada_mb=6000, mem_total_mb=12000,
                        disco_livre_gb=100.0, disco_total_gb=200.0)

    def medir_servico(self, nome, agora):
        v = dict(self.val[nome])
        return dict(servico=nome, threads=5, handles=50, inicio=int(agora) - 60, **v)

    def medir_maquina(self):
        return dict(self.maq)


def eventos(tipo=None):
    con = C.conectar()
    try:
        sql, a = "SELECT * FROM eventos", []
        if tipo:
            sql += " WHERE tipo = ?"
            a.append(tipo)
        return [dict(r) for r in con.execute(sql + " ORDER BY id", a)]
    finally:
        con.close()


def main():
    C.garantir_banco()
    agora = time.time()
    hoje = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(agora - 30))
    with open(LOG_A, "w", encoding="utf-8") as f:
        f.write(f"{hoje},1 | INFO | tudo certo\n{hoje},2 | ERROR | falhou: senha 'Ab12-x' ok\n"
                "Traceback (most recent call last):\n  File x\n")
    with open(LOG_B, "wb") as f:
        f.write(f"{hoje},1 | WARNING | Erro n\xe3o tratado\n".encode("cp1252"))
    col = Falso()
    t = agora
    col.amostrar(t)
    con = C.conectar()
    erros = [dict(r) for r in con.execute("SELECT * FROM erros_log ORDER BY id")]
    con.close()
    checar(len(erros) == 2, "log: so WARNING/ERROR entram (INFO e traceback fora)")
    checar("Ab12-x" not in erros[0]["msg"] and "••••••" in erros[0]["msg"], "log: senha mascarada")
    checar(erros[1]["msg"] == "Erro não tratado", "log: linha em cp1252 lida com acento")
    checar(C.mascarar("Error opening input file rtsp://tecnico:Xy%40z@10.0.0.5:554/cam/1.")
           == "Error opening input file rtsp://***@10.0.0.5:554/cam/1.", "senha dentro de URL mascarada")
    checar(len(eventos("erro_log")) == 1, "log: ERROR vira problema detectado")

    # reinicio, CPU sustentada, memoria alta
    col.val["Svc-A"]["pid"] = 101
    t += 30; col.amostrar(t)
    checar([e["servico"] for e in eventos("reiniciado")] == ["Svc-A"], "PID novo = reinicio")
    col.val["Svc-B"]["cpu"] = 95.0
    for _ in range(3):
        t += 30; col.amostrar(t)
    checar(not eventos("cpu_alta"), "CPU alta por 3 amostras ainda nao avisa")
    t += 30; col.amostrar(t)
    checar(len(eventos("cpu_alta")) == 1, "CPU alta por 4 amostras (2 min) avisa")
    for _ in range(3):
        t += 30; col.amostrar(t)
    checar(len(eventos("cpu_alta")) == 1, "CPU alta continua: nao repete o aviso")
    col.val["Svc-B"]["cpu"] = 1.0; t += 30; col.amostrar(t)
    col.val["Svc-B"]["cpu"] = 95.0
    for _ in range(4):
        t += 30; col.amostrar(t)
    checar(len(eventos("cpu_alta")) == 2, "normalizou e voltou: avisa de novo")
    col.val["Svc-A"]["mem_mb"] = 700.0
    for _ in range(2):
        t += 30; col.amostrar(t)
    checar(len(eventos("mem_alta")) == 1, "memoria acima de 500 MB avisa")
    for _ in range(3):
        t += 30; col.amostrar(t)
    checar(len(eventos("mem_subindo")) == 1, "memoria subiu 200 MB+ em 6 h avisa")

    # video ao vivo: ffmpeg infla o total, mas o processo principal esta normal -> sem alerta
    col.val["Svc-A"]["mem_mb"] = 40.0
    t += 30; col.amostrar(t)
    antes = len(eventos("mem_alta")) + len(eventos("mem_subindo"))
    col.val["Svc-A"].update(mem_mb=900.0, mem_principal=80.0, ffmpeg=12)
    for _ in range(5):
        t += 30; col.amostrar(t)
    checar(len(eventos("mem_alta")) + len(eventos("mem_subindo")) == antes,
           "video ao vivo (ffmpeg) nao dispara alerta de memoria do servico")
    checar(C.dados("1h", agora=t)["servicos"][0]["ffmpeg"] == 0 and
           [p[4] for p in C.dados("1h", agora=t)["serie"].get("Hermes-Painel", [])] == [],
           "dados: campo de videos ao vivo presente (servicos simulados nao estao em SERVICOS)")
    col.val["Svc-A"].update(mem_mb=40.0, mem_principal=None, ffmpeg=0)

    # reinicio normal: "start_pending" por 1 amostra nao e "parado"
    col.val["Svc-B"] = dict(status="start_pending", cpu=None, mem_mb=None, pid=None)
    t += 30; col.amostrar(t)
    col.val["Svc-B"] = dict(status="running", cpu=1.0, mem_mb=30.0, pid=250)
    t += 30; col.amostrar(t)
    checar(not eventos("parado") and not eventos("voltou"), "reinicio rapido (start_pending 1x) nao vira parado")

    # parado / voltou
    col.val["Svc-B"] = dict(status="stopped", cpu=None, mem_mb=None, pid=None)
    t += 30; col.amostrar(t); t += 30; col.amostrar(t)
    checar(len(eventos("parado")) == 1, "servico parado vira erro (uma vez)")
    col.val["Svc-B"] = dict(status="running", cpu=1.0, mem_mb=30.0, pid=300)
    t += 30; col.amostrar(t)
    # 2 reinicios do Svc-B: o rapido (start_pending, PID 200 -> 250) e este (250 -> 300)
    checar(len(eventos("voltou")) == 1 and len([e for e in eventos("reiniciado") if e["servico"] == "Svc-B"]) == 2,
           "voltou a rodar (e conta como reinicio)")

    # maquina
    col.maq["disco_livre_gb"] = 10.0
    t += 30; col.amostrar(t)
    checar(len(eventos("disco")) == 1, "disco com menos de 10% livre avisa")

    # log girou: arquivo menor que a posicao salva -> le do inicio
    with open(LOG_A, "w", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))},9 | WARNING | depois de girar\n")
    t += 30; col.amostrar(t)
    con = C.conectar()
    ult = con.execute("SELECT msg FROM erros_log ORDER BY id DESC LIMIT 1").fetchone()[0]
    con.close()
    checar(ult == "depois de girar", "log girado e lido de novo")

    # leitura para a pagina
    d = C.dados("1h", agora=t)
    checar(d["ok"] and d["coleta_ok"] and set(d["serie"]) == set(C.SERVICOS), "dados: ok, coleta ativa")
    d7 = C.dados("7d", agora=t)
    checar(d7["balde"] == 7 * 86400 // C.PONTOS, "dados 7d: agrupado em %d pontos" % C.PONTOS)
    checar(not C.dados("1h", agora=t + 600)["coleta_ok"], "sem amostra ha 10 min = coleta parada")

    # banco do formato de 02/12 (sem mem_principal/ffmpeg) ganha as colunas
    import sqlite3
    velho = os.path.join(_TMP, "velho.db")
    v = sqlite3.connect(velho)
    v.execute("CREATE TABLE amostras (ts INTEGER NOT NULL, servico TEXT NOT NULL, status TEXT NOT NULL,"
              " cpu REAL, mem_mb REAL, threads INTEGER, handles INTEGER, pid INTEGER, inicio INTEGER)")
    v.commit(); v.close()
    C.garantir_banco(velho)
    v = sqlite3.connect(velho)
    cols = {r[1] for r in v.execute("PRAGMA table_info(amostras)")}
    v.close()
    checar({"mem_principal", "ffmpeg"} <= cols, "migracao: colunas novas no banco antigo")

    # retencao
    col.limpar(t + 8 * 86400)
    con = C.conectar()
    n = sum(con.execute(f"SELECT count(*) FROM {tb}").fetchone()[0] for tb in ("amostras", "maquina", "eventos", "erros_log"))
    con.close()
    checar(n == 0, "limpeza apaga o que passou de 7 dias")

    print(f"\n{'TUDO OK' if not falhas else str(len(falhas)) + ' FALHA(S)'}")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
