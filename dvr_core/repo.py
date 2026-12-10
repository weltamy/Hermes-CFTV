# -*- coding: utf-8 -*-
"""Repositorio dos DVRs: de onde vem o cadastro (banco via fonte injetada pelo
painel/terminal, ou o saida_bot.json como contingencia) e carregar_dvr().
JSON_PATH e fixo na raiz do projeto (pasta acima de dvr_core/)."""
import json
import os
import sys
import time
import threading as _tls_threading

from .config import e_speed_dome, PORTA_HTTP_PADRAO, TIPOS_SEM_ARMAZENAMENTO
from . import marcas as _marcas

_base     = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JSON_PATH = os.path.join(_base, "saida_bot.json")


# Cache do saida_bot.json por (mtime, tamanho). O arquivo (~1 MB) era relido e
# reparseado a cada DVR em todas as threads (~18 ms e GIL por leitura).
# O dict devolvido e COMPARTILHADO: somente leitura, nunca modificar.
_cfg_cache = {"chave": None, "data": None, "indice": {}}
_cfg_lock  = _tls_threading.Lock()


def _indexar_dvrs(config):
    """{CODIGO_UPPER: (chave_exibida, dvr_raw)}. Mesma regra da busca linear
    antiga: vale a PRIMEIRA entrada cujo codigo_original ou chave bate."""
    indice = {}
    for chave, d in (config or {}).get("dvrs", {}).items():
        c = (d.get("codigo_original") or chave)
        indice.setdefault(c.upper(), (c, d))
        indice.setdefault(chave.upper(), (c, d))
    return indice


# Fonte externa dos dados (painel): funcao () -> (chave, config) no formato do
# saida_bot.json. Definida pelo painel (app.dvr_repo, le o banco). Sem ela
# (terminal/CLI) le o JSON como sempre. Falha na fonte -> cai para o JSON.
_fonte_config      = None
_fonte_falhou_em   = 0.0


def definir_fonte_config(fn):
    global _fonte_config
    _fonte_config = fn


def fonte_config_atual():
    return "banco" if _fonte_config is not None else "json"


_fonte_auto_tentada = False
_fonte_auto_lock    = _tls_threading.Lock()


def _ativar_fonte_banco_auto():
    """Terminal/scripts (fora do painel): liga a fonte do banco sozinho, uma
    vez. Importar app.dvr_repo carrega o .env (FLASK_SECRET_KEY decifra as
    senhas) e NAO sobe o painel nem mexe no painel.log. Sem chave, sem banco
    ou HERMES_DVR_FONTE=json -> segue no saida_bot.json."""
    global _fonte_auto_tentada
    with _fonte_auto_lock:
        if _fonte_auto_tentada or _fonte_config is not None:
            return
        _fonte_auto_tentada = True
        if os.environ.get("HERMES_DVR_FONTE", "banco").strip().lower() == "json":
            return
        try:
            if _base not in sys.path:
                sys.path.insert(0, _base)
            from app import dvr_repo as _repo
            if not os.environ.get("FLASK_SECRET_KEY"):
                raise RuntimeError("FLASK_SECRET_KEY ausente (.env)")
            _repo.fonte_config()                  # testa ja: banco acessivel?
            definir_fonte_config(_repo.fonte_config)
        except Exception as e:
            sys.__stderr__.write(f"  (dvr_tools: banco indisponivel -> saida_bot.json: {e})\n")


def _decifrar_json(data):
    """saida_bot.json 1.7 guarda as senhas cifradas (Fernet do .env)."""
    if not (isinstance(data, dict) and data.get("senhas_cifradas")):
        return data
    try:
        if _base not in sys.path:
            sys.path.insert(0, _base)
        from app.crypto import decifrar_payload_json
        return decifrar_payload_json(data)
    except Exception as e:
        sys.__stderr__.write(f"  (dvr_tools: nao consegui decifrar as senhas do JSON: {e})\n")
        return data


