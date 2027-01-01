# -*- coding: utf-8 -*-
"""
database.py

Camada de acesso ao SQLite: get_db, close_db, init_db e migracoes.
"""
import os
import sqlite3
import logging
from flask import g

logger = logging.getLogger("painel_dvr")

BASE_DIR     = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
# HERMES_DB_PATH: so para testes (copia do banco); em producao fica vazio.
DB_PATH      = os.environ.get("HERMES_DB_PATH") or os.path.join(INSTANCE_DIR, "dvrs.db")

import hermes_config as _hc
from dvr_core.config import PORTA_HTTP_PADRAO


def conectar(timeout: float = 10):
    """Conexao avulsa (threads de fundo e codigo fora de request).
    Ponto unico para timeout e PRAGMAs por conexao: journal_mode=WAL ja e
    persistente no arquivo; synchronous=NORMAL e por conexao (seguro em WAL e
    evita um fsync por commit). row_factory fica a cargo de quem chama."""
    con = sqlite3.connect(DB_PATH, timeout=timeout)
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
        g.db.execute("PRAGMA synchronous=NORMAL")
        g.db.execute("PRAGMA busy_timeout=15000")
    return g.db


def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ---------------------------------------------------------------------------
# Helpers de migracao
# ---------------------------------------------------------------------------

def tabela_tem_coluna(db, tabela: str, coluna: str) -> bool:
    rows = db.execute(f"PRAGMA table_info({tabela})").fetchall()
    return any(r[1] == coluna for r in rows)


def adicionar_coluna_se_necessario(db, tabela: str, definicao: str):
    nome_coluna = definicao.split()[0]
    if not tabela_tem_coluna(db, tabela, nome_coluna):
        db.execute(f"ALTER TABLE {tabela} ADD COLUMN {definicao}")


def tabela_dvrs_tem_codigo_unique(db):
    rows = db.execute("PRAGMA index_list(dvrs)").fetchall()
    for row in rows:
        if row[2]:  # eh_unique
            cols = db.execute(f"PRAGMA index_info({row[1]})").fetchall()
            if [c[2] for c in cols] == ["codigo"]:
                return True
    return False


