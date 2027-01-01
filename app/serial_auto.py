# -*- coding: utf-8 -*-
"""
serial_auto.py

Thread dvr-serial-auto: coleta automaticamente 4 campos por DVR uma vez por dia,
gravando apenas quando o valor muda:

  numero_serie      dvrs.numero_serie          serialNumber via ISAPI/deviceInfo
  modelo            dvrs.modelo_detectado      model via ISAPI/deviceInfo
  tipo_stream       dvrs.tipo_stream +         inferido do modelo (DS-/iDS-=hik, DHD-=jfl)
                    dvrs.tipo_stream_detectado
  senha_principal   dvrs.senha_principal +     senha que autenticou com sucesso
                    dvrs.ultima_senha_valida
  gateway           dvrs.gateway               gateway IPv4 (ISAPI Network/interfaces ·
                                               RPC2/CGI Network · ONVIF) — mesma sessao
  canais            dvrs.canais +              quantidade lida do equipamento; SO grava
                    dvrs.canais_detectados     quando o serial mudou (DVR trocado). Sem
                                               troca, divergencia so vai para o log.
                                               (18/12/2026: saiu do bot, que so devolvia
                                               o proprio cadastro.)

Intelbras: serial E modelo via HTTP CGI (magicBox.getSystemInfo — o modelo sai do
campo updateSerial); firmware/nome/MAC via RPC2, quando o login RPC2 funciona.
DVRs offline ou inacessiveis tambem sao pulados.

Auditoria: todas as alteracoes sao gravadas em dvr_aprendizado_log com
origem "serial_auto".

Uso: importar em app/__init__.py e chamar iniciar_thread_serial().
"""
import os
import re
import sqlite3
import threading
import logging
import time as _time
import traceback as _tb
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from .database import DB_PATH, BASE_DIR, conectar
from .utils import (registrar_log_aprendizado, parse_senhas, texto_limpo,
                    normalizar_tipo_equipamento)
from .crypto import enc, dec

logger = logging.getLogger("hermes")

import hermes_config as _hc
from dvr_core.config import PORTA_HTTP_PADRAO
from dvr_core import marcas as _marcas

SERIAL_INTERVALO  = int(_hc.cfg("rotinas.serial.intervalo_h")) * 60 * 60
SERIAL_PORTA_HTTP = PORTA_HTTP_PADRAO
SERIAL_WORKERS    = int(_hc.cfg("rotinas.serial.workers"))   # leve: 1 request por DVR

# Familias com coleta de serial implementada (todas):
#   isapi -> ISAPI · rpc2 -> CGI magicBox (+RPC2) · onvif -> ONVIF
SERIAL_TIPOS_SUPORTADOS = set(_marcas.MARCAS)

# Observacao do dvr_aprendizado_log por campo (o resto: deviceInfo)
_OBS_LOG = {
    "gateway": "Gateway IPv4 lido do equipamento",
    "canais":  "DVR trocado (serial novo): canais lidos do equipamento",
}

# Statuses do monitor que indicam DVR inacessivel. DESCONFIGURADO saiu daqui em 28/12/2026: e o status
# tipico do DVR recem-trocado, e sem ler o serial a troca nao era vista (agente de configuracao).
STATUS_PULAR = {"OFFLINE", "PING ALTO", "ERRO DE HD+OFFLINE", ""}

_serial_thread = None
_serial_lock   = threading.Lock()
_serial_status = {
    "ultima_rodada":  None,
    "proxima_rodada": None,
    "em_andamento":   False,
    "progresso":      0,
    "total":          0,
    "atualizados":    0,
    "ultimo_erro":    None,
}

_dvr_tools_mod = None


# ---------------------------------------------------------------------------
# Loader dvr_tools
# ---------------------------------------------------------------------------

def _get_mod():
    global _dvr_tools_mod
    if _dvr_tools_mod is not None:
        return _dvr_tools_mod
    try:
        from .monitor import _get_dvr_tools
        _dvr_tools_mod = _get_dvr_tools()
    except Exception as e:
        logger.warning("SerialAuto: falha ao importar _get_dvr_tools do monitor: %s", e)
        _dvr_tools_mod = _carregar_dvr_tools_direto()
    return _dvr_tools_mod


