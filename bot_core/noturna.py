# -*- coding: utf-8 -*-
"""bot_core/noturna.py -- PROCESSAR DVR -- VERIFICAR IMAGEM NOTURNA (so consulta, nao grava)
(dividido do antigo bot.py em 27/11/2026)"""
import re

from .base import (BytesIO, ContextTypes, ET, FFMPEG_BIN, FFMPEG_TO_NOTURNA, HTTPBasicAuth, 
    HTTPDigestAuth, Image, ImageDraw,
    MOSAICO_JPEG_Q, MOSAICO_SUBSAMPLING, THUMB_H, THUMB_W, _SEM_FFMPEG, 
    _uuid, asyncio, combinar_mosaico, datetime, hashlib, logging, os, requests, subprocess, 
    threading)  # noqa: F401
from .imagem import (animacao_processando, dvr_online, enviar_foto_com_retry, escapar_rtsp, 
    montar_fila_senhas, montar_texto_offline)  # noqa: F401
from .menus import (obter_message_obj)  # noqa: F401
from dvr_core import marcas as _marcas

# =============================================================================
# PROCESSAR DVR — VERIFICAR IMAGEM NOTURNA
# =============================================================================
#
# FLUXO CORRETO (3 etapas — replica noturna_standalone.py):
#
#   Etapa 1 — Metadados HTTP:
#     Hikvision/JFL : ISAPI CMSearch → canais com gravação + playbackURI
#     Intelbras     : RPC2 mediaFileFind → canais com gravação + FilePath
#
#   Etapa 2 — Captura RTSP por canal:
#     Hikvision/JFL : playbackURI do DVR → fallback URL por período
#                     rtsp://.../Streaming/tracks/N01?starttime=...&endtime=...
#     Intelbras     : rtsp://.../cam/playback?channel=N&subtype=0&starttime=AAAA_MM_DD_HH_MM_SS&endtime=...
#                     a partir do 1o arquivo da noite (so o stream principal; subtype=1 da 404).
#                     Se o DVR recusar o playback: quadro ao vivo, marcado LIVE.
#
#   Etapa 3 — Mosaico com rodapé (só mostra; o banco de imagens noturnas saiu em 23/12/2026)
#
# Canais IGNORADOS (sem câmera pelo nome OSD) são excluídos do mosaico.
# Canais sem gravação no período → placeholder "SEM GRAV" (sem tentar RTSP).

