# -*- coding: utf-8 -*-
"""
utils.py

Funcoes auxiliares puras: limpeza de texto, parse, validacao, exportacao JSON,
imagens e acesso ao bot. Sem dependencia de app ou blueprints.
"""
import os
import json
import ntpath
import hashlib
import socket
import tempfile
import threading
import time
import ipaddress
import logging
from datetime import datetime
from typing import Any

from .crypto import enc, dec

from flask import request, url_for, g
from flask_login import current_user
from werkzeug.utils import secure_filename

from .database import get_db, DB_PATH
import hermes_config as _hc
from dvr_core.config import PORTA_HTTP_PADRAO as _PORTA_HTTP_PADRAO
from dvr_core import marcas as _marcas

logger = logging.getLogger("hermes")

BASE_DIR     = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
STORAGE_DIR  = os.path.join(BASE_DIR, "storage")
IMAGE_BANK_DIR = os.path.join(STORAGE_DIR, "image_bank")
# Noturnas: so registro, fora do acervo e do backup (backup_hermes.py) desde 23/12/2026
NOTURNAS_DIR   = os.path.join(STORAGE_DIR, "imagens_noturnas")
JSON_PATH    = os.path.join(BASE_DIR, "saida_bot.json")

TIPOS_STREAM_VALIDOS         = set(_marcas.MARCAS)   # registro de marcas (dvr_core/marcas.py)

# Tipo de equipamento. "speed_dome" = camera IP PTZ: fala ISAPI como um DVR,
# abre stream, mas NAO tem HD nem cartao -- a checagem de HD/gravacao e pulada
# (senao o <hddList> vazio virava "ERRO DE HD" permanente) e o player mostra
# os controles PTZ.
TIPOS_EQUIPAMENTO_VALIDOS    = {"dvr", "speed_dome"}
TIPOS_SEM_ARMAZENAMENTO      = {"speed_dome"}
# Prefixos de modelo usados na autodeteccao quando o campo vem vazio
# (linhas Hikvision de speed dome / PTZ).
MODELOS_SPEED_DOME_PREFIXOS  = ("DS-2DE", "DS-2DF", "DS-2SE", "DS-2AE",
                                "DS-2DY", "DS-2TD", "DS-2PT")

# Porta HTTP: dvr.porta_http_padrao (hermes.toml). Excecao de porta, quando
# houver, e por tipo_equipamento (speed_dome), nao por marca.
# Ver dvr_core.config.PORTA_HTTP_POR_TIPO_EQUIP.
PORTA_HTTP_PADRAO            = _PORTA_HTTP_PADRAO
PORTA_HTTP_POR_TIPO          = {}

CATEGORIAS_IMAGEM            = {"print_antigo", "imagem_noturna"}
EXTENSOES_IMAGEM_PERMITIDAS  = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
ORIGENS_IMAGEM               = {
    "rotina_inicial_bot", "captura_manual_admin",
    "captura_manual_admin_historico", "captura_manual_admin_noturna",
    "indexacao_manual_admin", "preencher_noturnas_inicial",
    "preencher_historico_inicial",
    # repovoar_prints.py -- recaptura no formato 640x360 substituindo o achatado
    "repovoamento_formato",
    # repovoar_noturnas.py -- idem para a imagem noturna
    "repovoamento_noturna",
}
ITENS_POR_PAGINA             = 20
MAX_IMAGENS_POR_CODIGO_CATEGORIA = 3
LOG_DIR  = os.path.join(BASE_DIR, "logs")
LOG_PATH = os.path.join(LOG_DIR, "painel.log")


def garantir_pastas():
    for pasta in [
        os.path.join(BASE_DIR, "instance"),
        LOG_DIR,
        STORAGE_DIR,
        IMAGE_BANK_DIR,
        os.path.join(IMAGE_BANK_DIR, "print_antigo"),
        os.path.join(BASE_DIR, "templates"),
    ]:
        os.makedirs(pasta, exist_ok=True)