def _carregar_config():
    global _fonte_falhou_em
    if _fonte_config is None and not _fonte_auto_tentada:
        _ativar_fonte_banco_auto()
    if _fonte_config is not None:
        try:
            chave, data = _fonte_config()
            with _cfg_lock:
                if _cfg_cache["chave"] != chave:
                    _cfg_cache["data"]   = data
                    _cfg_cache["indice"] = _indexar_dvrs(data)
                    _cfg_cache["chave"]  = chave
                return _cfg_cache["data"]
        except Exception as e:
            agora = time.monotonic()
            if agora - _fonte_falhou_em > 300:      # 1 aviso a cada 5 min
                _fonte_falhou_em = agora
                import logging as _lg
                _lg.getLogger("hermes").warning(
                    "dvr_tools: fonte do banco falhou (%r); usando o saida_bot.json", e)
    try:
        st = os.stat(JSON_PATH)
    except OSError:
        print(f"ERRO: {JSON_PATH} nao encontrado.")
        return None
    chave = (st.st_mtime_ns, st.st_size)
    with _cfg_lock:
        if _cfg_cache["chave"] != chave:
            with open(JSON_PATH, encoding="utf-8") as f:
                _cfg_cache["data"] = _decifrar_json(json.load(f))
            _cfg_cache["indice"] = _indexar_dvrs(_cfg_cache["data"])
            _cfg_cache["chave"] = chave
        return _cfg_cache["data"]


def carregar_dvr(codigo_req):
    config = _carregar_config()
    if not config:
        return None
    dvrs             = config.get("dvrs", {})
    global_user      = str(config.get("global_user", "admin")).strip()
    global_passwords = config.get("global_passwords", [])
    if isinstance(global_passwords, str):
        global_passwords = [global_passwords]
    global_passwords = [str(s).strip() for s in global_passwords if str(s).strip()]

    busca = str(codigo_req).strip().upper()
    with _cfg_lock:
        achado = (_cfg_cache["indice"].get(busca)
                  if _cfg_cache["data"] is config else None)
    if achado is None:          # cache trocou no meio: busca linear (antiga)
        for chave, d in dvrs.items():
            c = (d.get("codigo_original") or chave)
            if c.upper() == busca or chave.upper() == busca:
                achado = (c, d); break
    chave_r, dvr_raw = achado if achado else (None, None)

    if not dvr_raw:
        print(f"  ERRO: codigo '{codigo_req}' nao encontrado.")
        return None

    fila = []
    for s in [str(dvr_raw.get("ultima_senha_valida") or "").strip(),
              str(dvr_raw.get("senha_principal") or "").strip(),
              *[str(x).strip() for x in dvr_raw.get("senhas_fallback", [])],
              *global_passwords]:
        if s and s not in fila:
            fila.append(s)
    if not fila:
        fila = ["admin", "12345", ""]

    tipo = (dvr_raw.get("tipo_stream_detectado") or
            dvr_raw.get("tipo_stream") or _marcas.PADRAO).lower()

    modelo_r = dvr_raw.get("modelo_detectado") or dvr_raw.get("modelo") or "N/D"
    tipo_eq  = str(dvr_raw.get("tipo_equipamento") or "").strip().lower()
    if tipo_eq not in ("dvr", "speed_dome"):
        tipo_eq = "speed_dome" if e_speed_dome(modelo_r) else "dvr"

    return {
        "codigo":         chave_r,
        "ip":             dvr_raw.get("ip", ""),
        "rtsp_port":      int(dvr_raw.get("rtsp_port") or 554),
        "http_port":      int(dvr_raw.get("http_port") or PORTA_HTTP_PADRAO),
        "modelo":         dvr_raw.get("modelo_detectado") or dvr_raw.get("modelo") or "N/D",
        "canais":         int(dvr_raw.get("canais_detectados") or dvr_raw.get("canais") or 1),
        "tipo":           tipo,
        "usuario":        dvr_raw.get("usuario_login") or global_user,
        "status":         dvr_raw.get("status_validacao", ""),
        "ultimo_sucesso": dvr_raw.get("ultimo_sucesso_em", ""),
        "fila_senhas":    fila,
        # dvr | speed_dome — speed_dome nao tem HD nem gravacao local
        "tipo_equipamento":  tipo_eq,
        "sem_armazenamento": tipo_eq in TIPOS_SEM_ARMAZENAMENTO,
    }


def obter_fonte_config():
    """A fonte injetada hoje (None = JSON). Para salvar/restaurar em testes."""
    return _fonte_config
