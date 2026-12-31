# -*- coding: utf-8 -*-
"""bot_core/imagem.py -- UTILITARIOS DE IMAGEM E RTSP (ffmpeg, mosaico)
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (FFMPEG_BIN, FFMPEG_TO_DEFAULT, FFMPEG_TO_KNOWN, Image, _SEM_FFMPEG, _uuid, 
    asyncio, logging, obter_filtro_video, os, re, socket, subprocess, urllib)  # noqa: F401
from dvr_core import marcas as _marcas

# =============================================================================
# UTILITÁRIOS DE IMAGEM E RTSP
# =============================================================================

def dvr_online(ip: str, porta: int, timeout: int = 3) -> bool:
    try:
        with socket.create_connection((ip, porta), timeout=timeout):
            return True
    except OSError:
        return False


async def animacao_processando(msg):
    pontos = ["🔄 Processando", "🔄 Processando.", "🔄 Processando..", "🔄 Processando..."]
    i = 0
    try:
        while True:
            await msg.edit_text(pontos[i % len(pontos)])
            i += 1
            await asyncio.sleep(0.7)
    except asyncio.CancelledError:
        pass
    except Exception:
        pass


def escapar_rtsp(valor: str) -> str:
    """
    Escapa valor para URL RTSP mantendo @ literal (safe="@").
    Permite senhas com @ (ex: Senha@123) sem double-encode (%2540).
    RFC 3986: múltiplos @ → o ÚLTIMO delimita userinfo@host (ffmpeg v2+).
    """
    return urllib.parse.quote(str(valor), safe="@")


def gerar_streams_por_tipo(tipo_stream: str, dvr, canal, usuario, senha):
    ip = dvr["ip"]
    port = dvr.get("rtsp_port", 554)
    usuario_enc = escapar_rtsp(usuario)
    senha_enc = escapar_rtsp(senha)
    # Marca -> padrao de URL (registro de marcas; marca nova do hermes.toml usa
    # o padrao de uma embutida).
    tipo = _marcas.perfil_rtsp((tipo_stream or "").lower())

    if tipo == "hikvision":
        return [
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/Streaming/Channels/{canal*100+1}",
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/Streaming/Channels/{canal*100+2}",
        ]

    if tipo in ["intelbras", "jfl"]:
        return [
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/cam/realmonitor?channel={canal}&subtype=0",
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/cam/realmonitor?channel={canal}&subtype=1",
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/h264/ch{canal}/main/av_stream",
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/h264/ch{canal}/sub/av_stream",
        ]

    # INPEX / OEM Uniview: padrao proprio (s0 = main, s1 = sub).
    # Validado no IPX-NVR3008DP: DESCRIBE 200 em c1..c8, video H.265.
    if tipo == "inpex":
        return [
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/unicast/c{canal}/s0/live",
            f"rtsp://{usuario_enc}:{senha_enc}@{ip}:{port}/unicast/c{canal}/s1/live",
        ]

    return []


def gerar_streams(dvr, canal, usuario, senha):
    tipo_preferido = (dvr.get("tipo_stream_detectado") or dvr.get("tipo_stream") or _marcas.PADRAO).lower()
    return gerar_streams_por_tipo(tipo_preferido, dvr, canal, usuario, senha)


def capturar_frame(rtsp_url, arquivo, timeout_s: int = FFMPEG_TO_DEFAULT, filtro: str | None = None):
    """Captura um frame RTSP via FFmpeg.

    timeout_s: 8 para DVRs com credenciais conhecidas,
               12 padrão, 20 para noturna (playback pode demorar mais).
    filtro: -vf do ffmpeg; None = célula do mosaico.
    """
    comando = [
        FFMPEG_BIN, "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-i", rtsp_url,
        "-frames:v", "1",
        "-vf", filtro or obter_filtro_video(),
        "-y", arquivo
    ]
    try:
        with _SEM_FFMPEG:
            resultado = subprocess.run(
                comando,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout_s
            )
    except subprocess.TimeoutExpired:
        return "timeout"
    except Exception as e:
        logging.exception("Erro ao executar ffmpeg: %s", e)
        return "fail"

    stderr = (resultado.stderr or "").lower()

    if resultado.returncode == 0 and os.path.exists(arquivo):
        return "ok"
    # Motivo real da falha no bot.log, sem usuario/senha (rtsp://***@host/...)
    _mask = lambda t: re.sub(r"rtsp://[^/\s]*@", "rtsp://***@", t or "")
    logging.info("ffmpeg: %s -> rc=%s %s", _mask(rtsp_url), resultado.returncode,
                 _mask((resultado.stderr or "").strip().replace("\n", " | "))[:300])
    if "401" in stderr or "unauthorized" in stderr:
        return "auth_fail"
    if (
        "timed out" in stderr
        or "connection refused" in stderr
        or "refused" in stderr
        or "no route to host" in stderr
        or "network is unreachable" in stderr
    ):
        return "offline"
    return "fail"


def montar_fila_senhas(dvr: dict, senhas_globais: list[str]):
    fila = []
    for senha in [
        dvr.get("ultima_senha_valida"),
        dvr.get("senha_principal"),
        *dvr.get("senhas_fallback", []),
        *senhas_globais,
    ]:
        senha_txt = str(senha or "").strip()
        if senha_txt and senha_txt not in fila:
            fila.append(senha_txt)
    return fila


def capturar_canal_com_tipos_e_senhas(dvr, canal, codigo, usuario, senhas, tipos_teste, filtro=None):
    offline_detectado = False
    timeout_detectado = False
    auth_detectado = False

    # Timeout adaptativo: DVR com aprendizado completo → 8 s; descoberta → 12 s
    _tem_senha = bool(dvr.get("ultima_senha_valida") or (senhas and len(senhas) == 1))
    _tem_tipo  = bool(dvr.get("tipo_stream_detectado"))
    _ff_to = FFMPEG_TO_KNOWN if (_tem_senha and _tem_tipo) else FFMPEG_TO_DEFAULT

    # So passa para a proxima senha se a atual foi RECUSADA (401). Se ela deu
    # timeout/falha, a senha nao esta errada: testar as outras so gerava logins
    # recusados (bloqueio por tentativas) e o canal saia como "auth_fail" quando
    # o problema real era timeout da senha certa.
    for tipo in tipos_teste:
        for senha in senhas:
            recusada = False
            for url in gerar_streams_por_tipo(tipo, dvr, canal, usuario, senha):
                arquivo = f"temp_{codigo}_{canal}_{_uuid.uuid4().hex[:8]}.jpg"
                try:
                    status = capturar_frame(url, arquivo, timeout_s=_ff_to, filtro=filtro)
                    if status == "ok":
                        with Image.open(arquivo) as im:
                            return im.convert("RGB"), "ok", senha, tipo
                    if status == "auth_fail":
                        auth_detectado = True
                        recusada = True
                        break          # outras URLs com a mesma senha: mesmo 401
                    elif status == "offline":
                        offline_detectado = True
                    elif status == "timeout":
                        timeout_detectado = True
                finally:
                    if os.path.exists(arquivo):
                        try:
                            os.remove(arquivo)
                        except OSError:
                            pass
            if not recusada:
                break                  # senha aceita (ou sem resposta): nao escala
        if timeout_detectado or offline_detectado:
            break                      # DVR respondeu ao tipo mas nao entregou frame

    if timeout_detectado:
        return None, "timeout", None, None
    if offline_detectado:
        return None, "offline", None, None
    if auth_detectado:
        return None, "auth_fail", None, None
    return None, "fail", None, None


def descobrir_tipo_stream_por_modelo(modelo: str):
    # Prefixos/trechos de modelo vem do registro de marcas ([marcas.*].modelos).
    return _marcas.por_modelo(modelo)


def obter_tipos_teste(dvr: dict):
    # Tipo ja detectado: testa SO ele. Antes um Hikvision tambem recebia as URLs
    # Intelbras/JFL (4 URLs x N senhas por canal), cada uma um login recusado
    # a mais — o DVR bloqueia o IP do servidor por tentativas e ate a senha
    # certa passa a levar 401.
    detectado = (dvr.get("tipo_stream_detectado") or "").lower()
    if detectado:
        return [detectado]
    tipos = []
    for tipo in [
        (dvr.get("tipo_stream_detectado") or "").lower(),
        (dvr.get("tipo_stream") or "").lower(),
        descobrir_tipo_stream_por_modelo(dvr.get("modelo") or ""),
        "hikvision",
        "intelbras",
        "jfl",
    ]:
        if tipo and tipo not in tipos:
            tipos.append(tipo)
    return tipos


def montar_texto_offline(codigo, dvr):
    return (
        f"❌ {codigo} — DVR OFFLINE\n\n"
        f"Modelo: {dvr.get('modelo', 'N/D')}\n"
        f"IP: {dvr.get('ip', 'N/D')}\n"
        f"Canais: {dvr.get('canais', 'N/D')}\n"
    )


def texto_erro_canal(canal, status):
    if status == "auth_fail":
        return f"Cam {canal}\nAUTH"
    if status == "offline":
        return f"Cam {canal}\nOFFLINE"
    if status == "timeout":
        return f"Cam {canal}\nTIMEOUT"
    return f"Cam {canal}\nFALHA"


async def enviar_foto_com_retry(msg, photo_buf, caption: str, reply_markup=None, max_tentativas: int = 2):
    """Envia foto com retry automático em caso de TimedOut do Telegram."""
    from telegram.error import TimedOut as _TgTimedOut
    for tentativa in range(1, max_tentativas + 1):
        try:
            photo_buf.seek(0)
            return await msg.reply_photo(
                photo=photo_buf,
                caption=caption,
                reply_markup=reply_markup,
            )
        except _TgTimedOut:
            if tentativa < max_tentativas:
                logging.warning("Telegram TimedOut ao enviar foto (tentativa %d/%d) — retry...",
                                tentativa, max_tentativas)
                await asyncio.sleep(2)
            else:
                logging.error("Telegram TimedOut ao enviar foto após %d tentativas.", max_tentativas)
                raise
