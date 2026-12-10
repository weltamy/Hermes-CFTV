# -*- coding: utf-8 -*-
"""Disponibilidade de gravacoes (dias retidos no HD): escada de janelas,
orcamento de tempo, relogio do DVR e classificacao (retencao_gravacao).
Constantes RETENCAO_* valem AQUI: para mudar em tempo de execucao altere
dvr_core.retencao.RETENCAO_X (atribuir dvr_tools.RETENCAO_X nao tem efeito).
(Fase 3f: recorte mecanico do dvr_tools.)"""
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from .sessao import _com_logout
from .config import HTTP_TIMEOUT, REQ_TIMEOUT, SERIE_ISAPI, SERIE_ONVIF, porta_http_de, porta_http_dvr
from .config import PORTA_HTTP_PADRAO, PORTA_FABRICA  # noqa: F401
from .http import _http
from .util import _titulo, _xml_val, _xml_iter
from .rpc2 import _rpc2_call, _workdir_getinfo
from .repo import carregar_dvr
from .datahora import _datetime_hikvision, _datetime_intelbras
from .coleta import _pre_verificar_acesso, _canais_ignorados_dados


# =============================================================================
# DISPONIBILIDADE DE GRAVACOES — dias de gravacao retidos no HD
# =============================================================================
# Mede quantos dias de gravacao o equipamento ainda tem em disco, perguntando
# pelo arquivo MAIS ANTIGO (mesmo protocolo do _gravacao_recente_*, invertendo
# a janela e pegando o primeiro resultado em vez do ultimo).
#
# Faixas (bordas pertencem sempre a faixa de baixo):
#   > 30 dias  -> CONFORME
#   20 a 30    -> REGULAR
#   10 a 20    -> ALERTA
#   <= 10      -> CRITICO
#
# ARMADILHA (tratada em classificar_retencao): HD que ainda NAO deu a volta.
# DVR novo, HD trocado ou recem-formatado tem poucos dias de gravacao porque
# ainda esta enchendo — nao porque a retencao seja curta. Sem esse tratamento
# todo HD trocado apareceria CRITICO no dia seguinte. Por isso: HD com uso
# abaixo de RETENCAO_HD_CHEIO_PCT nao e classificado pelos dias medidos; e
# projetado (dias / uso * 100) ou marcado EM_FORMACAO quando o uso e baixo
# demais para projetar.
# =============================================================================

def _hd_uso_dados(ip, porta, tipo, auth_obj=None, session_id=None) -> dict:
    """
    Leitura silenciosa e numerica do HD — capacidade, livre, uso e status.
    Existe porque _hd_isapi/_hd_intelbras imprimem e o _hd_intelbras nao
    retorna valores; classificar_retencao precisa do uso do HD para distinguir
    retencao curta de HD que ainda esta enchendo.

    Retorna {"cap_gb": float, "liv_gb": float, "uso_pct": float|None,
             "status": str, "erro": str}.
    uso_pct None = nao foi possivel medir.
    """
    vazio = {"cap_gb": 0.0, "liv_gb": 0.0, "uso_pct": None, "status": "", "erro": ""}

    if tipo in SERIE_ISAPI:
        url = f"http://{ip}:{porta}/ISAPI/ContentMgmt/Storage"
        try:
            r = _http.get(url, auth=auth_obj, timeout=REQ_TIMEOUT)
        except Exception as e:
            vazio["erro"] = type(e).__name__
            return vazio
        if r.status_code != 200:
            vazio["erro"] = f"HTTP {r.status_code}"
            return vazio
        try:
            root = ET.fromstring(r.text)
        except Exception:
            vazio["erro"] = "XML invalido"
            return vazio

        cap_mb = liv_mb = 0
        status = ""
        for hd in _xml_iter(root, "hdd"):
            c = int(_xml_val(hd, "capacity") or 0)
            if c <= 0:
                continue
            cap_mb += c
            liv_mb += int(_xml_val(hd, "freeSpace") or 0)
            st = (_xml_val(hd, "status") or "").strip()
            if st and (not status or st.lower() not in ("ok", "normal")):
                status = st
        if cap_mb <= 0:
            vazio["erro"] = "nenhum HD detectado"
            vazio["status"] = "nao detectado"
            return vazio
        cap_gb = round(cap_mb / 1024, 1)
        liv_gb = round(liv_mb / 1024, 1)
        return {"cap_gb": cap_gb, "liv_gb": liv_gb,
                "uso_pct": round((cap_gb - liv_gb) / cap_gb * 100, 1),
                "status": status or "ok", "erro": ""}

    # Intelbras (RPC2)
    resp = _rpc2_call(ip, porta, session_id, "StorageDeviceManager.getDeviceInfos",
                      {"volume": "InvidualPhysicalVolume"})
    devices = []
    if resp.get("result") is True:
        devices = (resp.get("params", {}).get("device") or
                   resp.get("params", {}).get("infos") or [])
    if not devices:
        vazio["erro"] = "nenhum HD detectado"
        vazio["status"] = "nao detectado"
        return vazio

    total_b = free_b = 0
    is_err  = False
    r_wd   = _rpc2_call(ip, porta, session_id, "workDirectory.factory.instance")
    if isinstance(r_wd.get("result"), int):
        r_info = _workdir_getinfo(ip, porta, session_id, r_wd["result"])
        if r_info.get("result") is True:
            info    = r_info.get("params", {}).get("info", {})
            free_b  = int(info.get("FreeSpace",  0) or 0)
            total_b = int(info.get("TotalSpace", 0) or 0)
            is_err  = bool(info.get("IsError", False))

    if total_b == 0:
        for dev in devices:
            total_b += int(dev.get("Capacity", 0) or 0)
    if total_b <= 0:
        vazio["erro"] = "capacidade zero"
        vazio["status"] = "nao detectado"
        return vazio

    estados = [str(d.get("State", "")).strip() for d in devices if d.get("State")]
    ruim    = [s for s in estados if s.lower() not in ("running", "ok", "normal")]
    status  = ("erro" if is_err else (ruim[0] if ruim else "ok"))

    cap_gb = round(total_b / 1024 ** 3, 1)
    liv_gb = round(free_b  / 1024 ** 3, 1)
    return {"cap_gb": cap_gb, "liv_gb": liv_gb,
            "uso_pct": round((cap_gb - liv_gb) / cap_gb * 100, 1) if cap_gb > 0 else None,
            "status": status, "erro": ""}


