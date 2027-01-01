# -*- coding: utf-8 -*-
"""
hermes_config -- configuracao da instalacao, num lugar so.

Ordem de precedencia (o ultimo vence):
  1. PADROES (abaixo): valores neutros, que servem para qualquer instalacao.
  2. Arquivo TOML da instalacao: HERMES_CONFIG (caminho) ou <raiz>/hermes.toml.
     O repositorio traz hermes.example.toml; o hermes.toml fica fora do git.
  3. Ajustes feitos pela interface (tabela config do banco), onde ja existem.
  4. Variaveis de ambiente (.env): so segredos e caminhos.

Senhas de DVR NAO entram aqui: ficam em credentials.json (credenciais.py).

Uso:
    from hermes_config import cfg
    cfg("dvr.porta_http_padrao")            # -> 80
    cfg("rotinas.monitor.intervalo_min", 15)

Sem dependencias fora da biblioteca padrao (tomllib, Python 3.11+), para poder
ser importado pelo painel, worker, bot, dvr_core e scripts avulsos.
"""
import copy
import os
import threading
import time
import tomllib

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

PADROES = {
    "instalacao": {
        "nome": "Hermes",
        # Fuso IANA das unidades (ex.: "America/Sao_Paulo"). Vazio = fuso do servidor.
        "fuso": "",
    },
    # Servidor web do painel (wsgi.py com Waitress).
    "servidor": {"host": "0.0.0.0", "porta": 5000, "threads": 24},
    # Portas locais usadas como trava de instancia unica (127.0.0.1).
    "travas": {"bot": 47891, "worker": 47892},
    # Pagina de consumo: como achar cada servico.
    #   modo "auto": servico Windows (NSSM) no Windows, processo nos outros SO.
    #   modo "windows" | "processo" forcam um dos dois.
    # Em modo processo, o servico e o processo python cuja linha de comando
    # contem o texto em "processos" (ex.: "wsgi.py").
    "consumo": {
        "modo": "auto",
        "processos": {
            "Hermes-Painel": "wsgi.py",
            "Hermes-Worker": "worker.py",
            "Hermes-Bot": "bot.py",
        },
    },
    "unidades": {
        # Codigo com sufixo, ex.: "4202 - B". O bot acha todas as unidades de
        # uma base ("4202") pelo que vem antes do separador. Vazio = sem sufixo.
        "separador_sufixo": " - ",
        # Nomes dos campos na interface e nas exportacoes (o banco nao muda).
        "rotulos": {
            "zona": "Zona", "zonas": "Zonas",
            "bairro": "Bairro", "bairros": "Bairros",
            "cliente": "Cliente", "clientes": "Clientes",
        },
        # Falha coletiva: o monitor agrupa os equipamentos por estes campos
        # ("zona" e/ou "cliente") e tambem pela rede inteira (nome_rede).
        "agrupar_falha_por": ["zona", "cliente"],
        "nome_rede": "Rede",
    },
    "dvr": {
        # Porta HTTP (ISAPI/RPC2/ONVIF) usada quando o cadastro nao diz outra.
        "porta_http_padrao": 80,
        # Portas extras testadas no fallback TCP do monitor.
        "portas_alternativas": [],
        # Porta de fabrica. Se o equipamento responde nela e nao na padrao, o
        # monitor marca DESCONFIGURADO (perdeu a configuracao). Sem efeito
        # quando e igual a porta_http_padrao.
        "porta_fabrica": 80,
        # Excecao por tipo de equipamento, ex.: { speed_dome = 80 }.
        "porta_http_por_tipo_equip": {},
        # NTP gravado nos equipamentos (ISAPI exige IP, nao nome).
        "ntp_servidor": "216.239.35.0",
        "ntp_intervalo_min": 60,
        # Fuso no formato ISAPI (ex.: "CST+3:00:00" = UTC-3). Vazio = calculado
        # a partir de instalacao.fuso.
        "fuso_isapi": "",
        # Fuso Intelbras/Dahua (RPC2): indice da lista do firmware (24 = UTC-04:00)
        # e nome (TimeZoneDesc). Vazio = calculado de instalacao.fuso.
        "fuso_rpc2": "",
        "fuso_rpc2_nome": "",
        # Cidade do fuso no menu Hikvision (campo windowsZone, V4.8x), ex.:
        # "SA Western Standard Time". Vazio = a acao "fuso" do corrigir_dvr nao grava.
        "fuso_windows": "",
        "marca_padrao": "hikvision",
        # Senha do admin ao padronizar/ativar um equipamento (configurar_dvr, ativar_dvr):
        #   manter         -> nao troca (padrao)
        #   fixa           -> admin.senha_admin_fixa do credentials.json
        #   prefixo_serial -> admin.prefixo_senha_admin + ultimos N digitos do serial
        "senha_admin": {"estrategia": "manter", "digitos_serial": 3},
    },
    "bot": {
        # URL base do painel para o bot (as variaveis PANEL_*_URL antigas ainda valem).
        "painel_url": "",   # vazio = http://127.0.0.1:<servidor.porta>
        # Valores iniciais do controle de acesso (depois a tela Configuracoes manda).
        "acesso": {
            "dias_uteis": False,
            "inicio": "00:00",
            "fim": "23:59",
        },
    },
    # Partes opcionais. Desligado: a rotina nao sobe e o item some do menu.
    "modulos": {
        "bot_telegram": True,      # bot.py e as telas Usuarios/Solicitacoes do painel
        "topologia": True,         # croquis interativos (/topologia)
        "mobile": True,            # versao smartphone (/m)
        "consumo": True,           # CPU/memoria dos servicos (/logs/consumo)
        "croqui_externo": False,   # painel/bot do croqui separado (outra pasta e porta)
    },
    "croqui_externo": {
        "pasta": "../../Bot_croqui",   # relativo a raiz do Hermes (CROQUI_DIR no .env tambem vale)
        "porta": 5100,
    },
    # Agente que mantem uma planilha de DVRs offline (agente_planilha_offline.py).
    "planilha_offline": {
        "dias_geral": 2,
        "dias_mais_de": 5,
        "aba_geral": "GERAL",
        "aba_mais_dias_prefixo": "OFF A MAIS DE",
        "secao_offline": "DVRS OFFLINE",
    },
    # ferramentas/checar_config.py: nome padrao do equipamento = "<prefixo> - <codigo>".
    # Prefixo por cliente (ex.: {"CLIENTE A" = "CA"}); cliente fora da lista = o proprio nome.
    "checar_config": {
        "prefixo_por_cliente": {},
    },
    # croqui_padrao: arquivo de app/topologia/croquis (sem .json). pontas: nomes no mapa do bot.
    "topologia": {"croqui_padrao": "exemplo", "pontas": ["Cidade A", "Cidade B"]},
    # Agente que checa, corrige e reinicia DVRs sozinho (ferramentas/agente_lote.py).
    # ESCREVE NOS EQUIPAMENTOS: desligado ate alguem ligar de proposito.
    "agente": {
        "ativo": False,
        "gabarito": "",            # codigo do DVR modelo, com que os outros sao comparados
        "inicio": "07:30",         # nao comeca DVR antes disto...
        "fim_dvr": "16:25",        # ...nem depois disto
        "fim_reinicio": "16:35",   # nem reinicia depois disto
        "avisar_telegram": True,   # aos admins do bot, quando o freio para o agente
        # Valores gravados pelas acoes do corrigir_dvr.py (iguais aos do gabarito).
        "idioma": "Portuguese",
        "regiao": "BR",
        "osd_data": "DD-MM-YYYY",
        "osd_fonte": "64*64",
    },
    # Cada rotina de fundo pode ser desligada com ativo = false.
    "rotinas": {
        "monitor":     {"intervalo_min": 15, "workers": 6},
        "diagnostico": {"intervalo_min": 120, "workers": 4},
        "serial":      {"intervalo_h": 24, "workers": 6},
        "retencao":    {"horario": "12:00", "workers": 6},
        # janela: horas em que a checagem de P/B pode rodar (luz do dia).
        "pb":          {"horario": "10:00", "janela": [8, 16], "workers": 6},
    },
}