# ---------------------------------------------------------------------------
# Texto / tipo
# ---------------------------------------------------------------------------

def texto_limpo(valor: Any, padrao: str = "") -> str:
    if valor is None:
        return padrao
    return str(valor).strip()


def upper_limpo(valor: Any, padrao: str = "") -> str:
    if valor is None:
        return padrao
    return str(valor).strip().upper()


def to_int(valor: Any, padrao: int) -> int:
    try:
        if valor in (None, ""):
            return padrao
        return int(valor)
    except Exception:
        return padrao


def to_int_seguro(valor: Any, padrao: int) -> int:
    return to_int(valor, padrao)


def parse_senhas(valor: str):
    if not valor:
        return []
    bruto = str(valor).replace(";", "\n").replace(",", "\n")
    itens = [x.strip() for x in bruto.splitlines()]
    return [x for x in itens if x]


def normalizar_tipo_stream(valor: str) -> str:
    return _marcas.normalizar(texto_limpo(valor))


def modelo_e_speed_dome(modelo: str) -> bool:
    """True se o modelo casa com uma linha conhecida de speed dome/PTZ."""
    m = texto_limpo(modelo).upper()
    return bool(m) and m.startswith(MODELOS_SPEED_DOME_PREFIXOS)


def normalizar_tipo_equipamento(valor: str, modelo: str = "") -> str:
    """
    Normaliza o tipo de equipamento. Campo explicito manda; se vier vazio,
    autodetecta pelo modelo (DS-2DE*, DS-2DF*, ...). Default: "dvr".
    """
    tipo = texto_limpo(valor).lower()
    if tipo in TIPOS_EQUIPAMENTO_VALIDOS:
        return tipo
    return "speed_dome" if modelo_e_speed_dome(modelo) else "dvr"


def sem_armazenamento(tipo_equipamento: str) -> bool:
    """True para equipamentos que nao possuem HD/cartao (nao checar HD)."""
    return texto_limpo(tipo_equipamento).lower() in TIPOS_SEM_ARMAZENAMENTO


def porta_http_de(tipo_stream: str, padrao: int = PORTA_HTTP_PADRAO) -> int:
    """
    Porta HTTP correta para a familia do equipamento.
    Use SEMPRE isto em vez de um numero de porta cru.
    """
    return PORTA_HTTP_POR_TIPO.get((tipo_stream or "").lower(), padrao)


def validar_hora_hhmm(valor: str) -> bool:
    txt = texto_limpo(valor)
    try:
        h, m = txt.split(":")
        return 0 <= int(h) <= 23 and 0 <= int(m) <= 59
    except Exception:
        return False


def dvr_online(ip: str, porta: int, timeout: int = 3) -> bool:
    try:
        with socket.create_connection((ip, porta), timeout=timeout):
            return True
    except OSError:
        return False


def next_seguro(valor) -> str:
    """So caminho relativo do proprio painel. Bloqueia open redirect:
    '//site.com', '/\\site.com', 'http://...', 'javascript:...'."""
    v = str(valor or "").strip()
    if (not v.startswith("/") or v.startswith("//") or v.startswith("/\\")
            or "\\" in v or ":" in v.split("?", 1)[0]):
        return ""
    return v


def obter_next_padrao():
    return next_seguro(request.values.get("next")) or url_for("dvrs.index")


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------

def _audit(acao, detalhe=""):
    try:
        usuario = current_user.username if current_user.is_authenticated else "sistema"
        ip      = request.remote_addr or ""
        db      = get_db()
        db.execute(
            "INSERT INTO audit_log (usuario, ip, acao, detalhe) VALUES (?, ?, ?, ?)",
            (usuario, ip, acao, detalhe),
        )
        db.commit()
    except Exception as e:
        logger.warning("audit_log falhou: %s", e)


# ---------------------------------------------------------------------------
# Config / access control payload
# ---------------------------------------------------------------------------