RETENCAO_CONFORME_MIN = 30      # acima disso -> CONFORME
RETENCAO_REGULAR_MIN  = 20      # acima disso -> REGULAR
RETENCAO_ALERTA_MIN   = 10      # acima disso -> ALERTA; ate isso -> CRITICO

RETENCAO_JANELA_DIAS  = 90      # janela da busca pelo arquivo mais antigo
RETENCAO_TIMEOUT      = 15      # leitura; a busca em janela larga e mais lenta que HTTP_TIMEOUT
RETENCAO_CONECTA      = 5       # timeout de conexao (separado da leitura)
RETENCAO_MAX_CANAIS   = 3       # canais sondados por equipamento

# Fallback para firmware que engasga com janela larga: reduz a janela em degraus.
# Uma janela menor da a MESMA resposta desde que o arquivo mais antigo esteja
# dentro dela; quando o valor bate no teto da janela, e marcado como truncado
# (o real pode ser maior) — irrelevante para a classificacao acima de 30 dias.
RETENCAO_JANELAS = (90, 45, 31, 15)

# Teto de sanidade. Nenhuma unidade da rede mantem mais de ~360 dias, nem com
# HD de 2TB. Valor acima disso e SEMPRE timestamp corrompido, nao retencao:
# o 970 - A devolveu "20697 dias" porque um arquivo ficou indexado com data de
# 1969 (epoch zero) depois de um periodo gravando com o relogio errado.
# Ao encontrar um assim, pula para o proximo resultado em vez de descartar o
# canal — por isso a busca pede varios resultados, nao apenas o mais antigo.
RETENCAO_MAX_DIAS      = 365
RETENCAO_MAX_RESULTADOS = 8     # candidatos por busca, para pular os corrompidos
RETENCAO_FUTURO_TOL_SEG = 3600  # timestamp ate 1h no futuro = desvio de relogio

# Relogio do proprio DVR. Os timestamps das gravacoes estao na base de tempo
# DELE, entao a idade correta e "agora do DVR" menos "data do arquivo".
# Abaixo da tolerancia nao compensa (nao muda a contagem em dias); acima do
# maximo a base de tempo e inutilizavel e a medida vira SEM_DADOS.
RETENCAO_RELOGIO_TOL_SEG = 3600          # 1 hora
RETENCAO_RELOGIO_MAX_SEG = 30 * 86400    # 30 dias

# Janela larga que expira significa firmware/link que nao aguenta a busca:
# nao vale descer degrau por degrau (cada tentativa custa o timeout inteiro).
# Ao primeiro TIMEOUT, pula direto para as janelas curtas.
RETENCAO_JANELAS_CURTAS = (31, 15)

# Timeout de leitura por janela — janela curta que nao responde em 6s nao vai
# responder em 15s, e o orcamento e o mesmo para todo mundo.
def _retencao_timeout(janela):
    if janela >= 90: return RETENCAO_TIMEOUT
    if janela >= 45: return 8
    return 6

# Orcamento de tempo por equipamento. Unidade com internet ruim nao pode
# travar a rodada: ao estourar, vale o que ja foi medido.
RETENCAO_ORCAMENTO_SEG = 30

# Erros que valem nova tentativa mais tarde. Sondagem ao vivo do JFL 1005:
# quatro execucoes seguidas, tres com ReadTimeout e a quarta devolvendo 69 dias
# pela janela de 90 — o equipamento responde, o link e que e intermitente.
# 404 (firmware sem a busca), falha de autenticacao e "sem canal com camera"
# NAO entram: nao mudam em minutos.
RETENCAO_ERROS_RETENTAVEIS = (
    "timeout", "orcamento", "connection", "connectionerror",
    "sslerror", "chunked", "remotedisconnected", "protocolerror",
)


def erro_retentavel(texto) -> bool:
    """True quando a falha e transitoria (link/timeout) e vale nova tentativa."""
    t = str(texto or "").lower()
    return any(marca in t for marca in RETENCAO_ERROS_RETENTAVEIS)