_lock = threading.Lock()
_cache = {"dados": None, "arquivo": None, "mtime": None}


def caminho_arquivo():
    """Arquivo TOML da instalacao (pode nao existir). HERMES_CONFIG relativo: vale o da pasta
    atual; se nao houver, a partir da raiz do projeto (servico iniciado de outra pasta)."""
    caminho = os.environ.get("HERMES_CONFIG") or "hermes.toml"
    if os.environ.get("HERMES_CONFIG") and os.path.exists(caminho):
        return os.path.abspath(caminho)
    return os.path.join(RAIZ, caminho)


def _mesclar(base, extra):
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _mesclar(base[k], v)
        else:
            base[k] = v
    return base


def carregar(recarregar=False):
    """Dict com PADROES + arquivo da instalacao (em cache)."""
    arq = caminho_arquivo()
    try:
        mtime = os.path.getmtime(arq)
    except OSError:
        mtime = None
    with _lock:
        if (not recarregar and _cache["dados"] is not None
                and _cache["arquivo"] == arq and _cache["mtime"] == mtime):
            return _cache["dados"]
        dados = copy.deepcopy(PADROES)
        if mtime is not None:
            with open(arq, "rb") as f:
                _mesclar(dados, tomllib.load(f))
        _cache.update(dados=dados, arquivo=arq, mtime=mtime)
        return dados


def cfg(chave, padrao=None):
    """Valor por caminho pontuado ("dvr.porta_http_padrao")."""
    no = carregar()
    for parte in chave.split("."):
        if not isinstance(no, dict) or parte not in no:
            return padrao
        no = no[parte]
    return no