def obter_config(db=None):
    db   = db if db is not None else get_db()
    rows = db.execute("SELECT chave, valor FROM config").fetchall()
    data = {r["chave"]: r["valor"] for r in rows}
    ac   = _hc.acesso_bot_padrao()
    return {
        "global_user":         data.get("global_user", "admin"),
        "global_passwords":    data.get("global_passwords", ""),
        "access_timezone":     data.get("access_timezone", ac["access_timezone"]),
        "access_weekdays_only":data.get("access_weekdays_only", ac["access_weekdays_only"]),
        "access_start_time":   data.get("access_start_time", ac["access_start_time"]),
        "access_end_time":     data.get("access_end_time", ac["access_end_time"]),
        "stream_habilitado":   data.get("stream_habilitado", "0"),
        "stream_max_conexoes": data.get("stream_max_conexoes", "4"),
    }


def obter_usuarios_acesso(db=None):
    db = db if db is not None else get_db()
    return db.execute(
        """
        SELECT id, nome, telegram_user_id, tipo, ativo, criado_em,
               access_days, access_start, access_end, ultimo_acesso, topologia
        FROM access_users
        ORDER BY CASE WHEN tipo='admin' THEN 0 ELSE 1 END, nome COLLATE NOCASE
        """
    ).fetchall()


def obter_access_control_payload(db=None):
    cfg      = obter_config(db)
    usuarios = obter_usuarios_acesso(db)
    admins, permitidos, schedules = [], [], {}

    operadores, topologia = [], []
    for u in usuarios:
        if not u["ativo"]:
            continue
        uid = int(u["telegram_user_id"])
        if u["topologia"] or u["tipo"] == "admin":
            topologia.append(uid)
        if u["tipo"] == "admin":
            admins.append(uid)
        elif u["tipo"] == "operador":
            operadores.append(uid)
            permitidos.append(uid)  # operador também está em allowed (respeita horário)
        else:
            permitidos.append(uid)
        days  = texto_limpo(u["access_days"]  or "")
        start = texto_limpo(u["access_start"] or "")
        end   = texto_limpo(u["access_end"]   or "")
        if days or start or end:
            schedules[str(uid)] = {"days": days, "start": start, "end": end}

    ac = _hc.acesso_bot_padrao()
    return {
        "timezone":          texto_limpo(cfg.get("access_timezone"), ac["access_timezone"]),
        "weekdays_only":     str(cfg.get("access_weekdays_only", ac["access_weekdays_only"])) == "1",
        "start_time":        texto_limpo(cfg.get("access_start_time"), ac["access_start_time"]),
        "end_time":          texto_limpo(cfg.get("access_end_time"), ac["access_end_time"]),
        "admin_user_ids":    sorted(set(admins)),
        "operador_user_ids": sorted(set(operadores)),
        "allowed_user_ids":  sorted(set(permitidos)),
        "topologia_user_ids": sorted(set(topologia)),
        "user_schedules":    schedules,
    }


# ---------------------------------------------------------------------------
# JSON export
# ---------------------------------------------------------------------------

_JSON_LOCK = threading.Lock()
_JSON_ULTIMO_HASH = {}   # caminho -> md5 do ultimo conteudo gravado