RETENCAO_HD_CHEIO_PCT = 95.0    # uso a partir do qual o HD ja deu a volta
RETENCAO_HD_MIN_PROJ  = 15.0    # abaixo desse uso a projecao e ruido -> EM_FORMACAO

RETENCAO_ROTULO = {
    "CONFORME":    "Conforme",
    "REGULAR":     "Regular",
    "ALERTA":      "Alerta",
    "CRITICO":     "Critico",
    "EM_FORMACAO": "Em formacao",
    "SEM_DADOS":   "Sem dados",
    "N/A":         "N/A",
}


def classificar_retencao(dias, hd_uso_pct=None, hd_status="",
                         sem_armazenamento=False, truncado_em=None) -> dict:
    """
    Traduz dias medidos + estado do HD em classe de disponibilidade.
    Fonte unica da regra — painel, relatorios, bot e diagnostico usam esta.

    Retorna:
      {
        "classe":         CONFORME|REGULAR|ALERTA|CRITICO|EM_FORMACAO|SEM_DADOS|N/A,
        "rotulo":         texto para exibicao,
        "dias":           dias medidos (int) ou None,
        "dias_efetivo":   dias usados na classificacao (medido ou projetado),
        "projetado":      True quando a classe veio da projecao (HD nao cheio),
        "motivo":         explicacao curta de uma linha,
      }

    Exemplos:
      classificar_retencao(45)                       -> CONFORME
      classificar_retencao(24, hd_uso_pct=99)        -> REGULAR
      classificar_retencao(8,  hd_uso_pct=99)        -> CRITICO
      classificar_retencao(8,  hd_uso_pct=25)        -> REGULAR (proj. 32 d)
      classificar_retencao(3,  hd_uso_pct=6)         -> EM_FORMACAO
      classificar_retencao(30, truncado_em=31)       -> REGULAR (piso, pode ser mais)
      classificar_retencao(14, truncado_em=15)       -> SEM_DADOS (indeterminado)

    `truncado_em`: janela (dias) que produziu o valor, quando o valor bateu no
    teto dela. Nesse caso `dias` e um PISO, nao a medida. Um piso baixo nao
    pode virar ALERTA/CRITICO — um DVR com 60 dias medido numa janela de 15
    apareceria como alerta falso. Piso acima de RETENCAO_REGULAR_MIN pode ser
    classificado (o pessimismo para em REGULAR e nao alarma ninguem); abaixo
    disso a medida e indeterminada -> SEM_DADOS.
    """
    def _out(classe, dias_ef=None, projetado=False, motivo=""):
        return {
            "classe":       classe,
            "rotulo":       RETENCAO_ROTULO.get(classe, classe),
            "dias":         dias if isinstance(dias, int) and dias >= 0 else None,
            "dias_efetivo": dias_ef,
            "projetado":    projetado,
            "motivo":       motivo,
        }

    def _faixa(d):
        if d > RETENCAO_CONFORME_MIN: return "CONFORME"
        if d > RETENCAO_REGULAR_MIN:  return "REGULAR"
        if d > RETENCAO_ALERTA_MIN:   return "ALERTA"
        return "CRITICO"

    if sem_armazenamento:
        return _out("N/A", motivo="equipamento sem armazenamento local")

    if dias is None or not isinstance(dias, int) or dias < 0:
        return _out("SEM_DADOS", motivo="nao foi possivel consultar as gravacoes")

    # HD em erro ou ausente: o numero de dias nao representa retencao real.
    # Valores vistos em producao: 'ok', '', 'error', 'notexist',
    # 'n/d (sem armazenamento)', 'nao detectado'.
    st = str(hd_status or "").strip().upper()
    if st and any(m in st for m in ("ERRO", "ERROR", "FAIL", "UNFORMAT",
                                     "ABNORMAL", "NOTEXIST", "NOT EXIST",
                                     "NAO DETECTADO", "SMART")):
        return _out("SEM_DADOS", motivo=f"HD em erro ({hd_status})")

    # Valor truncado pelo teto de uma janela reduzida: `dias` e um piso.
    if truncado_em and dias >= int(truncado_em) - 1:
        if dias <= RETENCAO_REGULAR_MIN:
            return _out("SEM_DADOS", dias_ef=dias,
                        motivo=(f"medido so ate {int(truncado_em)} dias "
                                f"(janela reduzida por lentidao) — pode ser maior"))
        return _out(_faixa(dias), dias_ef=dias,
                    motivo=(f"pelo menos {dias} dias "
                            f"(janela de {int(truncado_em)} dias) — pode ser maior"))

    # Ja passou de 30 dias: conforme, independente do enchimento do HD.
    if dias > RETENCAO_CONFORME_MIN:
        return _out("CONFORME", dias_ef=dias,
                    motivo=f"{dias} dias em disco")

    try:
        uso = float(hd_uso_pct) if hd_uso_pct is not None else None
    except (TypeError, ValueError):
        uso = None

    # HD ainda nao deu a volta -> os dias medidos sao idade do HD, nao retencao.
    if uso is not None and 0 < uso < RETENCAO_HD_CHEIO_PCT:
        if uso < RETENCAO_HD_MIN_PROJ:
            return _out("EM_FORMACAO", dias_ef=dias,
                        motivo=f"HD com {uso:.0f}% de uso — gravacao ainda acumulando")
        proj = int(round(dias * 100.0 / uso))
        return _out(_faixa(proj), dias_ef=proj, projetado=True,
                    motivo=f"{dias} dias com HD em {uso:.0f}% — projecao {proj} dias")

    # HD cheio (ou uso desconhecido): classifica pelo medido.
    sufixo = "" if uso is not None else " (uso do HD desconhecido)"
    return _out(_faixa(dias), dias_ef=dias,
                motivo=f"{dias} dias em disco{sufixo}")


