# -*- coding: utf-8 -*-
"""Monitoramento: monitorar() (a do painel, retorna dict de status) e
monitorar_exibir() (terminal), mais os ramos ONVIF (_monitorar_onvif,
_testar_onvif). Proximo passo: separar coleta (rede) da classificacao (status).
(Fase 3g: recorte mecanico do dvr_tools.)"""
from datetime import datetime

from .sessao import _com_logout
from .config import REQ_TIMEOUT, SERIE_ISAPI, SERIE_ONVIF, porta_http_de, porta_http_dvr
from .config import PORTA_HTTP_PADRAO, PORTA_FABRICA  # noqa: F401
from .http import _http
from .util import _mascara, _ping, _titulo, _xml_val, _xml_iter, _formatar_diff
from .isapi import _autenticar_url
from .rpc2 import _rpc2_login, _rpc2_call, _workdir_getinfo
from .repo import carregar_dvr, _carregar_config
from .datahora import _datetime_hikvision, _datetime_intelbras, _analisar_datetime
from .serial import verificar_serial
from .coleta import _confirmar_dvr_no_ip, _gravacao_3dias_dados
from . import status as _st
try:
    from . import onvif as ONVIF
except Exception:            # pragma: no cover
    ONVIF = None


def _testar_onvif(dvr, codigo, porta_http, senha_ok, senha_forcada):
    """
    Bateria de diagnostico das familias ONVIF (INPEX/Uniview).

    Cobre o que o equipamento realmente expoe: identificacao, data/hora e
    disponibilidade de cada canal via RTSP DESCRIBE. NAO cobre HD nem historico
    de gravacao — esse firmware nao tem endpoint utilizavel para isso
    (ver cabecalho de onvif_tools.py).
    """
    ip         = dvr["ip"]
    usuario    = dvr["usuario"]
    porta_rtsp = dvr["rtsp_port"]

    # ── 1. Identificacao ─────────────────────────────────────────────────────
    verificar_serial(codigo, porta_http, senha_forcada)

    # ── 2. Data/hora ─────────────────────────────────────────────────────────
    _titulo(f"DATA / HORA  |  {dvr['codigo']}  |  {ip}")
    dvr_dt = ONVIF.data_hora(ip, porta_http, usuario, senha_ok)
    if dvr_dt:
        agora  = datetime.now()
        diff_s = abs((agora - dvr_dt).total_seconds())
        print(f"  Hora do gravador : {dvr_dt.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"  Hora local       : {agora.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"  Diferenca        : {_formatar_diff(diff_s)}")
        print(f"  Status           : {'OK' if diff_s <= _st.LIMITE_DT_S else f'ERRO (limite {_st.LIMITE_DT_S // 60}min)'}")
    else:
        print("  FALHA  endpoint de data/hora nao respondeu")

    # ── 3. Canais via RTSP ───────────────────────────────────────────────────
    canais = (ONVIF.contar_canais(ip, porta_http, usuario, senha_ok)
              or int(dvr["canais"] or 0) or 8)
    _titulo(f"CANAIS DE VIDEO  |  {canais} canal(is)  |  RTSP {porta_rtsp}")
    ativos, mudos = [], []
    for canal in range(1, canais + 1):
        ok, motivo = ONVIF.rtsp_describe(ip, porta_rtsp, canal, usuario,
                                         senha_ok, sub=True)
        if ok:
            ativos.append(canal)
            print(f"  c{canal:<3} OK")
        else:
            mudos.append(canal)
            print(f"  c{canal:<3} FALHA  ({motivo})")
    print()
    print(f"  Respondendo : {len(ativos)}/{canais}")
    if mudos:
        print(f"  Sem resposta: {', '.join('c' + str(c) for c in mudos)}")

    # ── 4. HD ────────────────────────────────────────────────────────────────
    _titulo(f"HD / ARMAZENAMENTO  |  {dvr['codigo']}")
    hd = ONVIF.discos(ip, porta_http, usuario, senha_ok)
    if not hd["consultou"]:
        print(f"  FALHA  {hd['detalhe']}")
    else:
        for d in hd["discos"]:
            rot = ONVIF.HDD_STATUS_ROTULOS.get(d["status"], "NAO MAPEADO")
            print(f"  Disco {d['id']}  {d['fabricante']:<12} "
                  f"{d['total_mb'] / 1024.0:8.1f} GB  status={d['status']} ({rot})")
            if d["formatando"]:
                print(f"           formatando: {d['formatando']}%")
        print(f"\n  Resultado : {hd['detalhe']}")
        print(f"  Erro de HD: {'SIM' if hd['erro_hd'] else 'nao'}")
        print("  Nota: 'livre 0' e NORMAL — gravador enche o disco e sobrescreve.")
    cap = ONVIF.capacidades(ip, porta_http, usuario, senha_ok)
    if cap.get("discos_esperados") is not None:
        print(f"  Discos que o modelo preve: {cap['discos_esperados']}  |  "
              f"canais: {cap.get('canais_digitais')}")

    # ── 5. Gravacao por canal ────────────────────────────────────────────────
    _titulo("GRAVACAO POR CANAL (estado atual)")
    gr = ONVIF.gravacao_canais(ip, porta_http, usuario, senha_ok)
    if not gr["consultou"]:
        print(f"  FALHA  {gr['detalhe']}")
    else:
        for c in gr["canais"]:
            print(f"  c{c['id']:<3} {'GRAVANDO' if c['gravando'] else 'PARADO  '}"
                  f"  tipo={c['tipo_gravacao']}  {c['largura']}x{c['altura']}"
                  f"  {c['fps']}fps  {c['bitrate']} kbps")
        print(f"\n  Resultado : {gr['detalhe']}")

    # ── 6. Historico arquivado (ONVIF Profile G) ─────────────────────────────
    _titulo("HISTORICO DE GRAVACAO (ONVIF Profile G)")
    bg = ONVIF.buscar_gravacoes(ip, porta_http, usuario, senha_ok)
    if not bg["ok"]:
        print(f"  FALHA  {bg['erro']}")
    elif not bg["por_canal"]:
        print("  nenhum trecho retornado")
    else:
        for canal in sorted(bg["por_canal"]):
            a = bg["por_canal"][canal]
            print(f"  c{canal:<3} {a['trechos']:>4} trechos  "
                  f"{datetime.fromtimestamp(a['inicio']).strftime('%d/%m %H:%M')} -> "
                  f"{datetime.fromtimestamp(a['fim']).strftime('%d/%m %H:%M')}  "
                  f"({a['segundos'] / 3600.0:.1f} h)")
        c0 = sorted(bg["por_canal"])[0]
        t0 = next(t for t in bg["trechos"] if t["canal"] == c0)
        print(f"\n  Baixar um trecho (RTSP de replay):")
        print(f"    {ONVIF.url_replay(ip, porta_rtsp, c0, t0['inicio'], t0['fim'])}")
        if len(bg["por_canal"]) < canais:
            print(f"\n  ATENCAO: a busca Profile G devolveu so {len(bg['por_canal'])} "
                  f"de {canais} canais.")
            print("  Isso e limitacao do firmware, nao prova de que os demais nao gravam —")
            print("  use o bloco GRAVACAO POR CANAL acima para auditar.")


def _monitorar_onvif(dvr, porta_http, senhas, resultado_base, status_anterior) -> dict:
    """
    Monitoramento das familias ONVIF (INPEX IPX-NVR*, OEM Uniview).

    Chamado por monitorar() depois que a porta HTTP ja respondeu ao TCP.

    Cobertura (escopo acordado: monitoramento + stream):
      * credencial     — GetDeviceInformation valida a senha de verdade
      * data/hora      — GetSystemDateAndTime (bloco LOCAL)
      * canal de video — DESCRIBE no substream do canal 1
      * HD / gravacao  — NAO disponiveis nesse firmware (LAPI responde 599).
                         Ficam "n/d" e nunca produzem ERRO DE HD.

    Status possiveis: ONLINE, ERRO DE DATA/HORA, PING ALTO, OFFLINE
    (e ERRO DE HD+OFFLINE, so para preservar a serie historica de quem ja
    estava com esse status quando saiu do ar).
    """
    ip         = dvr["ip"]
    tipo       = dvr["tipo"]
    usuario    = dvr["usuario"]
    porta_rtsp = dvr["rtsp_port"]

    # ── autentica ────────────────────────────────────────────────────────────
    senha_ok, info = ONVIF.autenticar(ip, porta_http, usuario, senhas)

    if not senha_ok:
        # Porta aberta e credencial recusada: gravador com senha errada (PING ALTO)
        # ou outro equipamento que assumiu o IP (OFFLINE)? (decisao: status.py)
        st, det = _st.status_falha_auth_onvif(porta_http, ONVIF.e_gravador_onvif(ip, porta_http),
                                              info.get("erro", ""), status_anterior)
        return {**resultado_base, "status": st, "detalhe_hd": det}

    resultado_base["senha_ok"] = _mascara(senha_ok)
    resultado_base["modelo"]   = info.get("modelo") or dvr["modelo"]

    # ── HD (LAPI Storage/Containers/DetailInfos) ─────────────────────────────
    erro_hd = False
    if dvr.get("sem_armazenamento"):
        resultado_base["detalhe_hd"] = "n/d (equipamento sem armazenamento local)"
    else:
        try:
            hd = ONVIF.discos(ip, porta_http, usuario, senha_ok)
            resultado_base["detalhe_hd"] = hd["detalhe"]
            erro_hd = hd["erro_hd"]
        except Exception as e:
            resultado_base["detalhe_hd"] = f"erro ao ler HD: {type(e).__name__}"

    # ── data/hora ────────────────────────────────────────────────────────────
    erro_dt     = False
    try:
        dvr_dt = ONVIF.data_hora(ip, porta_http, usuario, senha_ok)
        if dvr_dt:
            diff_s = abs((datetime.now() - dvr_dt).total_seconds())
            erro_dt, detalhe_dt = _st.classificar_datahora(diff_s, _formatar_diff(diff_s))
        else:
            detalhe_dt = "endpoint de data/hora nao respondeu"
    except Exception as e:
        detalhe_dt = f"erro ao ler data/hora: {type(e).__name__}"
    resultado_base["detalhe_datetime"] = detalhe_dt

    # ── gravacao (LAPI Channels/System/RecordStatus) ─────────────────────────
    # Le o estado AGORA ("este canal esta gravando neste instante"), nao
    # historico. Para o monitor — pegar gravador que parou — serve melhor e e
    # muito mais barato que varrer arquivo. O historico fica no Profile G
    # (ONVIF.buscar_gravacoes), que aqui so enxerga o canal 1.
    erro_grav = False
    if dvr.get("sem_armazenamento"):
        detalhe_grav = "n/d (equipamento sem gravacao local)"
    else:
        try:
            gr = ONVIF.gravacao_canais(ip, porta_http, usuario, senha_ok)
            detalhe_grav = gr["detalhe"]
            erro_grav = _st.gravacao_onvif_parada(gr["consultou"], gr["total"], gr["gravando"])
        except Exception as e:
            detalhe_grav = f"erro ao checar gravacao: {type(e).__name__}"

    # Se nem HD nem gravacao responderam, confirma que o video ao menos sai.
    if not erro_hd and not erro_grav and "erro" in detalhe_grav:
        try:
            ok_rtsp, motivo_rtsp = ONVIF.rtsp_describe(ip, porta_rtsp, 1,
                                                       usuario, senha_ok, sub=True)
            detalhe_grav += " | stream c1 %s" % ("ok" if ok_rtsp else motivo_rtsp)
        except Exception:
            pass
    resultado_base["detalhe_gravacao"] = detalhe_grav

    # ── status final ─────────────────────────────────────────────────────────
    # Mesma precedencia das outras familias: HD, data/hora, gravacao.
    return {**resultado_base, "status": _st.status_final(erro_hd, erro_dt, erro_grav)}


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def monitorar(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None, retry_on_fail=False,
              status_anterior=None, dados_gravacao=None) -> dict:
    """
    Executa checagem rápida do DVR e retorna um dict com status de monitoramento.

    Status possíveis (campo 'status'):
      ONLINE                  — autenticado, HD ok, data/hora ok
      PING ALTO               — porta HTTP acessível, DVR identificado, mas senha inválida
      OFFLINE                 — IP sem resposta ou outro equipamento no IP
      DESCONFIGURADO          — porta ok mas canal(is) sem gravacao nos ultimos 3 dias
                                OU porta configurada sem resposta, DVR responde na porta 80
      ERRO DE HD              — autenticado mas HD com problema
      ERRO DE DATA/HORA       — autenticado mas relógio desajustado > 3min
      ERRO DE HD+OFFLINE      — tinha ERRO DE HD e agora está offline
      ERRO DE HD+DESCONFIGURADO — tinha ERRO DE HD e agora está desconfigurado
      ERRO DE HD+DATA/HORA    — HD com problema E relógio desajustado

    Lógica de porta:
      Testa apenas a porta configurada (dvr.porta_http_padrao) para operação.
      Se não responder, testa porta 80 exclusivamente para distinguir
      DESCONFIGURADO (DVR na porta 80) de OFFLINE (sem resposta nenhuma).
      Evita falso OFFLINE quando o DVR perdeu as configurações de porta.

    Detecção de equipamento intruso:
      Se a porta responde mas a autenticação falha, verifica a assinatura
      da resposta. Outro equipamento no IP → OFFLINE em vez de PING ALTO.

    status_anterior: status da rodada anterior, usado para os combinados
      (ERRO DE HD+OFFLINE / +DESCONFIGURADO). O monitor do painel passa o valor
      de dvr_monitor.status (fonte de verdade). Se None (uso no terminal), cai
      no campo 'status_monitoramento' do saida_bot.json — que so e regravado em
      exportacoes e por isso pode estar defasado.

    Retorna dict com:
      codigo, ip, tipo, modelo, status, status_anterior,
      detalhe_hd, detalhe_datetime, senha_ok, verificado_em

    Exemplos:
      monitorar("482")
      monitorar("546")
      monitorar("4040")
      resultado = monitorar("482")
      print(resultado['status'])
    """
    dvr = carregar_dvr(codigo)
    if not dvr:
        return {"codigo": str(codigo), "status": "ERRO_JSON",
                "detalhe": "codigo nao encontrado no JSON"}
    porta_http = porta_http_dvr(dvr, porta_http)

    ip         = dvr["ip"]
    tipo       = dvr["tipo"]
    porta_rtsp = dvr["rtsp_port"]
    senhas     = [senha_forcada] if senha_forcada else dvr["fila_senhas"]

    # Familias ONVIF ignoram a porta recebida: o INPEX/Uniview so atende na 80.
    if tipo in SERIE_ONVIF:
        porta_http = porta_http_de(tipo, porta_http)

    # Status anterior (para detectar ERRO DE HD+OFFLINE): do chamador (banco)
    # quando informado; senao do JSON (fallback para uso no terminal).
    if status_anterior is not None:
        status_anterior = str(status_anterior).strip()
    else:
        config = _carregar_config()
        status_anterior = ""
        if config:
            raw = config.get("dvrs", {}).get(
                  next((k for k, d in config.get("dvrs",{}).items()
                        if (d.get("codigo_original") or k).upper() == dvr["codigo"].upper()), ""),
                  {})
            status_anterior = str(raw.get("status_monitoramento", "")).strip()

    # Speed dome / camera IP: nunca herda ERRO DE HD do historico — nao tem HD
    # para consertar, logo o status ficaria preso em ERRO DE HD+OFFLINE.
    sem_arm = bool(dvr.get("sem_armazenamento"))
    if sem_arm and "ERRO DE HD" in status_anterior:
        status_anterior = ""

    resultado_base = {
        "codigo":          dvr["codigo"],
        "ip":              ip,
        "tipo":            tipo,
        "modelo":          dvr["modelo"],
        "status_anterior": status_anterior,
        "senha_ok":        None,
        "detalhe_hd":      None,
        "detalhe_datetime": None,
        "verificado_em":   datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    # ── 1. Testa conectividade HTTP ──────────────────────────────────────────
    # Testa a porta configurada (padrão 8080).
    # Se não responder, retenta UMA vez com 15 s para absorver instabilidade
    # de rede antes de concluir OFFLINE. Antes: 30 → 60 → 120 s, ate ~4 min
    # de worker preso por DVR que caia. Só depois testa porta 80.

    _RETRY_TIMEOUTS = (15,)

    ok_http, motivo_http = _ping(ip, porta_http)

    if not ok_http and retry_on_fail:
        import time as _time_retry
        for _t in _RETRY_TIMEOUTS:
            _time_retry.sleep(2)
            ok_http, motivo_http = _ping(ip, porta_http, timeout=_t)
            if ok_http:
                break

    if not ok_http:
        # Todas as tentativas falharam — testa porta 80 (fábrica).
        # Se a porta operacional JA e a 80 (familias ONVIF), esse teste nao
        # distingue nada: pula direto para RTSP/OFFLINE.
        ok_p80 = False if porta_http == PORTA_FABRICA else _ping(ip, PORTA_FABRICA)[0]
        # Porta 80 responde E e o DVR -> perdeu configuracao de porta (DESCONFIGURADO).
        # Senao, RTSP vivo -> PING ALTO; nada -> OFFLINE. (decisao: status.py)
        dvr_na_80 = bool(ok_p80 and _confirmar_dvr_no_ip(ip, PORTA_FABRICA, tipo))
        ok_rtsp   = False if dvr_na_80 else _ping(ip, porta_rtsp, timeout=2)[0]
        st, det = _st.status_sem_conexao(porta_http, porta_rtsp, dvr_na_80, ok_rtsp,
                                         status_anterior)
        return {**resultado_base, "status": st, "detalhe_hd": det}

    # ── 2. Autentica ──────────────────────────────────────────────────────────
    auth_obj   = None
    session_id = None
    senha_ok   = None

    # ── 2b. Familia ONVIF (INPEX/Uniview) — caminho proprio e curto ───────────
    # Estes gravadores nao expoem API de HD nem de gravacao utilizavel (LAPI
    # responde 599 nesses endpoints). O monitoramento cobre: vida, credencial,
    # data/hora e canal de video. HD e gravacao ficam como "n/d" — nunca
    # geram ERRO DE HD, para nao poluir os KPIs com falso positivo.
    if tipo in SERIE_ONVIF:
        if ONVIF is None:
            return {**resultado_base, "status": "PING ALTO",
                    "detalhe_hd": "onvif_tools indisponivel no servidor"}
        return _monitorar_onvif(dvr, porta_http, senhas, resultado_base,
                                status_anterior)

    if tipo in SERIE_ISAPI:
        url_test = f"http://{ip}:{porta_http}/ISAPI/System/deviceInfo"
        auth_obj, senha_ok = _autenticar_url(ip, porta_http, url_test,
                                              dvr["usuario"], senhas, verbose=False)
        if not auth_obj:
            # Porta aberta mas autenticacao falhou: o DVR (senha errada -> PING ALTO)
            # ou outro equipamento que assumiu o IP (-> OFFLINE)?
            st, det = _st.status_falha_auth(porta_http, _confirmar_dvr_no_ip(ip, porta_http, tipo),
                                            status_anterior)
            return {**resultado_base, "status": st, "detalhe_hd": det}
    else:
        for senha in senhas:
            sid, _ = _rpc2_login(ip, porta_http, dvr["usuario"], senha)
            if sid:
                session_id = sid
                senha_ok   = senha
                break
        if not session_id:
            st, det = _st.status_falha_auth(porta_http, _confirmar_dvr_no_ip(ip, porta_http, tipo),
                                            status_anterior)
            return {**resultado_base, "status": st, "detalhe_hd": det}

    resultado_base["senha_ok"] = _mascara(senha_ok) if senha_ok else None

    # ── 3. Verifica HD ────────────────────────────────────────────────────────
    erro_hd     = False
    detalhe_hd  = "ok"

    if sem_arm:
        # Camera IP sem HD/cartao — o hddList vem vazio de fabrica.
        detalhe_hd = "n/d (camera IP sem armazenamento)"
    elif tipo in SERIE_ISAPI:
        url_storage = f"http://{ip}:{porta_http}/ISAPI/ContentMgmt/Storage"
        try:
            resp = _http.get(url_storage, auth=auth_obj, timeout=REQ_TIMEOUT)
            if resp.status_code == 200:
                import xml.etree.ElementTree as _ET
                root = _ET.fromstring(resp.text)
                hdds = []
                for hd in _xml_iter(root, "hdd"):
                    id_val = _xml_val(hd, "id") or ""
                    hdds.append({"nome":   _xml_val(hd, "hddName") or (f"hdd{id_val}" if id_val else "hdd1"),
                                 "status": (_xml_val(hd, "status") or "").lower(),
                                 "cap_mb": int(_xml_val(hd, "capacity") or 0)})
                erro_hd, detalhe_hd = _st.classificar_hd_isapi(hdds)
        except Exception as e:
            detalhe_hd = f"erro ao ler HD: {type(e).__name__}"

    else:  # Intelbras
        resp_hd = _rpc2_call(ip, porta_http, session_id,
                              "StorageDeviceManager.getDeviceInfos",
                              {"volume": "InvidualPhysicalVolume"})
        if resp_hd.get("result") is True:
            # HAR confirma: dados em params.device, NÃO params.infos
            devices = (resp_hd.get("params", {}).get("device") or
                       resp_hd.get("params", {}).get("infos") or [])

            # Verifica espaço livre real via workDirectory.getInfo
            # Partitions[].Remain vem sempre 0 neste firmware — não usar
            is_error    = False
            total_bytes = 0
            r_wd = _rpc2_call(ip, porta_http, session_id,
                              "workDirectory.factory.instance")
            obj_id = r_wd.get("result") if isinstance(r_wd.get("result"), int) else None
            if obj_id is not None:
                r_info = _workdir_getinfo(ip, porta_http, session_id, obj_id)
                if r_info.get("result") is True:
                    info        = r_info.get("params", {}).get("info", {})
                    total_bytes = int(info.get("TotalSpace", 0) or 0)
                    is_error    = bool(info.get("IsError", False))

            erro_hd, detalhe_hd = _st.classificar_hd_rpc2(devices, is_error, total_bytes)
        else:
            detalhe_hd = "nao foi possivel ler HD"

    resultado_base["detalhe_hd"] = detalhe_hd

    # ── 4. Verifica Data/Hora — tolerância 3 minutos (status.LIMITE_DT_S) ─────────────────────────
    erro_dt      = False
    detalhe_dt   = "ok"

    try:
        dvr_dt = None
        if tipo in SERIE_ISAPI:
            dvr_dt, _ = _datetime_hikvision(ip, porta_http, auth_obj)
        else:
            dvr_dt, _ = _datetime_intelbras(ip, porta_http, session_id)

        if dvr_dt:
            analise = _analisar_datetime(dvr_dt)
            erro_dt, detalhe_dt = _st.classificar_datahora(analise.get("diff_segundos", 0),
                                                           analise.get("diff_formatado", "?"))
        else:
            detalhe_dt = "endpoint de data/hora nao respondeu"
    except Exception as e:
        detalhe_dt = f"erro ao ler data/hora: {type(e).__name__}"

    resultado_base["detalhe_datetime"] = detalhe_dt

    # ── 5. Verifica gravações dos últimos 3 dias (pula se ERRO DE HD) ─────────
    erro_grav       = False
    consulta_falhou = False   # True = não foi possível verificar gravações
    detalhe_grav    = ""

    # dados_gravacao: o monitor do painel passa o resultado de 3 dias ja medido
    # pela thread de diagnostico (a busca e a parte mais cara do monitorar e
    # rodava nas duas threads). None = busca ao vivo (terminal, "Checar" manual).
    if sem_arm:
        resultado_base["detalhe_gravacao"] = "n/d (sem gravacao local)"
    elif not erro_hd and dados_gravacao is not None and dados_gravacao.get("sem_dado"):
        # sem medicao recente do diagnostico: sem evidencia, status nao muda
        resultado_base["detalhe_gravacao"] = "ok (aguardando diagnostico)"
    elif not erro_hd:
        try:
            if dados_gravacao is not None:
                dados_3d = dados_gravacao
            else:
                dados_3d = _gravacao_3dias_dados(
                    ip, porta_http, tipo, dvr["canais"],
                    auth_obj, session_id
                )
            erro_grav, consulta_falhou, detalhe_grav = _st.classificar_gravacao(dados_3d)
            resultado_base["detalhe_gravacao"] = detalhe_grav or "ok"
        except Exception as e:
            resultado_base["detalhe_gravacao"] = f"erro: {type(e).__name__}"
    else:
        resultado_base["detalhe_gravacao"] = "pulado (ERRO DE HD)"

    # ── 6. Define status final ─────────────────────────────────────────────────
    # consulta de gravacao que falhou nao rebaixa o status (ver status_final)
    return {**resultado_base, "status": _st.status_final(erro_hd, erro_dt, erro_grav)}


@_com_logout          # global.logout das sessoes RPC2 ao fim (so na chamada mais externa)
def monitorar_exibir(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Versão com output formatado no terminal.
    Ideal para uso interativo no Shell/IDLE.

    Exemplos:
      monitorar_exibir("482")
      monitorar_exibir("546")
    """
    r = monitorar(codigo, porta_http, senha_forcada)

    # Ícone por status
    icones = {
        "ONLINE":                   "✓",
        "OFFLINE":                  "✗",
        "PING ALTO":                "⚠",
        "DESCONFIGURADO":           "⚠",
        "ERRO DE HD":               "✗",
        "ERRO DE DATA/HORA":        "⚠",
        "ERRO DE HD+OFFLINE":       "✗",
        "ERRO DE HD+DESCONFIGURADO":"✗",
        "ERRO DE HD+DATA/HORA":     "✗",
    }
    icone = icones.get(r.get("status",""), "?")

    _titulo(f"MONITORAMENTO  |  {r['codigo']}  |  {r['ip']}")
    print(f"  Modelo   : {r.get('modelo','')}")
    print(f"  Tipo     : {r.get('tipo','')}")
    print()
    print(f"  Status   : [{icone}] {r.get('status','')}")

    if r.get("status_anterior") and r["status_anterior"] != r.get("status",""):
        print(f"  Anterior : {r['status_anterior']}")

    if r.get("senha_ok"):
        print(f"  Auth     : {r['senha_ok']}")

    if r.get("detalhe_hd"):
        print(f"  HD       : {r['detalhe_hd']}")

    if r.get("detalhe_gravacao"):
        print(f"  Gravacao : {r['detalhe_gravacao']}")

    if r.get("detalhe_datetime"):
        print(f"  Data/Hora: {r['detalhe_datetime']}")

    print(f"  Checado  : {r.get('verificado_em','')}")
    print()
    return r