def escrever_json_atomico(caminho: str, payload: dict):
    """
    Grava via tmp + os.replace. Lock: exportar_json e o exportador do
    serial_auto rodam em threads diferentes do mesmo processo. tmp unico por
    escrita. Retry: no Windows os.replace da PermissionError se outra thread
    (workers do monitor lendo o JSON) estiver com o arquivo aberto no instante.
    """
    # Sem indent (arquivo ~40% menor, parse mais rapido). Conteudo identico ao
    # ultimo gravado -> nao grava: o mtime nao muda e o cache do dvr_tools
    # (_carregar_config) continua valido.
    global _JSON_ULTIMO_HASH
    corpo = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    h = hashlib.md5(corpo.encode("utf-8")).hexdigest()
    with _JSON_LOCK:
        if _JSON_ULTIMO_HASH.get(caminho) == h and os.path.exists(caminho):
            return
        pasta = os.path.dirname(os.path.abspath(caminho))
        fd, tmp = tempfile.mkstemp(prefix=".saida_", suffix=".tmp", dir=pasta)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(corpo)
            for tentativa in range(10):
                try:
                    os.replace(tmp, caminho)
                    _JSON_ULTIMO_HASH[caminho] = h
                    return
                except PermissionError:
                    if tentativa == 9:
                        raise
                    time.sleep(0.2)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def montar_payload_json(db, cifrar=False):
    """Payload do saida_bot.json (version 1.7) montado do banco. Fonte unica:
    exportar_json grava o arquivo; app.dvr_repo / /api/bot/config usam em memoria.
    cifrar=False -> senhas em claro (so memoria/loopback).
    cifrar=True  -> senhas Fernet, "senhas_cifradas": true (o que vai para o
                    DISCO; leitores decifram com crypto.decifrar_payload_json).
    Retorna (payload, repetidos)."""
    _c  = enc if cifrar else (lambda x: x)
    cfg = obter_config(db)

    rows = db.execute(
        """
        SELECT d.id, d.codigo, d.ip, d.rtsp_port, d.modelo, d.canais,
               d.tipo_stream, d.ativo, d.usuario_login, d.senha_principal,
               d.senhas_fallback, d.ultima_senha_valida, d.ultimo_sucesso_em,
               d.ultima_falha_auth_em, d.falhas_auth_consecutivas,
               d.tipo_stream_detectado, d.modelo_detectado, d.canais_detectados,
               d.status_validacao, d.nome_local, d.zona, d.bairro,
               d.tipo_equipamento, d.http_port,
               COALESCE(m.status, '') AS status_monitoramento
        FROM dvrs d
        LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
        WHERE d.ativo = 1 ORDER BY d.id
        """
    ).fetchall()

    dvrs, repetidos = {}, []
    for row in rows:
        codigo = row["codigo"]
        item = {
            "codigo_original":        row["codigo"],
            "ip":                     row["ip"],
            "rtsp_port":              row["rtsp_port"],
            "http_port":              row["http_port"] or PORTA_HTTP_PADRAO,
            "modelo":                 row["modelo"] or "",
            "canais":                 row["canais"],
            "tipo_stream":            row["tipo_stream"],
            "tipo_equipamento":       normalizar_tipo_equipamento(
                                          row["tipo_equipamento"] or "",
                                          row["modelo"] or ""),
            "usuario_login":          row["usuario_login"] or "",
            "senha_principal":        _c(dec(row["senha_principal"] or "")),
            "senhas_fallback":        [_c(x) for x in parse_senhas(dec(row["senhas_fallback"] or ""))],
            "ultima_senha_valida":    _c(dec(row["ultima_senha_valida"] or "")),
            "ultimo_sucesso_em":      row["ultimo_sucesso_em"] or "",
            "ultima_falha_auth_em":   row["ultima_falha_auth_em"] or "",
            "falhas_auth_consecutivas": row["falhas_auth_consecutivas"] or 0,
            "tipo_stream_detectado":  row["tipo_stream_detectado"] or "",
            "modelo_detectado":       row["modelo_detectado"] or "",
            "canais_detectados":      row["canais_detectados"] or "",
            "status_validacao":       row["status_validacao"] or "pendente",
            "nome_local":             (row["nome_local"] or "").upper(),
            "zona":                   (row["zona"] or "").upper(),
            "bairro":                 (row["bairro"] or "").upper(),
            "status_monitoramento":   row["status_monitoramento"],
        }
        if codigo in dvrs:
            repetidos.append(codigo)
            dvrs[f"{codigo}__ID{row['id']}"] = item
        else:
            dvrs[codigo] = item

    # Desativados: so codigo/local (sem IP nem senha), para o bot avisar "DVR desativado"
    # e oferecer o historico de imagens em vez de "Codigo invalido".
    inativos = {}
    for row in db.execute("SELECT id, codigo, nome_local FROM dvrs WHERE ativo = 0 ORDER BY id"):
        item = {"id": row["id"], "codigo_original": row["codigo"],
                "nome_local": (row["nome_local"] or "").upper()}
        chave = row["codigo"] if row["codigo"] not in inativos else f"{row['codigo']}__ID{row['id']}"
        inativos[chave] = item

    payload = {
        "version":          "1.7",
        "senhas_cifradas":  bool(cifrar),
        "global_user":      cfg["global_user"],
        "global_passwords": [_c(x) for x in parse_senhas(cfg["global_passwords"])],
        "access_control":   obter_access_control_payload(db),
        "dvrs":             dvrs,
        "dvrs_inativos":    inativos,
    }
    return payload, repetidos