async def processar_verificar_noturna(update_or_query, context: ContextTypes.DEFAULT_TYPE, chave_json: str, dvr: dict) -> None:
    """Mostra um quadro por canal da ultima madrugada (23h-5h). Nao grava nada."""
    from datetime import timedelta as _td

    msg = obter_message_obj(update_or_query)
    if not msg:
        return

    codigo    = dvr.get("codigo_original") or chave_json
    ip        = dvr.get("ip", "")
    rtsp_port = int(dvr.get("rtsp_port") or 554)
    from dvr_core.config import porta_http_dvr
    http_port = porta_http_dvr(dvr)
    usuario   = dvr.get("usuario_login") or context.bot_data.get("global_user", "admin")
    senhas    = montar_fila_senhas(dvr, context.bot_data.get("global_passwords", []))
    tipo_eff  = (dvr.get("tipo_stream_detectado") or dvr.get("tipo_stream") or _marcas.PADRAO).lower()
    canais    = max(1, int(dvr.get("canais_detectados") or dvr.get("canais") or 1))
    HTTP_TO   = 10
    ISAPI     = _marcas.de_familia("isapi")
    RPC2      = _marcas.de_familia("rpc2")

    if not dvr_online(ip, rtsp_port):
        await msg.reply_text(montar_texto_offline(codigo, dvr))
        return

    status_msg = await msg.reply_text("🌙 Buscando gravação noturna...")
    anim_task  = asyncio.create_task(animacao_processando(status_msg))

    # ── helpers XML ──────────────────────────────────────────────────────────

    def _xval(elem, tag):
        for c in elem:
            local = c.tag.split("}")[-1] if "}" in c.tag else c.tag
            if local.lower() == tag.lower():
                return (c.text or "").strip()
        return ""

    def _xiter(root, tag):
        for e in root.iter():
            local = e.tag.split("}")[-1] if "}" in e.tag else e.tag
            if local.lower() == tag.lower():
                yield e

    def _ignorado(nome):
        if not nome:
            return False
        n = nome.upper().strip()
        return any(p in n for p in [
            "SEM CAMERA", "SEM CAM", "NO CAMERA", "NO CAM",
            "VAZIO", "EMPTY", "N/A", "NA", "NONE", "S/CAM",
            "SEM CAMARA", "SEM CÂMERA", "SEM CÂMARA",
        ])

    # ── autenticação ISAPI ────────────────────────────────────────────────────

    def _auth_isapi(ip, porta, senhas, usuario):
        url = f"http://{ip}:{porta}/ISAPI/System/deviceInfo"
        # Esquema anunciado pelo DVR (1 GET sem senha). Antes: Basic e Digest para
        # cada senha — Basic falha sempre em firmware so-Digest e conta para o
        # bloqueio por tentativas.
        try:
            www = requests.get(url, timeout=HTTP_TO).headers.get("WWW-Authenticate", "").lower()
        except Exception:
            www = ""
        for senha in senhas:
            if "digest" in www:
                objs = [HTTPDigestAuth(usuario, senha)]
            elif "basic" in www:
                objs = [HTTPBasicAuth(usuario, senha)]
            else:
                objs = [HTTPDigestAuth(usuario, senha), HTTPBasicAuth(usuario, senha)]
            for auth_obj in objs:
                try:
                    r = requests.get(url, auth=auth_obj, timeout=HTTP_TO)
                    if r.status_code in (200, 403):
                        return auth_obj, senha
                except Exception:
                    pass
        return None, None

    # ── autenticação RPC2 ─────────────────────────────────────────────────────

    def _rpc2_login(ip, porta, usuario, senha):
        url  = f"http://{ip}:{porta}/RPC2_Login"
        hdrs = {"Content-Type": "application/json"}
        try:
            r1 = requests.post(url, json={"method": "global.login",
                                "params": {"userName": usuario, "password": "",
                                           "clientType": "Web3.0"}, "id": 1},
                                headers=hdrs, timeout=HTTP_TO)
            if r1.status_code != 200:
                return None
            d1 = r1.json()
            p1 = d1.get("params", {})
            rv = p1.get("random", ""); realm = p1.get("realm", ""); sid = d1.get("session", "")
            if not rv or not realm:
                return None
            def md5u(s): return hashlib.md5(s.encode()).hexdigest().upper()
            pwd_hash = md5u(f"{usuario}:{rv}:{md5u(f'{usuario}:{realm}:{senha}')}")
            r2 = requests.post(url,
                                json={"method": "global.login",
                                      "params": {"userName": usuario, "password": pwd_hash,
                                                 "clientType": "Web3.0",
                                                 "authorityType": "Default",
                                                 "passwordType": "Default"},
                                      "id": 2, "session": sid},
                                headers=hdrs, timeout=HTTP_TO)
            return sid if r2.json().get("result") is True else None
        except Exception:
            return None

    def _rpc(ip, porta, session_id, method, params=None, req_id=10, obj=None):
        corpo = {"method": method, "params": params, "id": req_id, "session": session_id}
        if obj is not None:          # metodo de instancia (mediaFileFind.*): sem ele o DVR nao acha nada
            corpo["object"] = obj
        try:
            r = requests.post(f"http://{ip}:{porta}/RPC2",
                               json=corpo,
                               headers={"Content-Type": "application/json"},
                               timeout=HTTP_TO)
            return r.json() if r.status_code == 200 else {"result": False}
        except Exception:
            return {"result": False}

    # ── metadados Hikvision/JFL ───────────────────────────────────────────────

    def _meta_hik(ip, porta, auth_obj, n_canais, inicio_noc, fim_noc):
        def fmt_iso(dt): return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        url   = f"http://{ip}:{porta}/ISAPI/ContentMgmt/search"
        nomes = {}
        try:
            r = requests.get(f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels",
                              auth=auth_obj, timeout=HTTP_TO)
            if r.status_code == 200:
                root = ET.fromstring(r.text)
                for ch in _xiter(root, "VideoInputChannel"):
                    cid = _xval(ch, "id")
                    if cid:
                        nomes[int(cid)] = _xval(ch, "name").strip()
        except Exception:
            pass
        resultados = []
        for canal in range(1, n_canais + 1):
            nome_osd = nomes.get(canal, f"Cam {canal:02d}")
            if _ignorado(nome_osd):
                resultados.append({"canal": canal, "gravou_recente": None,
                                   "ultimo_registro": f"IGNORADO ({nome_osd})",
                                   "playback_uri": None})
                continue
            track   = canal * 100 + 1
            sid_xml = str(_uuid.uuid4()).upper()
            xml_body = (
                f'<?xml version="1.0" encoding="utf-8"?>'
                f'<CMSearchDescription>'
                f'<searchID>{sid_xml}</searchID>'
                f'<trackList><trackID>{track}</trackID></trackList>'
                f'<timeSpanList><timeSpan>'
                f'<startTime>{fmt_iso(inicio_noc)}</startTime>'
                f'<endTime>{fmt_iso(fim_noc)}</endTime>'
                f'</timeSpan></timeSpanList>'
                f'<maxResults>10</maxResults>'
                f'<searchResultPostion>0</searchResultPostion>'
                f'<metadataList><metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor></metadataList>'
                f'</CMSearchDescription>'
            )
            try:
                resp = requests.post(url, data=xml_body.encode(), auth=auth_obj,
                                      headers={"Content-Type": "application/xml"},
                                      timeout=HTTP_TO)
                if resp.status_code == 200:
                    root   = ET.fromstring(resp.text)
                    num    = _xval(root, "numOfMatches") or "0"
                    gravou = int(num) > 0
                    items  = list(_xiter(root, "searchMatchItem"))
                    ultimo = ""
                    if items:
                        span = list(_xiter(items[-1], "timeSpan"))
                        if span:
                            ultimo = (_xval(span[0], "startTime") or
                                      _xval(span[0], "endTime")).replace("T", " ").replace("Z", "")[:19]
                    playback_uri = None
                    if items:
                        for tag in ["playbackURI", "playbackUri"]:
                            el = next(_xiter(items[0], tag), None)
                            if el is not None and el.text:
                                playback_uri = el.text.strip().replace("&amp;", "&")
                                break
                    resultados.append({"canal": canal, "gravou_recente": gravou,
                                       "ultimo_registro": ultimo or ("encontrado" if gravou else "sem registros"),
                                       "playback_uri": playback_uri})
                else:
                    resultados.append({"canal": canal, "gravou_recente": None,
                                       "ultimo_registro": f"HTTP {resp.status_code}",
                                       "playback_uri": None})
            except Exception as e:
                resultados.append({"canal": canal, "gravou_recente": None,
                                   "ultimo_registro": f"Erro:{type(e).__name__}",
                                   "playback_uri": None})
        return resultados

    # ── metadados Intelbras ───────────────────────────────────────────────────

    def _meta_intelbras(ip, porta, session_id, n_canais, inicio_noc, fim_noc):
        def _fmt_d(dt):
            return f"{dt.year}-{dt.month}-{dt.day} {dt.strftime('%H:%M:%S')}"
        rid = [50]
        def nid(): rid[0] += 1; return rid[0]
        nomes_resp  = _rpc(ip, porta, session_id, "configManager.getConfig", {"name": "ChannelTitle"})
        nomes_table = nomes_resp.get("params", {}).get("table", []) if nomes_resp.get("result") else []
        def _nome(idx):
            if idx < len(nomes_table):
                item = nomes_table[idx]
                return (item.get("Name", "") if isinstance(item, dict) else str(item)).strip()
            return f"Cam {idx+1:02d}"
        resultados = []
        for canal in range(0, n_canais):
            nome_osd = _nome(canal)
            if _ignorado(nome_osd):
                resultados.append({"canal": canal+1, "gravou_recente": None,
                                   "ultimo_registro": f"IGNORADO ({nome_osd})", "file_path": ""})
                continue
            r_c = _rpc(ip, porta, session_id, "mediaFileFind.factory.create", req_id=nid())
            obj_id = r_c.get("result")
            if not isinstance(obj_id, int):
                resultados.append({"canal": canal+1, "gravou_recente": None,
                                   "ultimo_registro": "create falhou", "file_path": ""})
                continue
            r_f = _rpc(ip, porta, session_id, "mediaFileFind.findFile",
                       {"condition": {"StartTime": _fmt_d(inicio_noc), "EndTime": _fmt_d(fim_noc),
                                      "Types": ["dav"], "Flags": None, "Events": ["*"],
                                      "Channel": canal, "VideoStream": "Main"}},
                       req_id=nid(), obj=obj_id)
            found = 0; ultimo = ""; file_path = ""; inicio_arquivo = ""
            if r_f.get("result") is True:
                r_n = _rpc(ip, porta, session_id, "mediaFileFind.findNextFile",
                           {"count": 32}, req_id=nid(), obj=obj_id)
                p   = r_n.get("params", {})
                found = p.get("found", 0)
                infos = p.get("infos", [])
                if infos:
                    ultimo    = infos[-1].get("StartTime", "") or infos[-1].get("EndTime", "")
                    file_path = infos[0].get("FilePath", "")
                    inicio_arquivo = infos[0].get("StartTime", "")
            _rpc(ip, porta, session_id, "mediaFileFind.close", req_id=nid(), obj=obj_id)
            _rpc(ip, porta, session_id, "mediaFileFind.destroy", req_id=nid(), obj=obj_id)
            resultados.append({"canal": canal+1, "gravou_recente": found > 0, "file_path": file_path,
                               "inicio_arquivo": inicio_arquivo,
                               "ultimo_registro": ultimo or ("sem gravacao" if found == 0 else "")})
        return resultados

    # ── captura frame via ffmpeg ──────────────────────────────────────────────

    def _capturar_frame_noturno(url, arquivo):
        cmd = [FFMPEG_BIN, "-hide_banner", "-loglevel", "warning",
               "-rtsp_transport", "tcp", "-i", url,
               "-frames:v", "1", "-vf", f"scale={THUMB_W}:{THUMB_H}", "-y", arquivo]
        try:
            with _SEM_FFMPEG:
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, timeout=FFMPEG_TO_NOTURNA)
        except subprocess.TimeoutExpired:
            return "timeout"
        except Exception:
            return "fail"
        err = (res.stderr or "").lower()
        if res.returncode == 0 and os.path.exists(arquivo) and os.path.getsize(arquivo) > 0:
            return "ok"
        if "401" in err or "unauthorized" in err or "forbidden" in err:
            return "auth_fail"
        if any(k in err for k in ("connection refused", "no route", "timed out", "connection reset")):
            return "offline"
        return f"fail:{err[:80]}"

    def _capturar_canal(canal_num, tipo, playback_uri, file_path, inicio_str, fim_str):
        u   = escapar_rtsp(usuario)
        cod = codigo.replace(" ", "_")
        arq = f"_noc_{cod}_{canal_num}_{_uuid.uuid4().hex[:8]}.jpg"

        if tipo in RPC2:
            # Gravação da noite; ao vivo só se o DVR recusar o playback
            caminhos = [(f"cam/realmonitor?channel={canal_num}&subtype=0", "live")]
            if inicio_str:
                caminhos.insert(0, (f"cam/playback?channel={canal_num}&subtype=0"
                                    f"&starttime={inicio_str}&endtime={fim_str}", "ok"))
            auth_err = False
            for senha in senhas_rtsp:
                if _cancelado.is_set():
                    return None, "timeout"
                p   = escapar_rtsp(senha)
                for caminho, origem in caminhos:
                    if _cancelado.is_set():
                        return None, "timeout"
                    try:
                        st = _capturar_frame_noturno(f"rtsp://{u}:{p}@{ip}:{rtsp_port}/{caminho}", arq)
                        if st == "ok":
                            with Image.open(arq) as im:
                                return im.convert("RGB"), origem
                    finally:
                        if os.path.exists(arq):
                            try: os.remove(arq)
                            except OSError: pass
                    if st == "auth_fail":
                        auth_err = True          # senha recusada: tenta a proxima
                        break
                    if st in ("offline", "timeout"):
                        return None, st          # nao e senha: outras so gerariam login recusado
            return None, ("auth_fail" if auth_err else "no_rtsp")

        # Hikvision / JFL — RTSP playback por período
        track = canal_num * 100 + 1
        auth_err = timeout_err = offline_err = False
        for senha in senhas_rtsp:
            recusada = False
            p    = escapar_rtsp(senha)
            urls = []
            if playback_uri:
                # playbackURI retornada pelo DVR — mais confiável (tem name= e size=)
                urls.append(playback_uri.replace("rtsp://", f"rtsp://{u}:{p}@", 1))
            # Fallback: URL por período construída localmente
            urls.append(
                f"rtsp://{u}:{p}@{ip}:{rtsp_port}/Streaming/tracks/{track}"
                f"?starttime={inicio_str}&endtime={fim_str}"
            )
            for url in urls:
                if _cancelado.is_set():
                    return None, "timeout"
                try:
                    st = _capturar_frame_noturno(url, arq)
                    if st == "ok":
                        with Image.open(arq) as im:
                            return im.convert("RGB"), "ok"
                    if st == "auth_fail":
                        auth_err = recusada = True
                        break                    # outras URLs com a mesma senha: mesmo 401
                    elif st == "offline":   offline_err = True
                    elif st == "timeout":   timeout_err = True
                finally:
                    if os.path.exists(arq):
                        try: os.remove(arq)
                        except OSError: pass
            if not recusada:
                break                            # senha nao foi recusada: nao escala
        # timeout/offline antes: um 401 de outra senha nao pode mascarar o motivo real
        if timeout_err: return None, "timeout"
        if offline_err: return None, "offline"
        if auth_err:    return None, "auth_fail"
        return None, "sem_gravacao"

    # ── fluxo principal ───────────────────────────────────────────────────────

    _n_canais_est   = canais
    _timeout_noturna = max(90, min(180, _n_canais_est * 20))
    # Senha provada na autenticacao HTTP vai primeiro no RTSP (preenchida abaixo)
    senhas_rtsp = list(senhas)
    # Timeout: o asyncio cancela o await, mas a thread da captura seguia tentando
    # URLs/senhas. Com o evento ela para na proxima tentativa.
    _cancelado = threading.Event()

    try:
        async with asyncio.timeout(_timeout_noturna):
            agora      = datetime.now()
            ontem      = agora.date() - _td(days=1)
            inicio_noc = datetime(ontem.year, ontem.month, ontem.day, 23, 0, 0)
            fim_noc    = datetime(agora.date().year, agora.date().month, agora.date().day, 5, 0, 0)
            if agora < fim_noc:
                fim_noc = agora

            # Formato de timestamp para URLs RTSP (z minúsculo — confirmado no HAR)
            fmt_rtsp   = "%Y%m%dT%H%M%Sz"
            inicio_str = inicio_noc.strftime(fmt_rtsp)
            fim_str    = fim_noc.strftime(fmt_rtsp)

            # Etapa 1 — metadados HTTP (saber quais canais têm gravação no período)
            canais_meta = []
            if tipo_eff in ISAPI:
                auth_obj, senha_http = await asyncio.to_thread(_auth_isapi, ip, http_port, senhas, usuario)
                if senha_http:
                    senhas_rtsp[:] = [senha_http] + [s for s in senhas if s != senha_http]
                if not auth_obj:
                    await msg.reply_text(f"❌ {codigo} — Autenticação HTTP falhou (ISAPI).")
                    return
                canais_meta = await asyncio.to_thread(
                    _meta_hik, ip, http_port, auth_obj, canais, inicio_noc, fim_noc
                )
            else:
                session_id = None
                for senha in senhas:
                    sid = await asyncio.to_thread(_rpc2_login, ip, http_port, usuario, senha)
                    if sid:
                        session_id = sid
                        senhas_rtsp[:] = [senha] + [s for s in senhas if s != senha]
                        break
                if not session_id:
                    await msg.reply_text(f"❌ {codigo} — Autenticação RPC2 falhou (Intelbras).")
                    return
                canais_meta = await asyncio.to_thread(
                    _meta_intelbras, ip, http_port, session_id, canais, inicio_noc, fim_noc
                )
                # encerra a sessao RPC2 (antes so expirava por tempo no DVR)
                try:
                    await asyncio.to_thread(
                        requests.post, f"http://{ip}:{http_port}/RPC2",
                        json={"method": "global.logout", "params": None, "id": 9999,
                              "session": session_id},
                        headers={"Content-Type": "application/json"}, timeout=3)
                except Exception:
                    pass

            if not canais_meta:
                await msg.reply_text(f"❌ {codigo} — Não foi possível obter metadados de gravação.")
                return

            # Etapa 2 — captura canal a canal via RTSP
            imagens_pil = []
            labels      = []
            canais_ok   = 0
            canais_live = 0

            for c in canais_meta:
                num_canal    = c["canal"]
                grav         = c.get("gravou_recente")
                ult          = str(c.get("ultimo_registro", ""))
                playback_uri = c.get("playback_uri")
                file_path    = c.get("file_path", "")

                if "IGNORADO" in ult:
                    # Canal sem câmera — exclui do mosaico completamente
                    continue

                if grav is not True:
                    # Sem gravação confirmada — placeholder sem tentar RTSP
                    motivo = "SEM GRAV" if grav is False else "N/D"
                    imagens_pil.append(None)
                    labels.append(f"Cam {num_canal:02d}\n{motivo}")
                    continue

                ini_c, fim_c = inicio_str, fim_str
                if tipo_eff in RPC2:      # 1o arquivo da noite, formato AAAA_MM_DD_HH_MM_SS
                    ini_c = re.sub(r"\D+", "_", c.get("inicio_arquivo") or "")
                    fim_c = fim_noc.strftime("%Y_%m_%d_%H_%M_%S")
                img, st = await asyncio.to_thread(
                    _capturar_canal, num_canal, tipo_eff,
                    playback_uri, file_path, ini_c, fim_c
                )
                if img:
                    imagens_pil.append(img)
                    if st == "live":
                        labels.append(f"Cam {num_canal:02d}\nLIVE")
                        canais_live += 1
                    else:
                        labels.append(f"Cam {num_canal:02d}")
                    canais_ok += 1
                else:
                    imagens_pil.append(None)
                    labels.append(f"Cam {num_canal:02d}\n{st.upper()[:8]}")

            if not imagens_pil:
                await msg.reply_text(
                    f"⚠️ {codigo} — Todos os canais ignorados (sem câmera cadastrada)."
                )
                return

            if not any(img is not None for img in imagens_pil):
                await msg.reply_text(
                    f"⚠️ {codigo} — Nenhum frame capturado no período noturno.\n"
                    f"📅 {inicio_noc.strftime('%d/%m %H:%M')} → {fim_noc.strftime('%H:%M')}\n"
                    "Verifique se o DVR tem gravação entre 23h e 5h."
                )
                return

            # Etapa 3 — mosaico
            # Usa combinar_mosaico padrão (grade automática) e adiciona rodapé informativo
            mosaico_bytes = combinar_mosaico(imagens_pil)
            mosaico_pil   = Image.open(BytesIO(mosaico_bytes.getvalue())).convert("RGB")

            rodape_h  = 28
            rodape    = Image.new("RGB", (mosaico_pil.width, rodape_h), (10, 10, 10))
            draw_r    = ImageDraw.Draw(rodape)
            admin_nome = ""
            if hasattr(update_or_query, "effective_user") and update_or_query.effective_user:
                admin_nome = update_or_query.effective_user.first_name or ""
            draw_r.text(
                (8, 6),
                (f"Noturna {codigo}  |  "
                 f"{inicio_noc.strftime('%d/%m/%Y %H:%M')} → {fim_noc.strftime('%H:%M')}  |  "
                 f"Frames: {canais_ok}/{len(imagens_pil)}"
                 + (f"  |  {admin_nome}" if admin_nome else "")),
                fill=(200, 200, 200),
            )
            final = Image.new("RGB", (mosaico_pil.width, mosaico_pil.height + rodape_h))
            final.paste(mosaico_pil, (0, 0))
            final.paste(rodape, (0, mosaico_pil.height))

            buf = BytesIO()
            # Mosaico noturno: qualidade adaptativa por número de canais
            final.save(buf, format="JPEG", quality=MOSAICO_JPEG_Q,
                       subsampling=MOSAICO_SUBSAMPLING, optimize=True)
            buf.seek(0)

            nota_live = f"\n📡 {canais_live} canal(is) Intelbras — frame ao vivo" if canais_live else ""
            await enviar_foto_com_retry(
                msg, buf,
                caption=(
                    f"🌙 Imagem noturna — {codigo}\n"
                    f"📅 {inicio_noc.strftime('%d/%m/%Y %H:%M')} → {fim_noc.strftime('%H:%M')}\n"
                    f"✅ Frames: {canais_ok}/{len(imagens_pil)}"
                    f"{nota_live}"
                ),
            )

    except asyncio.TimeoutError:
        _cancelado.set()
        logging.warning("imagem noturna: timeout (%ds) para %s", _timeout_noturna, codigo)
        await msg.reply_text(
            f"⏱ {codigo} — Tempo esgotado ({_timeout_noturna}s) na captura noturna.\n"
            "O processo de autenticação ou busca de metadados demorou demais."
        )
    except Exception as e:
        logging.exception("Erro ao capturar noturna para %s: %s", codigo, e)
        await msg.reply_text(f"❌ Falha ao capturar imagem noturna de {codigo}.")
    finally:
        anim_task.cancel()
        try:
            await status_msg.delete()
        except Exception:
            pass