def _carregar_dvr_tools_direto():
    # Sem loader proprio: uma segunda copia do dvr_tools teria travas e cache
    # separados do monitor. Se o import do monitor falhou, nao ha o que fazer.
    logger.error("SerialAuto: dvr_tools indisponivel (import via monitor falhou)")
    return None


# ---------------------------------------------------------------------------
# Inferir tipo_stream pelo nome do modelo
# ---------------------------------------------------------------------------

def _tipo_do_modelo(modelo: str) -> str:
    """
    Infere o tipo de stream a partir do nome do modelo retornado pelo deviceInfo.
    Mais confiavel que o campo cadastrado manualmente.

    DS-xxxx / iDS-xxxx / HIK -> hikvision
    DHD-xxxx                 -> jfl
    WD-xxxx                  -> jfl
    IPX-xxxx                 -> inpex (OEM Uniview, via ONVIF)
    MHDX / NVD / iNVD        -> intelbras (nao deve chegar aqui, mas por seguranca)

    ORDEM IMPORTA: IPX- e testado antes de NVD/NVR porque o modelo INPEX
    (IPX-NVR3008DP) contem "NVR" e cairia no ramo intelbras.
    """
    # Prefixos de modelo vem do registro de marcas ([marcas.*].modelos);
    # prefixo vence trecho e o mais longo vence.
    return _marcas.por_modelo(modelo)


# ---------------------------------------------------------------------------
# Coleta de um DVR
# ---------------------------------------------------------------------------