def _invalidar_repo():
    try:
        from . import dvr_repo
        dvr_repo.invalidar()
    except Exception:
        pass


def exportar_json(db=None, adiar=False):
    """Regrava o saida_bot.json a partir do banco.
    db=None   -> usa o get_db() do request; passe uma conexao (row_factory=Row)
                 para exportar fora de contexto Flask (threads de fundo).
    adiar=True -> agenda (coalescido) para ~1,5 s depois e retorna na hora:
                 N edicoes seguidas viram 1 exportacao (cada uma decifra todas
                 as senhas). Use so onde ninguem le o JSON logo em seguida."""
    _invalidar_repo()          # leitura do banco pelo dvr_tools ve a edicao ja
    if adiar:
        _agendar_export_json()
        return
    db = db if db is not None else get_db()
    payload, repetidos = montar_payload_json(db, cifrar=True)   # disco: senhas cifradas
    escrever_json_atomico(JSON_PATH, payload)
    if repetidos:
        logger.warning("JSON: codigos duplicados: %s", ", ".join(sorted(set(repetidos))))
    else:
        logger.info("JSON exportado com sucesso para %s", JSON_PATH)


EXPORT_JSON_ATRASO = 1.5      # segundos de coalescencia do exportar_json(adiar=True)
_export_timer      = None
_export_timer_lock = threading.Lock()


def exportar_json_standalone():
    """exportar_json sem contexto Flask (conexao propria). Fonte unica da logica:
    o serial_auto tinha uma copia que nao exportava http_port."""
    from .database import conectar
    import sqlite3 as _sq
    con = conectar(timeout=10)
    con.row_factory = _sq.Row
    try:
        exportar_json(db=con)
    finally:
        con.close()


def _rodar_export_adiado():
    global _export_timer
    with _export_timer_lock:
        _export_timer = None
    try:
        exportar_json_standalone()
    except Exception:
        logger.exception("JSON: exportacao adiada falhou")


def _agendar_export_json():
    global _export_timer
    with _export_timer_lock:
        if _export_timer is not None:      # ja agendada: esta edicao vai junto
            return
        _export_timer = threading.Timer(EXPORT_JSON_ATRASO, _rodar_export_adiado)
        _export_timer.daemon = True
        _export_timer.start()


# ---------------------------------------------------------------------------
# Imagens
# ---------------------------------------------------------------------------

def _validar_arquivo_imagem(arquivo):
    if not arquivo or not arquivo.filename:
        return False, "", "Nenhum arquivo enviado."
    nome = secure_filename(arquivo.filename)
    if not nome:
        return False, "", "Nome de arquivo invalido."
    ext = os.path.splitext(nome)[1].lower()
    if ext not in EXTENSOES_IMAGEM_PERMITIDAS:
        permitidas = ", ".join(sorted(EXTENSOES_IMAGEM_PERMITIDAS))
        return False, nome, "Extensao nao permitida: " + ext + ". Use: " + permitidas
    return True, nome, ""