def migrar_remover_unique_codigo(db):
    if not tabela_dvrs_tem_codigo_unique(db):
        return
    logger.info("Migracao: removendo UNIQUE de dvrs.codigo")
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvrs_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo TEXT NOT NULL, ip TEXT NOT NULL,
            rtsp_port INTEGER NOT NULL DEFAULT 554,
            modelo TEXT, canais INTEGER NOT NULL,
            tipo_stream TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1,
            usuario_login TEXT, senha_principal TEXT, senhas_fallback TEXT,
            ultima_senha_valida TEXT, ultimo_sucesso_em TEXT,
            ultima_falha_auth_em TEXT,
            falhas_auth_consecutivas INTEGER NOT NULL DEFAULT 0,
            tipo_stream_detectado TEXT, modelo_detectado TEXT,
            canais_detectados INTEGER,
            status_validacao TEXT NOT NULL DEFAULT 'pendente'
        )
    """)
    db.execute("""
        INSERT INTO dvrs_new SELECT
            id, codigo, ip, rtsp_port, modelo, canais, tipo_stream, ativo,
            usuario_login, senha_principal, senhas_fallback,
            ultima_senha_valida, ultimo_sucesso_em, ultima_falha_auth_em,
            falhas_auth_consecutivas, tipo_stream_detectado, modelo_detectado,
            canais_detectados, status_validacao
        FROM dvrs
    """)
    db.execute("DROP TABLE dvrs")
    db.execute("ALTER TABLE dvrs_new RENAME TO dvrs")
    db.commit()


# ---------------------------------------------------------------------------
# init_db
# ---------------------------------------------------------------------------

def init_db():
    db = get_db()
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")

    # ------------------------------------------------------------------
    # dvrs
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvrs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo TEXT NOT NULL, ip TEXT NOT NULL,
            rtsp_port INTEGER NOT NULL DEFAULT 554,
            modelo TEXT, canais INTEGER NOT NULL,
            tipo_stream TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1,
            usuario_login TEXT, senha_principal TEXT, senhas_fallback TEXT,
            ultima_senha_valida TEXT, ultimo_sucesso_em TEXT,
            ultima_falha_auth_em TEXT,
            falhas_auth_consecutivas INTEGER NOT NULL DEFAULT 0,
            tipo_stream_detectado TEXT, modelo_detectado TEXT,
            canais_detectados INTEGER,
            status_validacao TEXT NOT NULL DEFAULT 'pendente'
        )
    """)

    for col in [
        "usuario_login TEXT", "senha_principal TEXT", "senhas_fallback TEXT",
        "ultima_senha_valida TEXT", "ultimo_sucesso_em TEXT",
        "ultima_falha_auth_em TEXT",
        "falhas_auth_consecutivas INTEGER NOT NULL DEFAULT 0",
        "tipo_stream_detectado TEXT", "modelo_detectado TEXT",
        "canais_detectados INTEGER",
        "status_validacao TEXT NOT NULL DEFAULT 'pendente'",
        "nome_local TEXT DEFAULT ''", "zona TEXT DEFAULT ''",
        "bairro TEXT DEFAULT ''", "numero_serie TEXT DEFAULT ''",
        "cliente TEXT DEFAULT ''",
        # dvr | speed_dome (camera IP PTZ sem HD) -- ver utils.TIPOS_EQUIPAMENTO_VALIDOS
        "tipo_equipamento TEXT DEFAULT 'dvr'",
        # Porta HTTP (ISAPI/RPC2/ONVIF) por equipamento. Padrao: dvr.porta_http_padrao.
        f"http_port INTEGER DEFAULT {int(PORTA_HTTP_PADRAO)}",
        # Gateway IPv4 lido do equipamento (serial_auto atualiza quando muda)
        "gateway TEXT DEFAULT ''",
    ]:
        adicionar_coluna_se_necessario(db, "dvrs", col)


    # ------------------------------------------------------------------
    # dvr_offline_relacao
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_offline_relacao (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dvr_id INTEGER NOT NULL, codigo TEXT NOT NULL,
            nome_local TEXT DEFAULT '', bairro TEXT DEFAULT '',
            zona TEXT DEFAULT '', ip TEXT DEFAULT '',
            observacao TEXT DEFAULT '', offline_desde TEXT DEFAULT '',
            fechado INTEGER DEFAULT 0, fechado_em TEXT DEFAULT '',
            sub_estado_ultimo TEXT DEFAULT '',
            falha_grupo_id INTEGER DEFAULT NULL,
            tipo_falha TEXT DEFAULT '',
            UNIQUE(dvr_id)
        )
    """)
    for col in [
        "observacao TEXT DEFAULT ''",
        "fechado INTEGER DEFAULT 0",
        "fechado_em TEXT DEFAULT ''",
        "sub_estado_ultimo TEXT DEFAULT ''",
        "falha_grupo_id INTEGER DEFAULT NULL",
        "tipo_falha TEXT DEFAULT ''",
    ]:
        adicionar_coluna_se_necessario(db, "dvr_offline_relacao", col)

    # ------------------------------------------------------------------
    # config
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS config (
            chave TEXT PRIMARY KEY, valor TEXT NOT NULL
        )
    """)

    # ------------------------------------------------------------------
    # access_users
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS access_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            telegram_user_id INTEGER NOT NULL UNIQUE,
            tipo TEXT NOT NULL CHECK(tipo IN ('admin', 'comum')),
            ativo INTEGER NOT NULL DEFAULT 1,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS access_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_user_id INTEGER NOT NULL,
            username TEXT, nome TEXT NOT NULL, setor TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pendente'
                CHECK(status IN ('pendente', 'aprovado', 'rejeitado')),
            observacao TEXT,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS access_request_notif (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL,
            admin_telegram_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            criado_em TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(request_id, admin_telegram_id)
        )
    """)

    # ------------------------------------------------------------------
    # image_bank
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS image_bank (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dvr_id INTEGER NOT NULL, codigo TEXT NOT NULL,
            canal INTEGER NOT NULL DEFAULT 1,
            categoria TEXT NOT NULL
                CHECK(categoria IN ('print_antigo', 'imagem_noturna')),
            origem TEXT NOT NULL DEFAULT 'rotina_inicial_bot',
            caminho_arquivo TEXT NOT NULL, nome_arquivo TEXT NOT NULL,
            principal INTEGER NOT NULL DEFAULT 1,
            ativo INTEGER NOT NULL DEFAULT 1,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            criado_por_user_id INTEGER, observacao TEXT,
            FOREIGN KEY(dvr_id) REFERENCES dvrs(id)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_aprendizado_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dvr_id INTEGER NOT NULL, codigo TEXT NOT NULL,
            campo_alterado TEXT NOT NULL, valor_anterior TEXT,
            valor_novo TEXT, origem TEXT NOT NULL, observacao TEXT,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # ------------------------------------------------------------------
    # dvr_monitor  (correcao: grav_falhas incluido no CREATE e no ALTER)
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_monitor (
            dvr_id INTEGER PRIMARY KEY, codigo TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '',
            detalhe_hd TEXT DEFAULT '', detalhe_datetime TEXT DEFAULT '',
            senha_ok TEXT DEFAULT '', verificado_em TEXT DEFAULT '',
            offline_desde TEXT DEFAULT '', detalhe_grav TEXT DEFAULT '',
            grav_falhas INTEGER NOT NULL DEFAULT 0,
            sub_estado TEXT DEFAULT '',
            FOREIGN KEY(dvr_id) REFERENCES dvrs(id)
        )
    """)
    for col in [
        "offline_desde TEXT DEFAULT ''",
        "detalhe_grav TEXT DEFAULT ''",
        "grav_falhas INTEGER NOT NULL DEFAULT 0",
        "sub_estado TEXT DEFAULT ''",
        "hd_erro_desde TEXT DEFAULT ''",
        # quando a checagem de gravacao AO VIVO tirou o DVR do DESCONFIGURADO:
        # medicao do diagnostico mais velha que isto nao vale (ver monitor)
        "grav_vivo_ok_em TEXT DEFAULT ''",
    ]:
        adicionar_coluna_se_necessario(db, "dvr_monitor", col)

    # ------------------------------------------------------------------
    # dvr_monitor_hist  (snapshots para o grafico de area do dashboard)
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_monitor_hist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_em TEXT NOT NULL,
            online INTEGER NOT NULL DEFAULT 0,
            offline INTEGER NOT NULL DEFAULT 0,
            ping_alto INTEGER NOT NULL DEFAULT 0,
            erro_hd INTEGER NOT NULL DEFAULT 0,
            desconfigurado INTEGER NOT NULL DEFAULT 0,
            outros INTEGER NOT NULL DEFAULT 0
        )
    """)

    # ------------------------------------------------------------------
    # dvr_diagnostico_struct
    # Estado atual por DVR coletado pela thread de 2h.
    # Upsert por dvr_id — sempre 1 linha por DVR.
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_diagnostico_struct (
            dvr_id INTEGER PRIMARY KEY,
            codigo TEXT NOT NULL,
            verificado_em TEXT DEFAULT '',

            canais_total INTEGER DEFAULT 0,
            canais_ativos INTEGER DEFAULT 0,
            canais_ignorados INTEGER DEFAULT 0,
            cameras_sem_sinal INTEGER DEFAULT 0,

            gravando_hoje INTEGER DEFAULT 0,
            gravando_3dias INTEGER DEFAULT 0,
            canais_desconfig TEXT DEFAULT '',
            canais_intermitentes TEXT DEFAULT '',

            hd_capacidade_gb REAL DEFAULT 0.0,
            hd_livre_gb REAL DEFAULT 0.0,
            hd_uso_pct REAL DEFAULT 0.0,
            hd_status TEXT DEFAULT '',

            firmware TEXT DEFAULT '',
            build_fw TEXT DEFAULT '',
            serial TEXT DEFAULT '',

            erro_coleta TEXT DEFAULT '',
            hd_evento TEXT DEFAULT '',
            hd_evento_em TEXT DEFAULT '',
            hd_cap_anterior REAL DEFAULT 0.0,

            FOREIGN KEY(dvr_id) REFERENCES dvrs(id)
        )
    """)
    for col in [
        "canais_total INTEGER DEFAULT 0",
        "canais_ativos INTEGER DEFAULT 0",
        "canais_ignorados INTEGER DEFAULT 0",
        "cameras_sem_sinal INTEGER DEFAULT 0",
        "gravando_hoje INTEGER DEFAULT 0",
        "gravando_3dias INTEGER DEFAULT 0",
        "canais_desconfig TEXT DEFAULT ''",
        "canais_intermitentes TEXT DEFAULT ''",
        "hd_capacidade_gb REAL DEFAULT 0.0",
        "hd_livre_gb REAL DEFAULT 0.0",
        "hd_uso_pct REAL DEFAULT 0.0",
        "hd_status TEXT DEFAULT ''",
        "firmware TEXT DEFAULT ''",
        "build_fw TEXT DEFAULT ''",
        "serial TEXT DEFAULT ''",
        "erro_coleta TEXT DEFAULT ''",
        "hd_evento TEXT DEFAULT ''",
        "hd_evento_em TEXT DEFAULT ''",
        "hd_cap_anterior REAL DEFAULT 0.0",
    ]:
        adicionar_coluna_se_necessario(db, "dvr_diagnostico_struct", col)

    # ------------------------------------------------------------------
    # dvr_camera_hist
    # Historico de cameras inoperantes com duracao e status de atendimento.
    # Uma linha por ocorrencia (abertura / fechamento).
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_camera_hist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dvr_id INTEGER NOT NULL,
            codigo TEXT NOT NULL,
            canal INTEGER NOT NULL,
            dt_inicio TEXT NOT NULL,
            dt_fim TEXT DEFAULT NULL,
            duracao_horas REAL DEFAULT NULL,
            status_atend TEXT NOT NULL DEFAULT 'pendente'
                CHECK(status_atend IN ('pendente', 'programado', 'concluido')),
            dt_agendamento TEXT DEFAULT NULL,
            observacao TEXT DEFAULT '',
            criado_em TEXT DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(dvr_id) REFERENCES dvrs(id)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_dvr_camera_hist_dvr_aberto
        ON dvr_camera_hist(dvr_id, dt_fim)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_dvr_camera_hist_atend
        ON dvr_camera_hist(status_atend, dt_fim)
    """)

    # ------------------------------------------------------------------
    # dvr_falha_grupo
    # Evento de falha coletiva por infraestrutura / zona / cliente.
    # Tipos: GERAL | REDE_COMPARTILHADA | ZONA | CLIENTE
    # grupo: nome do grupo (ex: "Rede A", "NORTE", "CLIENTE X")
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_falha_grupo (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tipo TEXT NOT NULL
                CHECK(tipo IN ('GERAL','REDE_COMPARTILHADA','ZONA','CLIENTE')),
            grupo TEXT NOT NULL,
            pct_afetado REAL NOT NULL DEFAULT 0.0,
            dvrs_afetados INTEGER NOT NULL DEFAULT 0,
            dvrs_total_grupo INTEGER NOT NULL DEFAULT 0,
            dt_inicio TEXT NOT NULL,
            dt_fim TEXT DEFAULT NULL,
            duracao_horas REAL DEFAULT NULL,
            ativo INTEGER NOT NULL DEFAULT 1,
            criado_em TEXT DEFAULT (datetime('now','localtime'))
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_dvr_falha_grupo_ativo
        ON dvr_falha_grupo(ativo, dt_inicio)
    """)

    # ------------------------------------------------------------------
    # dvr_ranking_eventos
    # Contadores históricos por DVR para o painel de rankings.
    # Incrementados pelo monitor e pelo diagnóstico — nunca decrementam.
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_ranking_eventos (
            dvr_id               INTEGER PRIMARY KEY,
            offline_count        INTEGER NOT NULL DEFAULT 0,
            hd_troca_count       INTEGER NOT NULL DEFAULT 0,
            data_hora_count      INTEGER NOT NULL DEFAULT 0,
            desconfigurado_count INTEGER NOT NULL DEFAULT 0,
            ultima_hd_troca_em   TEXT DEFAULT '',
            ultima_data_hora_em  TEXT DEFAULT '',
            FOREIGN KEY(dvr_id) REFERENCES dvrs(id)
        )
    """)
    for col in [
        "offline_count INTEGER NOT NULL DEFAULT 0",
        "hd_troca_count INTEGER NOT NULL DEFAULT 0",
        "data_hora_count INTEGER NOT NULL DEFAULT 0",
        "desconfigurado_count INTEGER NOT NULL DEFAULT 0",
        "ultima_hd_troca_em TEXT DEFAULT ''",
        "ultima_data_hora_em TEXT DEFAULT ''",
    ]:
        adicionar_coluna_se_necessario(db, "dvr_ranking_eventos", col)

    # colunas de data/hora em dvr_diagnostico_struct
    for col in [
        "data_hora_status TEXT DEFAULT ''",
        "data_hora_diff_seg INTEGER DEFAULT -1",
    ]:
        adicionar_coluna_se_necessario(db, "dvr_diagnostico_struct", col)

    # lista JSON dos canais sem sinal (ex.: "[2, 4]"); '' = ainda nao coletado
    adicionar_coluna_se_necessario(db, "dvr_diagnostico_struct", "canais_sem_sinal_json TEXT DEFAULT ''")

    # ------------------------------------------------------------------
    # Disponibilidade de gravacoes (dias retidos no HD)
    # dias_gravacao      = maior entre os canais sondados (profundidade do HD)
    # dias_gravacao_min  = pior canal (canal recem-instalado tem menos dias)
    # dias_efetivo       = valor usado na classificacao; igual a dias_gravacao
    #                      quando o HD ja deu a volta, projetado quando nao deu
    # gravacao_classe    = CONFORME|REGULAR|ALERTA|CRITICO|EM_FORMACAO|SEM_DADOS|N/A
    # gravacao_projetado = 1 quando a classe veio da projecao (HD enchendo)
    # -1 em qualquer coluna de dias = nao coletado
    # ------------------------------------------------------------------
    for col in [
        "dias_gravacao INTEGER DEFAULT -1",
        "dias_gravacao_min INTEGER DEFAULT -1",
        "dias_gravacao_efetivo INTEGER DEFAULT -1",
        "gravacao_classe TEXT DEFAULT ''",
        "gravacao_projetado INTEGER DEFAULT 0",
        "gravacao_aprox INTEGER DEFAULT 0",
        "gravacao_desde TEXT DEFAULT ''",
        "gravacao_motivo TEXT DEFAULT ''",
        "gravacao_verificado_em TEXT DEFAULT ''",
    ]:
        adicionar_coluna_se_necessario(db, "dvr_diagnostico_struct", col)

    # ------------------------------------------------------------------
    # dvr_retencao_hist
    # Uma linha por DVR por dia (upsert). Serve para tendencia: queda de
    # retencao (30 -> 18 -> 9 dias) costuma anteceder falha de HD.
    # Guarda o uso do HD do momento da medicao — sem ele nao se distingue
    # retencao curta de HD que ainda estava enchendo.
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS dvr_retencao_hist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dvr_id INTEGER NOT NULL,
            codigo TEXT NOT NULL,
            dia TEXT NOT NULL,
            dias_gravacao INTEGER DEFAULT -1,
            dias_gravacao_min INTEGER DEFAULT -1,
            dias_efetivo INTEGER DEFAULT -1,
            classe TEXT DEFAULT '',
            projetado INTEGER DEFAULT 0,
            hd_uso_pct REAL DEFAULT 0.0,
            hd_capacidade_gb REAL DEFAULT 0.0,
            registrado_em TEXT DEFAULT '',
            UNIQUE(dvr_id, dia),
            FOREIGN KEY(dvr_id) REFERENCES dvrs(id)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_dvr_retencao_hist_dvr_dia
        ON dvr_retencao_hist(dvr_id, dia)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_dvr_retencao_hist_dia
        ON dvr_retencao_hist(dia)
    """)

    # clientes: o banco de instalacao nova nao tinha a tabela (/novo e /clientes davam 500)
    db.execute("CREATE TABLE IF NOT EXISTS clientes (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL UNIQUE)")
    adicionar_coluna_se_necessario(db, "dvrs", "cliente_id INTEGER")

    # dvr_canal_pb: canais preto e branco (camera presa no IR) -- app/pb_auto.py
    from .pb_auto import garantir_tabela as _garantir_pb
    _garantir_pb(db)

    # ------------------------------------------------------------------
    # Indices gerais
    # ------------------------------------------------------------------
    db.execute("CREATE INDEX IF NOT EXISTS idx_dvrs_ip ON dvrs(ip)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_dvrs_codigo ON dvrs(codigo)")
    # dvr_monitor: status e offline_desde são as colunas mais filtradas do sistema
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_dvr_monitor_status "
        "ON dvr_monitor(status)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_dvr_monitor_offline "
        "ON dvr_monitor(offline_desde)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_access_users_telegram "
        "ON access_users(telegram_user_id)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_image_bank_lookup "
        "ON image_bank(codigo, categoria, principal, ativo)"
    )

    # ------------------------------------------------------------------
    # access_users — colunas opcionais
    # ------------------------------------------------------------------
    for col in [
        "ultimo_acesso TEXT DEFAULT ''",
        'access_days TEXT DEFAULT ""',
        'access_start TEXT DEFAULT ""',
        'access_end TEXT DEFAULT ""',
        "topologia INTEGER NOT NULL DEFAULT 0",   # modulo Topologia do bot (admin sempre tem)
    ]:
        adicionar_coluna_se_necessario(db, "access_users", col)

    # ------------------------------------------------------------------
    # config — valores padrao
    # ------------------------------------------------------------------
    # Sem senha padrao: cadastre as senhas globais em Configuracoes.
    _acesso = _hc.acesso_bot_padrao()
    for chave, valor in [
        ("global_user", "admin"), ("global_passwords", ""),
        ("access_timezone", _acesso["access_timezone"]),
        ("access_weekdays_only", _acesso["access_weekdays_only"]),
        ("access_start_time", _acesso["access_start_time"]),
        ("access_end_time", _acesso["access_end_time"]),
        ("stream_habilitado", "0"),
        ("stream_max_conexoes", "4"),
    ]:
        db.execute(
            "INSERT OR IGNORE INTO config (chave, valor) VALUES (?, ?)",
            (chave, valor)
        )

    # ------------------------------------------------------------------
    # painel_users
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS painel_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE, senha_hash TEXT NOT NULL,
            nivel INTEGER NOT NULL DEFAULT 1,
            ativo INTEGER NOT NULL DEFAULT 1,
            criado_em TEXT DEFAULT (datetime('now','localtime'))
        )
    """)
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_painel_users_username "
        "ON painel_users(username)"
    )

    # ------------------------------------------------------------------
    # audit_log
    # ------------------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            usuario TEXT NOT NULL DEFAULT '', ip TEXT NOT NULL DEFAULT '',
            acao TEXT NOT NULL, detalhe TEXT DEFAULT ''
        )
    """)

    # ------------------------------------------------------------------
    # Migracao: is_admin -> nivel em painel_users
    # ------------------------------------------------------------------
    cols = [r["name"] for r in db.execute("PRAGMA table_info(painel_users)").fetchall()]
    if "is_admin" in cols and "nivel" not in cols:
        db.execute("ALTER TABLE painel_users ADD COLUMN nivel INTEGER NOT NULL DEFAULT 2")
        db.execute("UPDATE painel_users SET nivel = CASE WHEN is_admin = 1 THEN 2 ELSE 0 END")
        db.execute("UPDATE painel_users SET nivel = 3 WHERE username = 'admin'")
        logger.info("Migracao painel_users: is_admin -> nivel aplicada.")
    elif "nivel" in cols:
        db.execute("UPDATE painel_users SET nivel = 3 WHERE username = 'admin' AND nivel < 3")

    # Seguranca: senhas antigas em texto puro no log de aprendizado -> mascara.
    # Idempotente (valor ja mascarado "abc*****" nao muda). Irreversivel de
    # proposito: a senha real fica so cifrada em dvrs.
    try:
        from .utils import CAMPOS_SENHA_LOG, mascarar_senha_log
        marcas = ",".join("?" * len(CAMPOS_SENHA_LOG))
        rows = db.execute(
            f"SELECT id, valor_anterior, valor_novo FROM dvr_aprendizado_log "
            f"WHERE campo_alterado IN ({marcas})", tuple(CAMPOS_SENHA_LOG)).fetchall()
        n = 0
        for r in rows:
            va, vn = r["valor_anterior"] or "", r["valor_novo"] or ""
            ma, mn = mascarar_senha_log(va), mascarar_senha_log(vn)
            if (ma, mn) != (va, vn):
                db.execute("UPDATE dvr_aprendizado_log SET valor_anterior=?, valor_novo=? "
                           "WHERE id=?", (ma, mn, r["id"]))
                n += 1
        if n:
            logger.info("Seguranca: %d linha(s) do log de aprendizado com senha mascaradas.", n)
    except Exception as e:
        logger.warning("Seguranca: falha ao mascarar senhas do log de aprendizado: %s", e)

    # Limpeza idempotente: estado operacional de DVR que ja nao existe
    # (excluidos antes de excluir_dvr passar a limpar essas tabelas).
    db.execute("DELETE FROM dvr_monitor WHERE dvr_id NOT IN (SELECT id FROM dvrs)")
    db.execute("DELETE FROM dvr_offline_relacao WHERE dvr_id NOT IN (SELECT id FROM dvrs)")

    # Fase 4: estado e comandos das rotinas de fundo (painel <-> Hermes-Worker)
    from .worker_estado import garantir_tabelas
    garantir_tabelas(db)

    db.commit()
    migrar_remover_unique_codigo(db)
    migrar_caminhos_imagens_relativos(db)
    migrar_sincronizar_cliente_texto(db)

    # Criptografar senhas em plaintext existentes (idempotente)
    try:
        from .crypto import migrar_senhas_dvr
        migrar_senhas_dvr(DB_PATH)
    except Exception as e:
        logger.warning("init_db: migração de senhas Fernet falhou: %s", e)


