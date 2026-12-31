"""
dvr_tools.py — Ferramentas de diagnóstico e gestão de DVRs CFTV
================================================================
FACHADA + terminal. O codigo mora em dvr_core/ (Fase 3); este arquivo reexporta
tudo (dvr_tools.x continua valendo), embrulha as funcoes publicas com logout
RPC2 e trata a linha de comando. Cadastro: banco (painel/terminal) ou
saida_bot.json 1.7 cifrado como contingencia.
Suporta: Hikvision DS-72xx · JFL DHD-21xx/22xx/23xx · Intelbras iMHDX
         INPEX IPX-NVR* (OEM Uniview) — via ONVIF, ver onvif_tools.py

Requisitos:
  pip install requests

Uso no Shell/IDLE:
  exec(open("dvr_tools.py").read())
  verificar_hd("482")
  verificar_cameras_inoperantes("546")
  verificar_datetime("4183")
  verificar_gravacao_hoje("482")
  verificar_serial("409")
  verificar_gateway("409")
  reiniciar("482")
  ajustar_datahora("809")

Uso no terminal:
  python dvr_tools.py hd 482
  python dvr_tools.py cameras 546
  python dvr_tools.py datetime 4183
  python dvr_tools.py hoje 482
  python dvr_tools.py serial 409
  python dvr_tools.py gateway 409
  python dvr_tools.py gateway todos      (CSV da frota)
  python dvr_tools.py reiniciar 482
  python dvr_tools.py ntp 809
"""

import contextlib, copy, functools, hashlib, json, os, re, socket, sys, time, threading as _tls_threading
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

# dvr_core/ e onvif_tools.py ficam ao lado deste arquivo; o painel e os scripts
# podem rodar com outro cwd, entao a pasta entra no sys.path antes dos imports.
try:
    _dir_este = os.path.dirname(os.path.abspath(__file__))
except NameError:
    _dir_este = os.getcwd()
if _dir_este not in sys.path:
    sys.path.insert(0, _dir_este)

from dvr_core.saida import _ThreadLocalStdout, _install_tls_stdout, _set_thread_stdout
from dvr_core.http import (requests, HTTPAdapter, HTTPBasicAuth, HTTPDigestAuth, Retry,
                           HTTP_KEEPALIVE, _HttpThread, _tls_http, _http, _fechar_http_thread)

# =============================================================================
# CONFIGURAÇÃO
# =============================================================================

try:
    _base = os.path.dirname(os.path.abspath(__file__))
except NameError:
    _base = os.getcwd()

JSON_PATH     = os.path.join(_base, "saida_bot.json")
from dvr_core.config import *            # noqa: F401,F403  (constantes publicas)
from dvr_core.config import (HTTP_TIMEOUT, HTTP_CONECTA, REQ_TIMEOUT, NTP_SERVIDOR,
                             NTP_INTERVALO, TZ_ISAPI, SEP, SERIE_ISAPI, SERIE_RPC2,
                             SERIE_ONVIF, TIPOS_SEM_ARMAZENAMENTO, MODELOS_SPEED_DOME,
                             e_speed_dome, PORTA_HTTP_POR_TIPO_EQUIP, PORTA_HTTP_POR_TIPO,
                             porta_http_de, PORTA_HTTP_PADRAO, porta_http_dvr)

try:
    import onvif_tools as ONVIF
except Exception as _e_onvif:     # pragma: no cover
    ONVIF = None
    print(f"AVISO: onvif_tools indisponivel ({_e_onvif}) — modelos ONVIF nao serao lidos")


# =============================================================================
# CADASTRO DOS DVRS (banco / saida_bot.json) -> dvr_core.repo (Fase 3c)
# =============================================================================
# Os estados (_fonte_config, cache) vivem no dvr_core.repo: use definir_fonte_config()
# / obter_fonte_config(); atribuir dvr_tools._fonte_config nao tem efeito.
from dvr_core.repo import (_cfg_cache, _cfg_lock, _indexar_dvrs, definir_fonte_config,
                           obter_fonte_config, fonte_config_atual, _ativar_fonte_banco_auto,
                           _decifrar_json, _carregar_config, carregar_dvr)