def validar_dvr_form(form):
    erros = []
    codigo          = texto_limpo(form.get("codigo")).upper()
    ip              = texto_limpo(form.get("ip"))
    modelo          = texto_limpo(form.get("modelo"))
    tipo_stream     = texto_limpo(form.get("tipo_stream")).lower()
    tipo_equip      = normalizar_tipo_equipamento(form.get("tipo_equipamento"), modelo)
    usuario_login   = texto_limpo(form.get("usuario_login"))
    senha_principal = texto_limpo(form.get("senha_principal"))
    senhas_fallback = "\n".join(parse_senhas(texto_limpo(form.get("senhas_fallback"))))

    try:
        rtsp_port = int(form.get("rtsp_port", 554))
    except (TypeError, ValueError):
        rtsp_port = None

    try:
        http_port = int(form.get("http_port") or PORTA_HTTP_PADRAO)
    except (TypeError, ValueError):
        http_port = None

    try:
        canais = int(form.get("canais", 0))
    except (TypeError, ValueError):
        canais = None

    ativo = 1 if form.get("ativo") == "1" else 0

    if not codigo:
        erros.append("Codigo e obrigatorio.")
    if not ip:
        erros.append("IP e obrigatorio.")
    else:
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            erros.append("IP invalido.")
    gateway = texto_limpo(form.get("gateway"))
    if gateway:
        try:
            ipaddress.IPv4Address(gateway)
        except ValueError:
            erros.append("Gateway IPv4 invalido.")
    if rtsp_port is None or not (1 <= rtsp_port <= 65535):
        erros.append("Porta RTSP invalida.")
    if http_port is None or not (1 <= http_port <= 65535):
        erros.append("Porta HTTP invalida.")
    if canais is None or not (1 <= canais <= 64):
        erros.append("Quantidade de canais invalida.")
    if tipo_stream not in TIPOS_STREAM_VALIDOS:
        erros.append("Tipo de stream invalido.")

    return erros, {
        "codigo": codigo, "ip": ip, "rtsp_port": rtsp_port, "http_port": http_port,
        "gateway": gateway,
        "modelo": modelo, "canais": canais, "tipo_stream": tipo_stream,
        "tipo_equipamento": tipo_equip,
        "ativo": ativo, "usuario_login": usuario_login,
        "senha_principal": enc(senha_principal), "senhas_fallback": enc(senhas_fallback),
        "numero_serie": texto_limpo(form.get("numero_serie")),
        "cliente":      texto_limpo(form.get("cliente")),
    }


def salvar_imagem_indexada(db, dvr_id, codigo, categoria, origem,
                            arquivo_storage, nome_arquivo,
                            principal=1, criado_por_user_id=None, observacao=""):
    if categoria not in CATEGORIAS_IMAGEM:
        raise ValueError("Categoria invalida.")
    if origem not in ORIGENS_IMAGEM:
        raise ValueError("Origem invalida.")
    if principal:
        db.execute(
            "UPDATE image_bank SET principal = 0 WHERE dvr_id = ? AND categoria = ?",
            (dvr_id, categoria),
        )
    db.execute(
        """
        INSERT INTO image_bank (
            dvr_id, codigo, canal, categoria, origem, caminho_arquivo,
            nome_arquivo, principal, ativo, criado_por_user_id, observacao
        ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (dvr_id, codigo, categoria, origem, arquivo_storage, nome_arquivo,
         principal, criado_por_user_id, observacao),
    )


# Campos de senha no log de aprendizado: gravados MASCARADOS. Antes iam em texto
# puro (1.230 linhas em 28/09) e a pagina /logs-aprendizado os exibia a operador+,
# anulando a criptografia Fernet da tabela dvrs. A mascara ainda mostra QUAL
# senha da fila entrou/saiu (3 primeiros caracteres), que e o uso da auditoria.
CAMPOS_SENHA_LOG = {"ultima_senha_valida", "senha", "senha_principal", "senhas_fallback"}


def mascarar_senha_log(valor) -> str:
    v = "" if valor is None else str(valor)
    if not v:
        return ""
    return v[:3] + "*****"


def registrar_log_aprendizado(db, dvr_id, codigo, campo, valor_anterior,
                               valor_novo, origem, observacao=""):
    if campo in CAMPOS_SENHA_LOG:
        valor_anterior = mascarar_senha_log(valor_anterior)
        valor_novo     = mascarar_senha_log(valor_novo)
    db.execute(
        """
        INSERT INTO dvr_aprendizado_log
            (dvr_id, codigo, campo_alterado, valor_anterior, valor_novo, origem, observacao)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (dvr_id, codigo, campo, valor_anterior, valor_novo, origem, observacao),
    )