def migrar_sincronizar_cliente_texto(db):
    """
    Sincroniza dvrs.cliente (TEXT) a partir de dvrs.cliente_id (FK).

    Executa uma vez por restart, mas é idempotente:
    só atualiza linhas onde cliente_id está preenchido e
    o nome do cliente difere do que está salvo no campo TEXT.
    Corrige registros editados antes da correção do bug.
    """
    try:
        # Verifica se a coluna cliente_id existe (pode não existir em instâncias antigas)
        cols = [r[1] for r in db.execute("PRAGMA table_info(dvrs)").fetchall()]
        if "cliente_id" not in cols:
            return

        atualizados = db.execute("""
            UPDATE dvrs
            SET cliente = (SELECT nome FROM clientes WHERE id = dvrs.cliente_id)
            WHERE cliente_id IS NOT NULL
              AND (
                cliente IS NULL OR cliente = ''
                OR cliente != (SELECT nome FROM clientes WHERE id = dvrs.cliente_id)
              )
        """).rowcount
        db.commit()
        if atualizados:
            logger.info(
                "Migração cliente_texto: %d DVR(s) com campo cliente sincronizado via cliente_id.",
                atualizados,
            )
    except Exception as e:
        logger.warning("migrar_sincronizar_cliente_texto: %s", e)


