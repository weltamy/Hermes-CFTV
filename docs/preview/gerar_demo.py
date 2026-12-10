"""Cria o banco de DEMONSTRACAO (dados 100% ficticios) usado nas capturas do README (docs/preview/*.png).

    python docs/preview/gerar_demo.py            # cria instance/demo.db

Depois, para navegar no painel de demonstracao:
    HERMES_DB_PATH=instance/demo.db HERMES_THREADS=worker python wsgi.py
    usuario: demo  senha: demo

Nenhum dado aqui vem de equipamento real: IPs sao da faixa de documentacao
(RFC 5737), nomes, clientes e seriais sao inventados.
"""
import os, random, sqlite3, sys
from datetime import datetime, timedelta

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB = os.path.join(RAIZ, "instance", "demo.db")
sys.path.insert(0, RAIZ)
os.environ["HERMES_DB_PATH"] = DB
os.environ["HERMES_THREADS"] = "worker"
os.environ.setdefault("FLASK_SECRET_KEY", "demo-nao-usar-em-producao")
os.environ.setdefault("PANEL_API_TOKEN", "demo")

random.seed(2026)
AGORA = datetime.now().replace(microsecond=0)
fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")

CLIENTES = ["CLIENTE ALFA", "CLIENTE BETA", "CLIENTE GAMA", "CLIENTE DELTA"]
ZONAS = ["CENTRO", "LESTE", "NORTE", "OESTE", "SUL"]
BAIRROS = ["Jardim das Flores", "Vila Nova", "Centro Histórico", "Parque Industrial",
           "Bela Vista", "Santa Luzia", "Alto do Morro", "Porto Velho", "Lago Azul"]
LOCAIS = ["Escola Municipal", "Unidade de Saúde", "Praça", "Terminal", "Biblioteca",
          "Centro Esportivo", "Mercado", "Creche", "Sede Administrativa", "Parque"]
MODELOS = [("DS-7208HGHI-M1/CVBS", "hikvision", 8), ("iDS-7216HGHI-M1/CVBS", "hikvision", 16),
           ("DS-7204HGHI-K1/CVBS", "hikvision", 4), ("MHDX 3108-C", "intelbras", 8),
           ("MHDX 3116-C", "intelbras", 16), ("IPX-NVR3008DP", "onvif", 8)]
STATUS = (["ONLINE"] * 72 + ["OFFLINE"] * 8 + ["PING ALTO"] * 3 + ["ERRO DE HD"] * 5
          + ["ERRO DE DATA/HORA"] * 3 + ["DESCONFIGURADO"] * 4)