def contar_imagens_ativas_por_codigo_categoria(db, codigo, categoria) -> int:
    row = db.execute(
        "SELECT COUNT(*) FROM image_bank WHERE codigo = ? AND categoria = ? AND ativo = 1",
        (codigo, categoria),
    ).fetchone()
    return int(row[0] or 0)


def desativar_imagens_excedentes(db, codigo, categoria,
                                 manter=MAX_IMAGENS_POR_CODIGO_CATEGORIA):
    """Marca ativo=0 nas imagens mais antigas que excedem `manter`.
    Nao apaga arquivo do disco -- so tira do historico visivel."""
    rows = db.execute(
        "SELECT id FROM image_bank"
        " WHERE codigo = ? AND categoria = ? AND ativo = 1"
        " ORDER BY criado_em DESC, id DESC",
        (codigo, categoria),
    ).fetchall()
    excedentes = [r["id"] for r in rows[manter:]]
    for img_id in excedentes:
        db.execute("UPDATE image_bank SET ativo = 0 WHERE id = ?", (img_id,))
    return len(excedentes)


# ---------------------------------------------------------------------------
# Solicitacoes de acesso
# ---------------------------------------------------------------------------

def executar_aprovacao_solicitacao(db, request_id: int, tipo: str, origem: str = "painel_web"):
    if tipo not in {"admin", "operador", "comum"}:
        raise ValueError("Tipo invalido: use admin, operador ou comum.")
    item = db.execute("SELECT * FROM access_requests WHERE id = ?", (request_id,)).fetchone()
    if not item:
        raise ValueError("Solicitacao nao encontrada.")

    nome_final = f"{item['nome']} - {item['setor']}"
    existente  = db.execute(
        "SELECT id FROM access_users WHERE telegram_user_id = ?",
        (item["telegram_user_id"],),
    ).fetchone()

    if existente:
        db.execute(
            "UPDATE access_users SET nome = ?, tipo = ?, ativo = 1 WHERE id = ?",
            (nome_final, tipo, existente["id"]),
        )
    else:
        db.execute(
            "INSERT INTO access_users (nome, telegram_user_id, tipo, ativo) VALUES (?, ?, ?, 1)",
            (nome_final, item["telegram_user_id"], tipo),
        )

    db.execute(
        "UPDATE access_requests SET status = 'aprovado', atualizado_em = CURRENT_TIMESTAMP, "
        "observacao = ? WHERE id = ?",
        (f"Aprovado como {tipo} via {origem}", request_id),
    )
    db.commit()
    exportar_json()

    from .telegram import notificar_usuario_aprovado
    notificar_usuario_aprovado(int(item["telegram_user_id"]), tipo)
    return item


def executar_rejeicao_solicitacao(db, request_id: int, origem: str = "painel_web"):
    item = db.execute("SELECT * FROM access_requests WHERE id = ?", (request_id,)).fetchone()
    if not item:
        raise ValueError("Solicitacao nao encontrada.")
    db.execute(
        "UPDATE access_requests SET status='rejeitado', atualizado_em=CURRENT_TIMESTAMP, "
        "observacao=? WHERE id=?",
        (f"Rejeitado via {origem}", request_id),
    )
    db.commit()

    from .telegram import notificar_usuario_rejeitado
    notificar_usuario_rejeitado(int(item["telegram_user_id"]))
    return item