def migrar_caminhos_imagens_relativos(db):
    """
    Converte caminho_arquivo absolutos para relativos (ao IMAGE_BANK_DIR).

    Executa uma unica vez -- registra conclusao em config.migr_image_paths_v1.
    Extrai a parte do path apos "image_bank/" independente do prefixo anterior,
    tornando os registros portaveis entre maquinas e usuarios do Windows.
    """
    import os as _os

    ja_feito = db.execute(
        "SELECT valor FROM config WHERE chave = 'migr_image_paths_v1'"
    ).fetchone()
    if ja_feito:
        return

    rows = db.execute("SELECT id, caminho_arquivo FROM image_bank").fetchall()
    atualizados = 0
    for row in rows:
        cam = (row["caminho_arquivo"] or "").strip()
        if not cam or not _os.path.isabs(cam):
            continue
        partes = cam.replace("\\", "/").split("/")
        try:
            idx = next(i for i, p in enumerate(partes) if p.lower() == "image_bank")
            rel = _os.path.join(*partes[idx + 1:])
            db.execute(
                "UPDATE image_bank SET caminho_arquivo = ? WHERE id = ?",
                (rel, row["id"]),
            )
            atualizados += 1
        except (StopIteration, TypeError, ValueError):
            pass

    if atualizados:
        logger.info("Migracao imagens: %d caminhos atualizados para relativos.", atualizados)
    db.execute("INSERT OR REPLACE INTO config (chave, valor) VALUES ('migr_image_paths_v1', '1')")
    db.commit()