def criar():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    if os.path.exists(DB):
        os.remove(DB)
    from app import create_app
    import bcrypt
    app = create_app()
    db = sqlite3.connect(DB)
    db.execute("DELETE FROM painel_users")
    db.execute("INSERT INTO painel_users(username, senha_hash, nivel) VALUES(?,?,3)",
               ("demo", bcrypt.hashpw(b"demo", bcrypt.gensalt()).decode()))
    for nome in CLIENTES:
        try:
            db.execute("INSERT INTO clientes(nome) VALUES(?)", (nome,))
        except sqlite3.Error:
            pass
    n = 0
    for base in range(101, 196):
        for kit in ("A", "B")[: random.choice((1, 1, 2))]:
            n += 1
            modelo, tipo, canais = random.choice(MODELOS)
            codigo = f"{base} - {kit}"
            ip = f"192.0.2.{n}" if n < 250 else f"198.51.100.{n - 249}"
            cur = db.execute(
                "INSERT INTO dvrs(codigo, ip, modelo, canais, tipo_stream, ativo, nome_local, zona,"
                " bairro, cliente, numero_serie, status_validacao, tipo_stream_detectado,"
                " modelo_detectado, canais_detectados, http_port)"
                " VALUES(?,?,?,?,?,1,?,?,?,?,?,'validado',?,?,?,8080)",
                (codigo, ip, modelo, canais, tipo, f"{random.choice(LOCAIS)} {base}",
                 random.choice(ZONAS), random.choice(BAIRROS), random.choice(CLIENTES),
                 f"DEMO{base:04d}{kit}{random.randint(100000, 999999)}", tipo, modelo, canais))
            dvr_id = cur.lastrowid
            st = random.choice(STATUS)
            off = fmt(AGORA - timedelta(hours=random.randint(2, 90))) if st in ("OFFLINE", "PING ALTO") else ""
            db.execute(
                "INSERT INTO dvr_monitor(dvr_id, codigo, status, detalhe_hd, detalhe_datetime, senha_ok,"
                " verificado_em, offline_desde) VALUES(?,?,?,?,?,?,?,?)",
                (dvr_id, codigo, st, "erro (hdd1)" if "HD" in st else "ok (hdd1)",
                 "diferenca de 2h14" if "DATA" in st else "ok", "sen*****",
                 fmt(AGORA - timedelta(minutes=random.randint(1, 14))), off))
            sem_sinal = random.choice([0] * 6 + [1, 1, 2])
            cap = random.choice([1000.0, 2000.0, 4000.0])
            uso = round(random.uniform(55, 99), 1)
            dias = random.choice([12, 18, 25, 31, 33, 40, 7, 4])
            classe = "CONFORME" if dias >= 30 else ("REGULAR" if dias >= 15 else ("ALERTA" if dias >= 7 else "CRITICO"))
            db.execute(
                "INSERT INTO dvr_diagnostico_struct(dvr_id, codigo, verificado_em, canais_total,"
                " canais_ativos, canais_ignorados, cameras_sem_sinal, gravando_hoje, gravando_3dias,"
                " hd_capacidade_gb, hd_livre_gb, hd_uso_pct, hd_status, firmware, serial,"
                " data_hora_status, dias_gravacao, dias_gravacao_min, dias_gravacao_efetivo,"
                " gravacao_classe, gravacao_verificado_em, canais_sem_sinal_json)"
                " VALUES(?,?,?,?,?,0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (dvr_id, codigo, fmt(AGORA - timedelta(minutes=random.randint(5, 110))), canais,
                 canais - sem_sinal, sem_sinal, canais - sem_sinal, canais - sem_sinal, cap,
                 round(cap * (100 - uso) / 100, 1), uso, "erro" if "HD" in st else "ok",
                 "V4.70.160", f"DEMO-{dvr_id:05d}", "erro" if "DATA" in st else "ok",
                 dias, max(1, dias - 3), dias, classe, fmt(AGORA - timedelta(hours=3)),
                 str(list(range(1, sem_sinal + 1))) if sem_sinal else "[]"))
            for c in range(1, sem_sinal + 1):
                db.execute("INSERT INTO dvr_camera_hist(dvr_id, codigo, canal, dt_inicio, status_atend)"
                           " VALUES(?,?,?,?,?)", (dvr_id, codigo, c,
                           fmt(AGORA - timedelta(days=random.randint(1, 20))),
                           random.choice(["pendente", "programado"])))
            db.execute("INSERT INTO dvr_ranking_eventos(dvr_id, offline_count, hd_troca_count,"
                       " data_hora_count, desconfigurado_count) VALUES(?,?,?,?,?)",
                       (dvr_id, random.randint(0, 9), random.choice([0, 0, 0, 1]),
                        random.randint(0, 3), random.randint(0, 2)))
            for d in range(30):
                dia = (AGORA - timedelta(days=d)).strftime("%Y-%m-%d")
                db.execute("INSERT OR IGNORE INTO dvr_retencao_hist(dvr_id, codigo, dia, dias_gravacao,"
                           " dias_gravacao_min, dias_efetivo, classe, hd_uso_pct, hd_capacidade_gb,"
                           " registrado_em) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (dvr_id, codigo, dia, dias, max(1, dias - 3), dias, classe, uso, cap, dia + " 12:00:00"))
    # historico do grafico do dashboard: 7 dias, a cada 15 min
    t = AGORA - timedelta(days=7)
    while t <= AGORA:
        on = int(n * random.uniform(0.80, 0.88))
        resto = n - on
        db.execute("INSERT INTO dvr_monitor_hist(snapshot_em, online, offline, ping_alto, erro_hd,"
                   " desconfigurado, outros) VALUES(?,?,?,?,?,?,?)",
                   (fmt(t), on, int(resto * .5), int(resto * .15), int(resto * .2), int(resto * .1),
                    resto - int(resto * .5) - int(resto * .15) - int(resto * .2) - int(resto * .1)))
        t += timedelta(minutes=15)
    db.commit()
    db.close()
    print(f"banco de demonstracao: {DB} ({n} DVRs ficticios)")
    return app


if __name__ == "__main__":
    criar()