def rotulos():
    """Rotulos dos campos (unidades.rotulos), sempre com todas as chaves."""
    base = dict(PADROES["unidades"]["rotulos"])
    base.update({k: str(v) for k, v in (cfg("unidades.rotulos") or {}).items()})
    return base


def ativo(chave, padrao=True):
    """Liga/desliga: modulos.<nome> ou rotinas.<nome>.ativo."""
    return bool(cfg(chave, padrao))


def hora_minuto(chave, padrao="00:00"):
    """Le "HH:MM" da configuracao -> (hora, minuto)."""
    txt = str(cfg(chave, padrao) or padrao).strip()
    try:
        h, m = (int(x) for x in txt.split(":", 1))
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h, m
    except ValueError:
        pass
    h, m = padrao.split(":")
    return int(h), int(m)


def acesso_bot_padrao():
    """Valores iniciais do controle de acesso do bot (tabela config do banco)."""
    return {
        "access_timezone":      fuso(),
        "access_weekdays_only": "1" if cfg("bot.acesso.dias_uteis") else "0",
        "access_start_time":    "%02d:%02d" % hora_minuto("bot.acesso.inicio", "00:00"),
        "access_end_time":      "%02d:%02d" % hora_minuto("bot.acesso.fim", "23:59"),
    }


# ── Fuso ─────────────────────────────────────────────────────────────────────

def _fuso_do_sistema():
    """Nome IANA do fuso do servidor, quando da para descobrir; senao "UTC"."""
    tz = os.environ.get("TZ", "").lstrip(":")
    if "/" in tz:
        return tz
    try:
        alvo = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in alvo:
            return alvo.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    try:
        with open("/etc/timezone", encoding="utf-8") as f:
            nome = f.read().strip()
            if nome:
                return nome
    except OSError:
        pass
    return "UTC"


def fuso():
    """Fuso IANA da instalacao (instalacao.fuso ou o do servidor)."""
    return (str(cfg("instalacao.fuso", "") or "").strip()) or _fuso_do_sistema()


def _deslocamento_seg():
    """Deslocamento ATUAL de fuso() em relacao ao UTC, em segundos (UTC-4 = -14400)."""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return int(datetime.now(ZoneInfo(fuso())).utcoffset().total_seconds())
    except Exception:
        return -time.timezone


# Lista de fusos do firmware Intelbras/Dahua (RPC2, campo NTP.TimeZone):
# deslocamento em minutos -> indice.
_FUSOS_RPC2 = {
    0: 0, 60: 1, 120: 2, 180: 3, 210: 4, 240: 5, 270: 6, 300: 7, 330: 8, 345: 9,
    360: 10, 390: 11, 420: 12, 480: 13, 540: 14, 570: 15, 600: 16, 660: 17,
    720: 18, 780: 19, -60: 20, -120: 21, -180: 22, -210: 23, -240: 24, -300: 25,
    -360: 26, -420: 27, -480: 28, -540: 29, -600: 30, -660: 31, -720: 32,
}
# Nome que o firmware mostra (TimeZoneDesc) por indice, quando conhecido.
# O primeiro e o gravado; os demais sao aceitos sem regravar (mesmo deslocamento).
_NOMES_RPC2 = {
    24: ("Georgetown", "Manaus", "La Paz"),
}


def fuso_rpc2():
    """
    Fuso no formato RPC2 (Intelbras/Dahua): (indice, nome, nomes_aceitos).
    dvr.fuso_rpc2 (indice) e dvr.fuso_rpc2_nome mandam; senao o indice sai do
    deslocamento ATUAL de fuso(). nome vazio = nao mexe no TimeZoneDesc do equipamento.
    """
    explicito = cfg("dvr.fuso_rpc2", "")
    if explicito not in ("", None):
        indice = int(explicito)
    else:
        indice = _FUSOS_RPC2.get(_deslocamento_seg() // 60, 0)
    nome = str(cfg("dvr.fuso_rpc2_nome", "") or "").strip()
    aceitos = _NOMES_RPC2.get(indice, ())
    if nome:
        aceitos = (nome,) + tuple(n for n in aceitos if n != nome)
    else:
        nome = aceitos[0] if aceitos else ""
    return indice, nome, aceitos


def fuso_isapi():
    """
    Fuso no formato ISAPI/POSIX ("CST+4:00:00" = UTC-4: o sinal e invertido).
    dvr.fuso_isapi manda; senao e calculado pelo deslocamento ATUAL de fuso()
    (horario de verao nao e tratado: use dvr.fuso_isapi nesse caso).
    """
    explicito = str(cfg("dvr.fuso_isapi", "") or "").strip()
    if explicito:
        return explicito
    seg = _deslocamento_seg()
    sinal = "-" if seg > 0 else "+"
    seg = abs(seg)
    return f"CST{sinal}{seg // 3600}:{(seg % 3600) // 60:02d}:00"