def _row_get(row, key: str, default: str = "") -> str:
    """Lê uma coluna de sqlite3.Row sem lançar IndexError se a coluna estiver ausente do SELECT."""
    try:
        val = row[key]
        return (val or "").strip() if val else default
    except (IndexError, KeyError):
        return default


def pasta_da_categoria(categoria: str) -> str:
    """Pasta onde ficam as imagens da categoria."""
    return NOTURNAS_DIR if categoria == "imagem_noturna" else os.path.join(IMAGE_BANK_DIR, categoria)


def _caminho_no_acervo(relativo: str) -> str:
    """Absoluto de um caminho_arquivo relativo (<categoria>/<codigo>/<arquivo>). O banco guarda a
    noturna como antes; se ela ainda estiver na pasta antiga, usa a antiga."""
    relativo = relativo.replace("\\", "/")     # banco gravado no Windows e lido no Linux
    categoria, _, resto = relativo.partition("/")
    antigo = os.path.join(IMAGE_BANK_DIR, *relativo.split("/"))
    if categoria != "imagem_noturna" or not resto:
        return antigo
    novo = os.path.join(NOTURNAS_DIR, *resto.split("/"))
    return antigo if not os.path.exists(novo) and os.path.exists(antigo) else novo


def resolver_caminho_imagem(row) -> str:
    """
    Resolve o caminho absoluto de um registro da tabela image_bank.

    Suporta três situações:
      1. Caminho relativo (novo padrão) — ver _caminho_no_acervo.
      2. Caminho absoluto que ainda existe (legado, mesmo path) — usa direto.
      3. Caminho absoluto que não existe (path mudou / máquina nova) —
         extrai a parte após "image_bank" e reconstrói sob IMAGE_BANK_DIR;
         como último recurso usa categoria + codigo + nome_arquivo.

    Parâmetro ``row`` pode ser um sqlite3.Row ou qualquer mapping com as
    chaves: caminho_arquivo, nome_arquivo, categoria, codigo.
    """
    caminho      = _row_get(row, "caminho_arquivo")
    nome_arquivo = _row_get(row, "nome_arquivo")
    categoria    = _row_get(row, "categoria")
    codigo       = _row_get(row, "codigo")

    # ── 1. vazio ─────────────────────────────────────────────────────────────
    if not caminho:
        if nome_arquivo and categoria and codigo:
            return _caminho_no_acervo(os.path.join(categoria, codigo, nome_arquivo))
        return ""

    # ── 2. relativo (novo padrão) ─────────────────────────────────────────────
    if not os.path.isabs(caminho) and not ntpath.splitdrive(caminho)[0]:
        return _caminho_no_acervo(caminho)

    # ── 3. absoluto que existe ────────────────────────────────────────────────
    if os.path.exists(caminho):
        return caminho

    # ── 4. absoluto que não existe: extrai relativo a partir de "image_bank" ──
    partes = caminho.replace("\\", "/").split("/")
    try:
        idx = next(i for i, p in enumerate(partes) if p.lower() == "image_bank")
        rel = os.path.join(*partes[idx + 1:])
        reconstruido = _caminho_no_acervo(rel)
        if os.path.exists(reconstruido):
            logger.debug("resolver_caminho_imagem: reconstruido %s → %s", caminho, reconstruido)
            return reconstruido
    except (StopIteration, TypeError, ValueError):
        pass

    # ── 5. último recurso: categoria/codigo/nome_arquivo ─────────────────────
    if nome_arquivo and categoria and codigo:
        ultimo = _caminho_no_acervo(os.path.join(categoria, codigo, nome_arquivo))
        if os.path.exists(ultimo):
            logger.debug("resolver_caminho_imagem: fallback nome %s → %s", caminho, ultimo)
            return ultimo

    return caminho  # retorna original → os.path.exists vai falhar → 404 correto