# =============================================================================
# AUTENTICACAO / SESSAO / UTILITARIOS -> dvr_core (Fase 3b)
# =============================================================================

from dvr_core.util import (_mascara, _ping, _titulo, _xml_val, _xml_iter,
                           _RE_SEM_CAMERA, _canal_ignorado, _formatar_diff)
from dvr_core.isapi import _AUTH_ESQUEMA, _esquema_auth, _get_auth_objects, _autenticar_url
from dvr_core.sessao import (_tls_sessoes, _registrar_sessao, _memo_operacao,
                             _encerrar_sessoes_thread, _travas_dvr, _travas_dvr_lock,
                             ocupar_dvr, _com_logout)
from dvr_core.rpc2 import _dahua_hash, _rpc2_login, _rpc2_logout, _rpc2_call, _workdir_getinfo


# =============================================================================
# HD / CAMERAS e NVR / DATA-HORA -> dvr_core.hd, .cameras, .datahora (Fase 3c)
# =============================================================================
from dvr_core.hd import (_hd_isapi, _hd_intelbras, verificar_hd)
from dvr_core.cameras import (_nomes_canais_isapi, _detectar_nvr, _canais_inoperantes_nvr_hik, _canais_inoperantes_nvr_intelbras, _grav_videoinput, _grav_intelbras, verificar_cameras_inoperantes)
from dvr_core.datahora import (_datetime_hikvision, _datetime_intelbras, _analisar_datetime, verificar_datetime)


# =============================================================================
# GRAVACAO HOJE / ULTIMOS 3 DIAS -> dvr_core.gravacao (Fase 3d)
# =============================================================================
from dvr_core.gravacao import (_gravacao_recente_hikvision, _gravacao_recente_intelbras,
                               verificar_gravacao_hoje, gravacao_ultimos_3dias)


# =============================================================================
# SERIAL / GATEWAY -> dvr_core.serial, dvr_core.gateway (Fase 3e)
# =============================================================================
from dvr_core.serial import (_serial_isapi, _parse_kv_cgi, _serial_intelbras, verificar_serial,
                             canais_ao_vivo, modelo_valido)
from dvr_core.gateway import (_gw_vazio, _gw_alerta, _gateway_isapi, _gateway_intelbras, _gateway_onvif, _gateway_dados, verificar_gateway, gateway_lote)


# =============================================================================
# REINICIAR / AJUSTE DE DATA/HORA + NTP -> dvr_core.comandos (Fase 3h)
# =============================================================================
from dvr_core.comandos import (_reboot_isapi, _reboot_intelbras, reiniciar,
                               _ajustar_datetime_isapi, _ajustar_datetime_intelbras, ajustar_datahora)


# =============================================================================
# COLETA SILENCIOSA / RETENCAO -> dvr_core.coleta, dvr_core.retencao (Fase 3f)
# =============================================================================
from dvr_core.coleta import (_confirmar_dvr_no_ip, _pre_verificar_acesso, _canais_ignorados_dados, _gravacao_3dias_dados)
from dvr_core.retencao import (_hd_uso_dados, _retencao_timeout, erro_retentavel, classificar_retencao, _relogio_dvr, _idade_plausivel, _retencao_isapi, _retencao_rpc2, _retencao_canal, _retencao_dados, retencao_gravacao, RETENCAO_CONFORME_MIN, RETENCAO_REGULAR_MIN, RETENCAO_ALERTA_MIN, RETENCAO_JANELA_DIAS, RETENCAO_TIMEOUT, RETENCAO_CONECTA, RETENCAO_MAX_CANAIS, RETENCAO_JANELAS, RETENCAO_MAX_DIAS, RETENCAO_MAX_RESULTADOS, RETENCAO_FUTURO_TOL_SEG, RETENCAO_RELOGIO_TOL_SEG, RETENCAO_RELOGIO_MAX_SEG, RETENCAO_JANELAS_CURTAS, RETENCAO_ORCAMENTO_SEG, RETENCAO_ERROS_RETENTAVEIS, RETENCAO_HD_CHEIO_PCT, RETENCAO_HD_MIN_PROJ, RETENCAO_ROTULO)