def _coletar_dvr(dvr_id: int, codigo: str) -> dict:
    """
    Autentica no DVR e coleta: serial, modelo, tipo_stream e senha.

    Retorna dict:
      serial      : str
      modelo      : str  (model do deviceInfo)
      tipo_stream : str  (inferido do modelo)
      senha       : str  (senha que autenticou)
      erro        : str  (vazio se ok)
    """
    vazio = {"serial": "", "modelo": "", "tipo_stream": "", "senha": "",
             "gateway": "", "canais": 0, "erro": ""}

    mod = _get_mod()
    if mod is None:
        return {**vazio, "erro": "dvr_tools_indisponivel"}

    try:
        dvr = mod.carregar_dvr(codigo)
        if not dvr:
            return {**vazio, "erro": "codigo_nao_encontrado"}
    except Exception as e:
        return {**vazio, "erro": f"carregar_dvr:{type(e).__name__}"}

    # Familias ONVIF (INPEX/Uniview) so atendem na porta 80 — o _pre_verificar_acesso
    # ja corrige internamente, mas as chamadas seguintes precisam da porta certa.
    try:
        porta_http = mod.porta_http_dvr(dvr, SERIAL_PORTA_HTTP)
    except AttributeError:
        porta_http = SERIAL_PORTA_HTTP

    try:
        acesso = mod._pre_verificar_acesso(dvr, porta_http)
    except Exception as e:
        return {**vazio, "erro": f"auth:{type(e).__name__}"}

    if acesso.get("status") != "ok":
        return {**vazio, "erro": acesso.get("motivo", acesso.get("status", "auth_falhou"))}

    auth_obj   = acesso.get("auth_obj")
    session_id = acesso.get("session_id")
    senha_ok   = (acesso.get("senha_ok") or "").strip()

    try:
        tipo_dvr = dvr.get("tipo", "")
        if tipo_dvr in getattr(mod, "SERIE_ONVIF", ()):
            # INPEX / OEM Uniview: ONVIF GetDeviceInformation.
            # O _pre_verificar_acesso ja trouxe o resultado — nao repetimos
            # a chamada (o aparelho derruba conexao sob rajada).
            dados = acesso.get("onvif_info") or {}
            info = {"serial":   dados.get("serial", ""),
                    "modelo":   dados.get("modelo", ""),
                    "firmware": dados.get("firmware", "")}
        elif tipo_dvr in getattr(mod, "SERIE_RPC2", ()):
            # Intelbras: HTTP CGI (serial) + RPC2 (modelo/firmware)
            # auth_obj é None para intelbras; usamos usuario+senha direto
            info = mod._serial_intelbras(
                dvr["ip"], porta_http, session_id,
                usuario=dvr.get("usuario"), senha_ok=senha_ok,
                senhas=dvr.get("fila_senhas"),
            )
        else:
            # Hikvision / JFL: ISAPI
            if auth_obj is None:
                return {**vazio, "erro": "sem_auth_obj"}
            info = mod._serial_isapi(dvr["ip"], porta_http, auth_obj)
    except Exception as e:
        return {**vazio, "erro": f"serial_fn:{type(e).__name__}"}

    # Gateway IPv4 — reaproveita a autenticacao acima. Falha aqui nunca
    # derruba a coleta do serial.
    gateway = ""
    try:
        ip_dvr = dvr["ip"]
        if tipo_dvr in getattr(mod, "SERIE_ONVIF", ()):
            gw = mod._gateway_onvif(ip_dvr, porta_http, dvr.get("usuario"), senha_ok)
        elif tipo_dvr in getattr(mod, "SERIE_RPC2", ()):
            fila = [senha_ok] + [s for s in (dvr.get("fila_senhas") or []) if s != senha_ok]
            gw = mod._gateway_intelbras(ip_dvr, porta_http, session_id,
                                        usuario=dvr.get("usuario"), senhas=fila)
        else:
            gw = mod._gateway_isapi(ip_dvr, porta_http, auth_obj)
        gateway = (gw.get("gateway") or "").strip()
        if gateway == "0.0.0.0":
            gateway = ""
    except Exception as e:
        logger.debug("SerialAuto: %s gateway falhou: %s", codigo, e)

    # Quantidade de canais — mesma sessao; 0 = nao leu (nunca grava).
    canais = 0
    try:
        canais = int(mod.canais_ao_vivo(tipo_dvr, dvr["ip"], porta_http, auth_obj=auth_obj,
                                        session_id=session_id, usuario=dvr.get("usuario"),
                                        senha=senha_ok) or 0)
    except Exception as e:
        logger.debug("SerialAuto: %s canais falhou: %s", codigo, e)

    serial  = (info.get("serial")  or "").strip()
    modelo  = re.sub(r'\s*/\s*', '/', (info.get("modelo") or "").strip())
    if modelo and not mod.modelo_valido(modelo):
        # codigo ("31") no lugar do nome: nunca sobrescreve o cadastro
        logger.info("SerialAuto: %s modelo descartado (nao e nome): %r", codigo, modelo)
        modelo = ""
    tipo    = _tipo_do_modelo(modelo) if modelo else ""

    return {
        "serial":      serial,
        "modelo":      modelo,
        "tipo_stream": tipo,
        "senha":       senha_ok,
        "gateway":     gateway,
        "canais":      canais,
        "erro":        "" if (serial or modelo or senha_ok or gateway) else "resposta_vazia",
    }


# ---------------------------------------------------------------------------
# Troca de DVR e canais
# ---------------------------------------------------------------------------

def _serial_norm(serial: str) -> str:
    """O serial ISAPI embute o modelo, que ja veio com e sem espacos
    ('DS-7208HGHI-M1 / T08...' x 'DS-7208HGHI-M1/T08...'): nao e troca."""
    return re.sub(r"\s+", "", serial or "").upper()


def _dvr_trocado(serial_antigo: str, serial_novo: str) -> bool:
    a, b = _serial_norm(serial_antigo), _serial_norm(serial_novo)
    return bool(a and b and a != b)


def _canais_a_aprender(row, res) -> int:
    """Canais a gravar no cadastro, ou 0. So com troca de DVR (serial novo) e so em
    tipo_equipamento 'dvr': cadastros com conta especial (1025 - A = 8 + 1 IP,
    3050 - D = 3 de 16) nao sao tocados enquanto o aparelho for o mesmo."""
    lidos = int(res.get("canais") or 0)
    if lidos <= 0 or (row["tipo_equipamento"] or "dvr") != "dvr":
        return 0
    if not _dvr_trocado(row["numero_serie"], res.get("serial")):
        return 0
    if lidos == int(row["canais"] or 0) and lidos == int(row["canais_detectados"] or 0):
        return 0
    return lidos


# ---------------------------------------------------------------------------
# Rodada principal
# ---------------------------------------------------------------------------