def _relogio_dvr(ip, porta, tipo, auth_obj=None, session_id=None) -> dict:
    """
    Le o relogio do proprio DVR, sem imprimir nada.

    Existe porque os timestamps das gravacoes estao na base de tempo do
    equipamento: se o relogio dele esta 3 dias adiantado, medir a idade contra
    o relogio do servidor devolve 3 dias a mais de "retencao".

    Retorna {"dt": datetime|None, "diff_seg": int, "erro": str}.
    diff_seg e ASSINADO (dvr - local): positivo = DVR adiantado.
    """
    out = {"dt": None, "diff_seg": 0, "erro": ""}
    try:
        if tipo in SERIE_ISAPI:
            info, err = _datetime_hikvision(ip, porta, auth_obj)
        else:
            info, err = _datetime_intelbras(ip, porta, session_id)
    except Exception as e:
        out["erro"] = type(e).__name__
        return out

    if not info or not info.get("datetime_str"):
        out["erro"] = err or "sem data/hora"
        return out

    bruto = str(info["datetime_str"])[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(bruto, fmt)
            out["dt"]       = dt
            out["diff_seg"] = int((dt - datetime.now()).total_seconds())
            return out
        except ValueError:
            continue
    out["erro"] = f"formato: {bruto}"
    return out


def _idade_plausivel(dt, referencia):
    """
    Traduz um timestamp de arquivo em dias de idade, ou explica por que ele nao
    serve. Devolve (dias|None, motivo).

    Rejeita timestamp no futuro (relogio adiantado gera idade negativa, que
    clampada a zero viraria CRITICO falso) e idade acima de RETENCAO_MAX_DIAS.
    """
    delta = (referencia - dt).total_seconds()
    if delta < -RETENCAO_FUTURO_TOL_SEG:
        return None, f"timestamp no futuro ({dt:%Y-%m-%d})"
    dias = max(0, int(delta // 86400))
    if dias > RETENCAO_MAX_DIAS:
        return None, f"timestamp implausivel: {dias} dias ({dt:%Y-%m-%d})"
    return dias, ""


def _retencao_isapi(ip, porta, auth_obj, canal, janela_dias=None, timeout=None,
                    referencia=None) -> dict:
    """
    Hikvision/JFL — arquivo mais antigo do canal via ISAPI/ContentMgmt/search.
    searchResultPostion=0 devolve os PRIMEIROS matches da janela, em ordem
    cronologica crescente. Pede RETENCAO_MAX_RESULTADOS candidatos e devolve o
    primeiro PLAUSIVEL: arquivo indexado com data corrompida (epoch zero, por
    exemplo) aparece antes dos reais e daria "20697 dias" de retencao.

    Retorna {"dias": int|None, "desde": str, "metodo": str, "erro": str}.
    """
    import uuid
    janela = janela_dias or RETENCAO_JANELA_DIAS
    agora  = datetime.now()
    ref    = referencia or agora          # base de tempo do DVR, se conhecida
    inicio = ref - timedelta(days=janela)

    def fmt(dt): return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    track = canal * 100 + 1
    body  = (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<CMSearchDescription>'
        f'<searchID>{str(uuid.uuid4()).upper()}</searchID>'
        f'<trackList><trackID>{track}</trackID></trackList>'
        f'<timeSpanList><timeSpan>'
        f'<startTime>{fmt(inicio)}</startTime><endTime>{fmt(ref)}</endTime>'
        f'</timeSpan></timeSpanList>'
        f'<maxResults>{RETENCAO_MAX_RESULTADOS}</maxResults>'
        f'<searchResultPostion>0</searchResultPostion>'
        f'<metadataList><metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor></metadataList>'
        f'</CMSearchDescription>'
    )
    url = f"http://{ip}:{porta}/ISAPI/ContentMgmt/search"
    try:
        r = _http.post(url, data=body.encode("utf-8"), auth=auth_obj,
                          headers={"Content-Type": "application/xml"},
                          timeout=(RETENCAO_CONECTA,
                                   timeout or _retencao_timeout(janela)))
    except Exception as e:
        return {"dias": None, "desde": "", "metodo": "janela",
                "erro": f"{type(e).__name__}"}

    if r.status_code == 404:
        return {"dias": None, "desde": "", "metodo": "janela",
                "erro": "busca nao suportada (404)"}
    if r.status_code != 200:
        return {"dias": None, "desde": "", "metodo": "janela",
                "erro": f"HTTP {r.status_code}"}

    try:
        root = ET.fromstring(r.text)
    except Exception:
        return {"dias": None, "desde": "", "metodo": "janela", "erro": "XML invalido"}

    itens = list(_xml_iter(root, "searchMatchItem"))
    if not itens:
        # Janela respondida e vazia: nao ha gravacao nenhuma nos ultimos `janela` dias.
        return {"dias": 0, "desde": "", "metodo": "janela", "erro": "",
                "descartados": 0}

    descartados, motivos = 0, []
    for item in itens:
        span = list(_xml_iter(item, "timeSpan"))
        if not span:
            continue
        bruto = _xml_val(span[0], "startTime") or _xml_val(span[0], "endTime")
        if not bruto:
            continue
        try:
            dt = datetime.strptime(bruto.replace("T", " ").replace("Z", "")[:19],
                                   "%Y-%m-%d %H:%M:%S")
        except Exception:
            descartados += 1; motivos.append("timestamp ilegivel")
            continue

        dias, motivo = _idade_plausivel(dt, ref)
        if dias is None:
            descartados += 1; motivos.append(motivo)
            continue
        return {"dias": dias, "desde": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "metodo": "janela", "descartados": descartados,
                "erro": (f"{descartados} registro(s) com data corrompida "
                         f"({motivos[0]})" if descartados else "")}

    return {"dias": None, "desde": "", "metodo": "janela",
            "descartados": descartados,
            "erro": (f"todos os {descartados} registros com data corrompida "
                     f"({motivos[0]})" if motivos else "match sem timeSpan")}


def _retencao_rpc2(ip, porta, session_id, canal, janela_dias=None, timeout=None,
                   referencia=None) -> dict:
    """
    Intelbras — arquivo mais antigo do canal via mediaFileFind.
    findFile a partir de agora-janela + findNextFile(count=1): o primeiro
    resultado e o mais antigo do periodo.

    `canal` e 1-based na entrada (convertido para 0-based no RPC).
    """
    janela = janela_dias or RETENCAO_JANELA_DIAS
    agora  = datetime.now()
    ref    = referencia or agora          # base de tempo do DVR, se conhecida
    inicio = ref - timedelta(days=janela)

    def _fmt_dahua(dt):
        return f"{dt.year}-{dt.month}-{dt.day} {dt.strftime('%H:%M:%S')}"

    url_rpc = f"http://{ip}:{porta}/RPC2"
    hdrs    = {"Content-Type": "application/json"}
    req_id  = [900]
    tmo     = timeout or _retencao_timeout(janela)

    def rpc(payload, timeout=None):
        try:
            r = _http.post(url_rpc, json=payload, headers=hdrs,
                              timeout=timeout or (RETENCAO_CONECTA, HTTP_TIMEOUT))
            return r.json() if r.status_code == 200 else {"result": False}
        except Exception:
            return {"result": False}

    def nid():
        req_id[0] += 1; return req_id[0]

    r_c    = rpc({"method": "mediaFileFind.factory.create", "params": None,
                  "id": nid(), "session": session_id})
    obj_id = r_c.get("result")
    if not isinstance(obj_id, int):
        return {"dias": None, "desde": "", "metodo": "janela",
                "erro": "create falhou"}

    try:
        r_f = rpc({"method": "mediaFileFind.findFile",
                   "params": {"condition": {
                       "StartTime": _fmt_dahua(inicio), "EndTime": _fmt_dahua(ref),
                       "Types": ["dav"], "Flags": None, "Events": ["*"],
                       "Channel": canal - 1, "VideoStream": "Main",
                   }},
                   "id": nid(), "session": session_id, "object": obj_id},
                  timeout=(RETENCAO_CONECTA, tmo))

        if r_f.get("result") is not True:
            return {"dias": None, "desde": "", "metodo": "janela",
                    "erro": "findFile falhou"}

        r_n = rpc({"method": "mediaFileFind.findNextFile",
                   "params": {"count": RETENCAO_MAX_RESULTADOS},
                   "id": nid(), "session": session_id, "object": obj_id},
                  timeout=(RETENCAO_CONECTA, tmo))
        p     = r_n.get("params", {})
        infos = p.get("infos", []) or []
        if not infos:
            # Busca respondida e vazia: sem gravacao na janela.
            return {"dias": 0, "desde": "", "metodo": "janela", "erro": "",
                    "descartados": 0}

        # Mesma logica do ISAPI: primeiro candidato PLAUSIVEL, pulando arquivo
        # indexado com data corrompida.
        descartados, motivos = 0, []
        for info in infos:
            bruto = info.get("StartTime", "") or info.get("EndTime", "")
            if not bruto:
                continue
            try:
                dt = datetime.strptime(str(bruto)[:19], "%Y-%m-%d %H:%M:%S")
            except Exception:
                descartados += 1; motivos.append("timestamp ilegivel")
                continue

            dias, motivo = _idade_plausivel(dt, ref)
            if dias is None:
                descartados += 1; motivos.append(motivo)
                continue
            return {"dias": dias, "desde": dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "metodo": "janela", "descartados": descartados,
                    "erro": (f"{descartados} registro(s) com data corrompida "
                             f"({motivos[0]})" if descartados else "")}

        return {"dias": None, "desde": "", "metodo": "janela",
                "descartados": descartados,
                "erro": (f"todos os {descartados} registros com data corrompida "
                         f"({motivos[0]})" if motivos else "info sem StartTime")}
    finally:
        rpc({"method": "mediaFileFind.close", "params": None,
             "id": nid(), "session": session_id, "object": obj_id})


def _retencao_canal(ip, porta, tipo, canal, auth_obj, session_id,
                    prazo=None, referencia=None) -> dict:
    """
    Mede os dias do canal reduzindo a janela em degraus ate uma responder.
    Cada degrau e UMA requisicao de UM canal.

    Duas coisas aprendidas na sondagem ao vivo:
      - reaproveitar _gravacao_recente_* no fallback varria todos os canais a
        cada faixa (3 canais x 3 faixas = 9 buscas); um JFL levou 110s;
      - janela larga que da TIMEOUT indica firmware/link que nao aguenta a
        busca — descer 90 -> 45 -> 31 gasta o orcamento inteiro em tentativas
        que tambem vao expirar. Ao primeiro timeout, pula para as curtas.

    Acrescenta ao retorno:
      "janela"    janela (dias) que respondeu
      "truncado"  True quando o valor bateu no teto da janela (real pode ser maior)
    """
    import time as _t
    ultimo = {"dias": None, "desde": "", "metodo": "janela", "erro": "nao tentado",
              "janela": 0, "truncado": False}

    fila     = list(RETENCAO_JANELAS)
    ja_pulou = False

    while fila:
        janela = fila.pop(0)
        if prazo is not None and _t.monotonic() >= prazo:
            ultimo["erro"] = f"orcamento de tempo esgotado ({ultimo.get('erro','')})"[:120]
            return ultimo

        # Nao inicia uma tentativa que nao cabe no que resta do orcamento.
        if prazo is not None:
            resta = prazo - _t.monotonic()
            if resta < _retencao_timeout(janela) * 0.6:
                menor = min(RETENCAO_JANELAS)
                if janela != menor and resta > _retencao_timeout(menor) * 0.6:
                    fila = [menor]
                    continue
                ultimo["erro"] = f"orcamento de tempo esgotado ({ultimo.get('erro','')})"[:120]
                return ultimo

        if tipo in SERIE_ISAPI:
            res = _retencao_isapi(ip, porta, auth_obj, canal, janela_dias=janela,
                                  referencia=referencia)
        else:
            res = _retencao_rpc2(ip, porta, session_id, canal, janela_dias=janela,
                                 referencia=referencia)

        if res.get("dias") is not None:
            res["janela"]   = janela
            res["truncado"] = res["dias"] >= janela - 1
            return res

        ultimo = dict(res, janela=janela, truncado=False)
        erro   = str(res.get("erro", ""))

        # 404 = firmware sem a busca: reduzir a janela nao muda nada.
        if "404" in erro:
            return ultimo

        # Timeout na janela larga: vai direto para as curtas.
        if not ja_pulou and ("Timeout" in erro or "timeout" in erro.lower()):
            ja_pulou = True
            fila = [j for j in RETENCAO_JANELAS_CURTAS if j < janela]

    return ultimo


def _retencao_dados(ip, porta_http, tipo, canais, auth_obj, session_id,
                    canais_ignorados=None, hd_uso_pct=None, hd_status="",
                    sem_armazenamento=False, max_canais=None,
                    orcamento_seg=None, checar_relogio=True) -> dict:
    """
    Versao silenciosa para uso nas threads. Sonda ate `max_canais` canais com
    camera e resolve a classe com classificar_retencao.

    `dias` do equipamento = MAIOR entre os canais medidos (profundidade real do
    HD). `dias_min` = menor entre os canais que TEM gravacao; canal com 0 dias
    nao entra no minimo — 0 significa "nao esta gravando", que e o dominio de
    canais_desconfig, e nao retencao curta. Os canais em 0 saem em
    `canais_sem_gravacao`.

    Quando `canais_ignorados` nao e informado, a deteccao e feita aqui com
    _canais_ignorados_dados — sondar canal sem camera devolvia 0 dias e
    rebaixava o equipamento inteiro.

    `orcamento_seg` limita o tempo total gasto no equipamento (unidade com
    internet ruim nao trava a rodada); ao estourar, vale o que ja foi medido.

    Retorna:
      {
        "dias": int|None, "dias_min": int|None, "desde": str,
        "classe": str, "rotulo": str, "dias_efetivo": int|None,
        "projetado": bool, "motivo": str, "aprox": bool,
        "canais_sondados": [..], "canais_sem_gravacao": [..],
        "canais_ignorados": [..], "detalhe": {canal: {...}},
        "segundos": float, "erro": str,
      }
    """
    import time as _t
    t0         = _t.monotonic()
    max_canais = max_canais or RETENCAO_MAX_CANAIS
    orcamento  = RETENCAO_ORCAMENTO_SEG if orcamento_seg is None else orcamento_seg
    prazo      = (t0 + orcamento) if orcamento else None

    base = {"dias": None, "dias_min": None, "desde": "", "aprox": False,
            "janela": 0, "canais_sondados": [], "canais_sem_gravacao": [],
            "canais_ignorados": [], "detalhe": {}, "segundos": 0.0, "erro": "",
            "retentavel": False, "relogio_diff_seg": 0, "relogio_erro": "",
            "descartados": 0}

    def _fechar(b):
        b["segundos"] = round(_t.monotonic() - t0, 1)
        # Vale nova tentativa quando nada foi medido por falha transitoria, ou
        # quando so uma janela curta respondeu (piso indeterminado).
        b["retentavel"] = bool(
            (b["dias"] is None and erro_retentavel(b.get("erro", "")))
            or (b.get("classe") == "SEM_DADOS" and b.get("aprox"))
        )
        return b

    if sem_armazenamento:
        base.update(classificar_retencao(None, sem_armazenamento=True))
        return _fechar(base)

    if tipo in SERIE_ONVIF:
        base.update(classificar_retencao(None))
        base["erro"]   = "familia ONVIF sem API de busca de gravacao"
        base["motivo"] = base["erro"]
        return _fechar(base)

    # Canais sem camera: usa a lista do chamador (o diagnostico ja detectou)
    # ou detecta aqui. Sem isso, canal vazio devolve 0 dias.
    if canais_ignorados is None:
        try:
            ignorados = _canais_ignorados_dados(ip, porta_http, tipo, canais,
                                                auth_obj, session_id)
        except Exception as e:
            ignorados = set()
            base["erro"] = f"deteccao de canais: {type(e).__name__}"
    else:
        ignorados = set(canais_ignorados)

    # ── Relogio do DVR ───────────────────────────────────────────────────
    # Os timestamps das gravacoes estao na base de tempo do equipamento. Se o
    # relogio dele esta deslocado, medir contra o relogio do servidor devolve
    # retencao errada — o 970 - A gravou um periodo com data errada.
    referencia = None
    if checar_relogio:
        rel = _relogio_dvr(ip, porta_http, tipo, auth_obj, session_id)
        base["relogio_erro"] = rel.get("erro", "")
        if rel.get("dt"):
            diff = int(rel["diff_seg"])
            base["relogio_diff_seg"] = diff
            if abs(diff) > RETENCAO_RELOGIO_MAX_SEG:
                # Base de tempo inutilizavel: medir daria numero sem sentido.
                base.update(classificar_retencao(None, hd_uso_pct=hd_uso_pct,
                                                  hd_status=hd_status))
                dias_off = abs(diff) // 86400
                base["erro"] = f"relogio do DVR desajustado em {dias_off} dia(s)"
                base["motivo"] = (f"relogio do DVR desajustado em {dias_off} dia(s) "
                                  f"— corrigir a data antes de medir")
                return _fechar(base)
            if abs(diff) > RETENCAO_RELOGIO_TOL_SEG:
                # Compensa: idade = agora-do-DVR menos data-do-arquivo.
                referencia = rel["dt"]

    base["canais_ignorados"] = sorted(ignorados)
    alvos = [c for c in range(1, int(canais or 0) + 1) if c not in ignorados][:max_canais]

    if not alvos:
        base.update(classificar_retencao(None, hd_uso_pct=hd_uso_pct,
                                          hd_status=hd_status))
        base["erro"]   = "nenhum canal com camera para sondar"
        base["motivo"] = base["erro"]
        return _fechar(base)

    medidos, erros = [], []
    for i, canal in enumerate(alvos):
        # Ja tem uma medicao boa e o tempo esta acabando: nao insiste.
        if prazo is not None and i > 0 and medidos and _t.monotonic() >= prazo:
            erros.append("demais canais nao sondados (tempo)")
            break

        res = _retencao_canal(ip, porta_http, tipo, canal, auth_obj, session_id,
                              prazo=prazo, referencia=referencia)
        base["detalhe"][canal] = res
        base["canais_sondados"].append(canal)
        base["descartados"] += int(res.get("descartados") or 0)

        if res.get("dias") is None:
            if res.get("erro"):
                erros.append(f"c{canal}:{res['erro']}")
            continue
        if res["dias"] <= 0:
            # Canal com camera que nao gravou nada na janela: e desconfiguracao,
            # nao retencao curta. Nao entra no minimo.
            base["canais_sem_gravacao"].append(canal)
            continue
        medidos.append((res["dias"], res.get("desde", ""),
                        bool(res.get("truncado")), res.get("janela") or 0))

    base["erro"] = "; ".join(erros)[:200]

    if not medidos:
        # Nenhum canal com gravacao. Se todos responderam 0, e conclusivo.
        if base["canais_sem_gravacao"] and not erros:
            base["dias"] = base["dias_min"] = 0
            base.update(classificar_retencao(0, hd_uso_pct=hd_uso_pct,
                                              hd_status=hd_status))
            base["motivo"] = ("nenhum canal com gravacao na janela — "
                              "verificar configuracao de gravacao")
        else:
            base.update(classificar_retencao(None, hd_uso_pct=hd_uso_pct,
                                              hd_status=hd_status))
        return _fechar(base)

    medidos.sort(key=lambda t: t[0])
    maior            = medidos[-1]
    base["dias"]     = maior[0]
    base["desde"]    = maior[1]
    base["dias_min"] = medidos[0][0]
    base["aprox"]    = maior[2]          # valor truncado pelo teto da janela
    base["janela"]   = maior[3]
    base.update(classificar_retencao(
        base["dias"], hd_uso_pct=hd_uso_pct, hd_status=hd_status,
        truncado_em=(maior[3] if maior[2] else None)))

    extras = []
    if referencia is not None:
        h = abs(base["relogio_diff_seg"]) // 3600
        extras.append(f"medido no relogio do DVR ({h}h de desvio)")
    if base["descartados"]:
        extras.append(f"{base['descartados']} registro(s) com data corrompida ignorados")
    if extras:
        base["motivo"] = f"{base['motivo']} — " + "; ".join(extras)
    return _fechar(base)


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def retencao_gravacao(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Mostra quantos dias de gravacao o equipamento tem em disco e a classe
    de disponibilidade (CONFORME / REGULAR / ALERTA / CRITICO).

    Considera o enchimento do HD: HD trocado ou recem-formatado tem poucos dias
    porque ainda esta acumulando — nesse caso a classe vem da projecao.

    Exemplos:
      retencao_gravacao("482")
      retencao_gravacao("46 - A")
      retencao_gravacao("163 - A")
    """
    dvr = carregar_dvr(codigo)
    if not dvr:
        return
    porta_http = porta_http_dvr(dvr, porta_http)

    _titulo(f"DISPONIBILIDADE DE GRAVACOES  |  {dvr['codigo']}  |  {dvr['ip']}")
    print(f"  Modelo  : {dvr['modelo']}")
    print(f"  Tipo    : {dvr['tipo']}")
    print(f"  Canais  : {dvr['canais']}")
    print(f"  Janela  : ultimos {RETENCAO_JANELA_DIAS} dias")
    print(f"  Faixas  : >{RETENCAO_CONFORME_MIN}d CONFORME | "
          f">{RETENCAO_REGULAR_MIN}d REGULAR | "
          f">{RETENCAO_ALERTA_MIN}d ALERTA | resto CRITICO")

    if dvr.get("sem_armazenamento"):
        print(f"\n  N/A  {dvr['tipo_equipamento'] if dvr.get('tipo_equipamento') else 'equipamento'} "
              f"sem armazenamento local — nada a medir\n")
        return

    acesso = _pre_verificar_acesso(dvr, porta_http)
    if acesso["status"] != "ok":
        print(f"\n  FALHA  {acesso['status']}: {acesso.get('motivo','')}")
        if acesso.get("dica"):
            print(f"  Dica   {acesso['dica']}")
        print()
        return

    auth_obj   = acesso.get("auth_obj")
    session_id = acesso.get("session_id")
    ip         = dvr["ip"]
    tipo       = dvr["tipo"]
    porta      = porta_http_de(tipo, porta_http)

    # Uso do HD: sem ele nao se distingue retencao curta de HD ainda enchendo.
    hd = _hd_uso_dados(ip, porta, tipo, auth_obj, session_id)
    uso_pct   = hd.get("uso_pct")
    hd_status = hd.get("status", "")
    if uso_pct is not None:
        print(f"  HD      : {hd['cap_gb']:.0f} GB, {uso_pct:.1f}% em uso  [{hd_status or '?'}]")
    else:
        print(f"  HD      : nao medido ({hd.get('erro') or 'sem dados'}) "
              f"— classificacao sem correcao de enchimento")

    print()
    dados = _retencao_dados(ip, porta, tipo, dvr["canais"], auth_obj, session_id,
                            hd_uso_pct=uso_pct, hd_status=hd_status,
                            sem_armazenamento=bool(dvr.get("sem_armazenamento")))

    if dados["canais_ignorados"]:
        print(f"  Canais sem camera (ignorados): "
              f"{', '.join(str(c) for c in dados['canais_ignorados'])}")
    print(f"  {'Canal':<8}{'Dias':<8}{'Gravando desde':<22}{'Janela':<9}Obs")
    print(f"  {'-'*64}")
    for canal in dados["canais_sondados"]:
        d = dados["detalhe"][canal]
        dias = "-" if d.get("dias") is None else str(d["dias"])
        if d.get("truncado"):
            dias += "+"
        print(f"  {canal:<8}{dias:<8}{(d.get('desde') or '-'):<22}"
              f"{str(d.get('janela','') or '-'):<9}{d.get('erro','')}")

    print()
    print(f"  Dias medidos  : {dados['dias'] if dados['dias'] is not None else 'n/d'}"
          f"{'  (ou mais — limite da janela)' if dados['aprox'] else ''}")
    if dados["dias_min"] is not None and dados["dias_min"] != dados["dias"]:
        print(f"  Pior canal    : {dados['dias_min']} dias (entre os que gravam)")
    if dados["canais_sem_gravacao"]:
        print(f"  SEM GRAVACAO  : canais "
              f"{', '.join(str(c) for c in dados['canais_sem_gravacao'])} "
              f"— com camera e sem arquivo na janela (verificar configuracao)")
    if dados["desde"]:
        print(f"  Gravando desde: {dados['desde']}")
    if dados.get("projetado"):
        print(f"  Projecao      : {dados['dias_efetivo']} dias com HD cheio")
    print(f"  CLASSE        : {dados['classe']}  ({dados['motivo']})")
    print(f"  Tempo         : {dados['segundos']}s "
          f"(orcamento {RETENCAO_ORCAMENTO_SEG}s)")
    if dados.get("erro"):
        print(f"  Avisos        : {dados['erro']}")
    print()
    return dados