# =============================================================================
# DIAGNOSTICO COMPLETO -> dvr_core.testar (Fase 3h)
# =============================================================================
from dvr_core.testar import testar


# =============================================================================
# MONITORAMENTO -> dvr_core.monitorar (Fase 3g)
# =============================================================================
from dvr_core.monitorar import _testar_onvif, _monitorar_onvif, monitorar, monitorar_exibir


# global.logout ao fim de cada funcao publica: agora e o decorador @_com_logout
# na propria definicao, dentro do dvr_core (antes era um laco aqui que so valia
# para quem chamava pelo dvr_tools).


_COMANDOS = {
    "monitorar":("monitorar_exibir",             "Monitoramento rapido com status"),
    "testar":   ("testar",                       "Diagnostico completo (5 testes)"),
    "hd":       ("verificar_hd",                "Verificar status dos HDs"),
    "cameras":  ("verificar_cameras_inoperantes","Verificar cameras inoperantes (NO VIDEO)"),
    "datetime": ("verificar_datetime",           "Verificar data/hora do DVR"),
    "hoje":     ("verificar_gravacao_hoje",      "Verificar gravacoes do dia de hoje"),
    "3dias":    ("gravacao_ultimos_3dias",       "Gravacoes dos ultimos 3 dias por canal"),
    "serial":   ("verificar_serial",             "Buscar serial, modelo e firmware"),
    "gateway":  ("verificar_gateway",            "Buscar gateway IPv4 (codigo | 482,409 | todos -> CSV)"),
    "reiniciar":("reiniciar",                    "Reiniciar o DVR"),
    "ntp":      ("ajustar_datahora",             "Ajustar hora e configurar NTP"),
}

if __name__ == "__main__":
    args = sys.argv[1:]

    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        print("Comandos disponíveis:")
        for cmd, (fn, desc) in _COMANDOS.items():
            print(f"  {cmd:<12} {desc}")
        print()
        print(f"Opcoes: --porta <n>   (padrao {PORTA_HTTP_PADRAO}; a porta do cadastro manda)")
        print("        --senha <s>   (forca uma senha, ignora a fila do JSON)")
        sys.exit(0)

    cmd = args[0].lower()

    if cmd not in _COMANDOS:
        print(f"Acao desconhecida: '{cmd}'")
        print(f"Use: {' | '.join(_COMANDOS)}")
        sys.exit(1)

    # Opcoes nomeadas — extraidas antes de procurar o codigo, para que
    # 'serial 809 --porta 80' e 'serial --porta 80 809' funcionem igual.
    porta_http    = PORTA_HTTP_PADRAO
    senha_forcada = None
    posicionais   = []

    i = 1
    while i < len(args):
        a = args[i]
        if a == "--porta" and i + 1 < len(args):
            try:
                porta_http = int(args[i + 1])
            except ValueError:
                print(f"Porta invalida: {args[i + 1]}")
                sys.exit(1)
            i += 2
        elif a == "--senha" and i + 1 < len(args):
            senha_forcada = args[i + 1]
            i += 2
        elif a.startswith("--"):
            print(f"Opcao desconhecida: {a}")
            sys.exit(1)
        else:
            posicionais.append(a)
            i += 1

    if not posicionais:
        print(f"Uso: python dvr_tools.py {cmd} <codigo> [--porta N] [--senha S]")
        sys.exit(1)

    codigo   = posicionais[0]
    nome_fn  = _COMANDOS[cmd][0]
    fn       = globals().get(nome_fn)

    if not callable(fn):
        print(f"ERRO INTERNO: _COMANDOS aponta para '{nome_fn}', que nao existe.")
        sys.exit(1)

    fn(codigo, porta_http, senha_forcada)