def _rodar_serial_auto():
    with _serial_lock:
        if _serial_status["em_andamento"]:
            logger.info("SerialAuto: rodada anterior em andamento — pulando.")
            return
        _serial_status["em_andamento"] = True

    inicio = datetime.now()
    logger.info("SerialAuto: iniciando rodada em %s", inicio.strftime("%d/%m/%Y %H:%M:%S"))

    try:
        con = conectar(timeout=5)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=5000")

        rows = con.execute(f"""
            SELECT d.id, d.codigo, d.ip, d.tipo_stream,
                   COALESCE(d.numero_serie,          '') AS numero_serie,
                   COALESCE(d.modelo,                '') AS modelo,
                   COALESCE(d.modelo_detectado,      '') AS modelo_detectado,
                   COALESCE(d.tipo_stream_detectado, '') AS tipo_stream_detectado,
                   COALESCE(d.senha_principal,       '') AS senha_principal,
                   COALESCE(d.ultima_senha_valida,   '') AS ultima_senha_valida,
                   COALESCE(d.gateway,               '') AS gateway,
                   COALESCE(d.canais,                 0) AS canais,
                   COALESCE(d.canais_detectados,      0) AS canais_detectados,
                   COALESCE(d.tipo_equipamento,   'dvr') AS tipo_equipamento,
                   COALESCE(m.status, '')                AS mon_status
            FROM dvrs d
            LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
            WHERE d.ativo = 1
              AND d.tipo_stream IN ({",".join("?" for _ in SERIAL_TIPOS_SUPORTADOS)})
            ORDER BY d.id
        """, tuple(SERIAL_TIPOS_SUPORTADOS)).fetchall()
        con.close()

        elegiveis       = [r for r in rows if r["mon_status"] not in STATUS_PULAR]
        total_ativos    = len(rows)
        total_elegiveis = len(elegiveis)

        _serial_status.update({
            "total":         total_elegiveis,
            "progresso":     0,
            "atualizados":   0,
            "ultima_rodada": inicio.strftime("%d/%m/%Y %H:%M:%S"),
            "ultimo_erro":   None,
        })

        logger.info(
            "SerialAuto: %d/%d elegíveis (pulando %d por status inacessível)",
            total_elegiveis, total_ativos,
            total_ativos - total_elegiveis,
        )

        total_atualizados = 0
        erros             = 0
        sem_dado          = 0

        def coletar(row):
            # Trava por DVR (compartilhada com monitor/diagnostico/retencao) e
            # global.logout das sessoes RPC2 ao terminar — antes o serial nao
            # participava de nenhum dos dois.
            mod = _get_mod()
            trava = (mod.ocupar_dvr(row["codigo"], espera=60)
                     if mod is not None and hasattr(mod, "ocupar_dvr")
                     else __import__("contextlib").nullcontext())
            try:
                with trava:
                    return row, _coletar_dvr(row["id"], row["codigo"])
            finally:
                if mod is not None and hasattr(mod, "_encerrar_sessoes_thread"):
                    try:
                        mod._encerrar_sessoes_thread()
                    except Exception:
                        pass

        with ThreadPoolExecutor(max_workers=SERIAL_WORKERS) as pool:
            futuros = {pool.submit(coletar, r): r for r in elegiveis}
            done = 0

            for fut in as_completed(futuros):
                done += 1
                _serial_status["progresso"] = done

                try:
                    row, res = fut.result()
                except Exception as exc:
                    logger.warning("SerialAuto: excecao inesperada: %s", exc)
                    erros += 1
                    continue

                if res["erro"]:
                    if res["erro"] == "resposta_vazia":
                        sem_dado += 1
                    else:
                        erros += 1
                        logger.debug(
                            "SerialAuto: %s erro=%s", row["codigo"], res["erro"]
                        )
                    continue

                # Calcular quais campos mudaram
                campos_alterados = {}

                if res["serial"] and res["serial"] != row["numero_serie"]:
                    campos_alterados["numero_serie"] = (
                        row["numero_serie"], res["serial"]
                    )

                if res["modelo"] and res["modelo"] != row["modelo_detectado"]:
                    campos_alterados["modelo_detectado"] = (
                        row["modelo_detectado"], res["modelo"]
                    )

                # tipo_stream: só atualiza se inferido do modelo E diferente
                # Atualiza tanto tipo_stream (cadastro) quanto tipo_stream_detectado
                if (res["tipo_stream"]
                        and res["tipo_stream"] != row["tipo_stream_detectado"]
                        and res["tipo_stream"] in SERIAL_TIPOS_SUPORTADOS):
                    campos_alterados["tipo_stream"] = (
                        row["tipo_stream_detectado"], res["tipo_stream"]
                    )

                # senha: compara com ultima_senha_valida (mais confiavel que senha_principal)
                if res["senha"] and res["senha"] != dec(row["ultima_senha_valida"] or ""):
                    campos_alterados["senha"] = (
                        row["ultima_senha_valida"], res["senha"]
                    )

                if res.get("gateway") and res["gateway"] != row["gateway"]:
                    campos_alterados["gateway"] = (row["gateway"], res["gateway"])

                canais_novos = _canais_a_aprender(row, res)
                if canais_novos:
                    campos_alterados["canais"] = (str(row["canais"]), str(canais_novos))
                elif res.get("canais") and res["canais"] != int(row["canais"] or 0):
                    logger.info("SerialAuto: %s canais no equipamento=%d, cadastro=%s "
                                "(mesmo DVR: nao altera)", row["codigo"], res["canais"], row["canais"])

                if not campos_alterados:
                    continue

                # Gravar no banco
                try:
                    con_w = conectar(timeout=10)
                    con_w.row_factory = sqlite3.Row
                    con_w.execute("PRAGMA journal_mode=WAL")
                    con_w.execute("PRAGMA busy_timeout=10000")

                    sets    = []
                    params  = []

                    if "numero_serie" in campos_alterados:
                        sets.append("numero_serie = ?")
                        params.append(res["serial"])

                    if "modelo_detectado" in campos_alterados:
                        sets.append("modelo_detectado = ?")
                        params.append(res["modelo"])

                    # Atualiza modelo (cadastro) sempre que diferir do detectado
                    if res["modelo"] and res["modelo"] != row["modelo"]:
                        sets.append("modelo = ?")
                        params.append(res["modelo"])
                        if "modelo_detectado" not in campos_alterados:
                            # garante log mesmo que modelo_detectado nao mudou
                            campos_alterados["modelo"] = (row["modelo"], res["modelo"])

                    if "tipo_stream" in campos_alterados:
                        # Atualiza tipo_stream e tipo_stream_detectado juntos
                        sets.append("tipo_stream = ?")
                        sets.append("tipo_stream_detectado = ?")
                        params.extend([res["tipo_stream"], res["tipo_stream"]])

                    if "senha" in campos_alterados:
                        # Espelha comportamento do update-learning do bot
                        sets.append("senha_principal = ?")
                        sets.append("ultima_senha_valida = ?")
                        sets.append("falhas_auth_consecutivas = 0")
                        sets.append("status_validacao = 'validado'")
                        # hora LOCAL, como o monitor (CURRENT_TIMESTAMP e UTC)
                        sets.append("ultimo_sucesso_em = ?")
                        params.extend([enc(res["senha"]), enc(res["senha"]),
                                       datetime.now().strftime("%Y-%m-%d %H:%M:%S")])

                    if "gateway" in campos_alterados:
                        sets.append("gateway = ?")
                        params.append(res["gateway"])

                    if "canais" in campos_alterados:
                        sets.append("canais = ?")
                        sets.append("canais_detectados = ?")
                        params.extend([canais_novos, canais_novos])

                    params.append(row["id"])
                    con_w.execute(
                        f"UPDATE dvrs SET {', '.join(sets)} WHERE id = ?",
                        params
                    )

                    # Log de auditoria por campo alterado
                    for campo, (anterior, novo) in campos_alterados.items():
                        campo_log = campo  # usa nome do campo diretamente
                        registrar_log_aprendizado(
                            con_w,
                            row["id"],
                            row["codigo"],
                            campo_log,
                            anterior,
                            novo,
                            "serial_auto",
                            _OBS_LOG.get(campo, "Coletado automaticamente via ISAPI/deviceInfo"),
                        )

                    con_w.commit()
                    con_w.close()

                    if "canais" in campos_alterados:
                        # DVR trocado com outra quantidade de canais: avisa os admins
                        # (canais novos sem video + botao do historico). Nunca derruba a rodada.
                        try:
                            from . import troca_dvr
                            troca_dvr.avisar(_get_mod(), row["codigo"],
                                             row["modelo_detectado"] or row["modelo"], res["modelo"],
                                             int(row["canais"] or 0), canais_novos)
                        except Exception as exc:
                            logger.error("SerialAuto: aviso de troca %s falhou: %s",
                                         row["codigo"], exc)

                    total_atualizados += 1
                    campos_str = ", ".join(
                        f"{c}={novo!r}" for c, (_, novo) in campos_alterados.items()
                    )
                    logger.info("SerialAuto: %s  %s", row["codigo"], campos_str)

                except Exception as exc:
                    logger.error(
                        "SerialAuto: falha ao gravar %s: %s", row["codigo"], exc
                    )
                    erros += 1

        _serial_status["atualizados"] = total_atualizados
        duracao = (datetime.now() - inicio).total_seconds()

        logger.info(
            "SerialAuto: rodada concluída em %.0fs — "
            "atualizados=%d  sem_dado=%d  erros=%d",
            duracao, total_atualizados, sem_dado, erros
        )

        if total_atualizados > 0:
            try:
                _exportar_json_standalone()
                logger.info("SerialAuto: saida_bot.json exportado.")
            except Exception as exc:
                logger.error("SerialAuto: falha ao exportar JSON: %s", exc)

    except Exception:
        msg = _tb.format_exc()
        logger.error("SerialAuto: erro inesperado na rodada:\n%s", msg)
        _serial_status["ultimo_erro"] = msg[:300]

    finally:
        with _serial_lock:
            _serial_status["em_andamento"] = False


# ---------------------------------------------------------------------------
# Exportar JSON sem contexto Flask
# ---------------------------------------------------------------------------

def _exportar_json_standalone():
    """Delega ao exportador unico do utils (antes era uma copia desta logica,
    que omitia http_port e derrubava a porta HTTP por equipamento do JSON)."""
    from .utils import exportar_json_standalone
    exportar_json_standalone()


# ---------------------------------------------------------------------------
# Loop e API pública
# ---------------------------------------------------------------------------

def _loop_serial_auto():
    logger.info("SerialAuto: aguardando 15min antes da primeira coleta...")
    _time.sleep(15 * 60)

    while True:
        proxima = datetime.fromtimestamp(
            datetime.now().timestamp() + SERIAL_INTERVALO
        ).strftime("%d/%m %H:%M")
        _serial_status["proxima_rodada"] = proxima

        _rodar_serial_auto()
        _time.sleep(SERIAL_INTERVALO)


def iniciar_thread_serial():
    """Inicia a thread dvr-serial-auto. Chamar em create_app()."""
    global _serial_thread
    if _serial_thread and _serial_thread.is_alive():
        return
    _serial_thread = threading.Thread(
        target=_loop_serial_auto, name="dvr-serial-auto", daemon=True
    )
    _serial_thread.start()
    logger.info(
        "SerialAuto: thread iniciada (intervalo=%dh, workers=%d)",
        SERIAL_INTERVALO // 3600, SERIAL_WORKERS,
    )


def status_serial_auto() -> dict:
    """Retorna estado atual para /api/health."""
    return {
        "thread_alive":   bool(_serial_thread and _serial_thread.is_alive()),
        "em_andamento":   _serial_status["em_andamento"],
        "ultima_rodada":  _serial_status["ultima_rodada"],
        "proxima_rodada": _serial_status["proxima_rodada"],
        "progresso":      _serial_status["progresso"],
        "total":          _serial_status["total"],
        "atualizados":    _serial_status["atualizados"],
        "ultimo_erro":    _serial_status["ultimo_erro"],
    }


def forcar_rodada():
    """Dispara rodada imediata (uso em endpoint de admin)."""
    threading.Thread(
        target=_rodar_serial_auto, name="dvr-serial-auto-forcado", daemon=True
    ).start()
    logger.info("SerialAuto: rodada forcada iniciada.")
