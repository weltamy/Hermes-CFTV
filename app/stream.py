# -*- coding: utf-8 -*-
"""
app/stream.py  --  Proxy HLS para o dashboard de monitoramento.

Arquitetura:
  _sources[(dvr_id, canal)] -> um unico processo ffmpeg por canal
  _sessions[sid]            -> uma sessao por cliente conectado

Varios clientes podem assistir o mesmo canal simultaneamente reusando
o mesmo ffmpeg e os mesmos segmentos .ts em disco.
O ffmpeg so e encerrado quando o ultimo cliente para de fazer ping.

Endpoints:
  POST /stream/start/<dvr_id>?canal=<n>  -> cria/reusa fonte, retorna sid + playlist URL
                                           &stream=main -> mainstream (padrao: substream)
  GET  /stream/hls/<sid>/playlist.m3u8   -> serve playlist (via sessao)
  GET  /stream/hls/<sid>/<seg>.ts        -> serve segmentos (via sessao)
  POST /stream/ping/<sid>                -> keepalive  {ok, restante, clientes}
  POST /stream/stop/<sid>                -> encerra sessao do cliente
  POST /stream/ptz/<dvr_id>?canal=<n>    -> move o canal PTZ (ISAPI PTZCtrl)
  POST /stream/ptz/<dvr_id>/lente        -> iris / foco do canal (ISAPI Video)
"""
import os
import re
import subprocess
import threading
import tempfile
import shutil
import time
import uuid
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from urllib.parse import quote

from flask import Blueprint, Response, abort, request, jsonify
from flask_login import login_required, current_user

from PIL import Image, ImageDraw

from .database import get_db
from .utils import (obter_config, IMAGE_BANK_DIR, salvar_imagem_indexada,
                    desativar_imagens_excedentes)
from .extensions import csrf, limiter
from .crypto import dec
from dvr_core import marcas as _marcas


def _achar_ffmpeg():
    """FFMPEG_BIN (caminho ou so o nome) ou o ffmpeg do PATH; None se nao houver."""
    return shutil.which(os.getenv("FFMPEG_BIN") or "ffmpeg")

bp = Blueprint("stream", __name__, url_prefix="/stream")

logger = logging.getLogger("hermes")

# ── constantes ────────────────────────────────────────────────────────────────
_TIMEOUT_S          = 20    # segundos sem ping para expirar sessao
_MAX_DURACAO        = 180   # segundos maximos de uma sessao
_MAX_SESS_POR_FONTE = 8     # clientes simultaneos por canal

# ── print nativo (historico de imagens) ───────────────────────────────────────
# O HLS usa SUBSTREAM (854x480 transcodificado). O print usa MAINSTREAM sem
# nenhum filtro de escala -- resolucao e aspect ratio originais do DVR.
_PRINT_TIMEOUT_CANAL = 12   # segundos de ffmpeg por canal
_PRINT_WORKERS       = 4    # capturas simultaneas (HLS ja foi encerrado antes)
_PRINT_QSCALE        = "2"  # -q:v 2 -> JPEG quase sem perda (escala 2-31)
# Celula do mosaico -- espelha o player: aspect-ratio 16/9 + object-fit cover.
_PRINT_CELULA_W      = 960
_PRINT_CELULA_H      = 540
_PRINT_JPEG_Q        = 92

# ── qualidade do ao vivo ──────────────────────────────────────────────────────
# sub (padrao) = substream escalado 854x480. main = mainstream em 1280x720
# (transcodificado para H.264: custa mais CPU no servidor que o sub).
_ESCALA_SUB  = "854:480"
_ESCALA_MAIN = "1280:720"

# ── estado global ─────────────────────────────────────────────────────────────
_sources  = {}          # (dvr_id, canal) [sub] | (dvr_id, canal, "main") -> {proc, tmpdir, started_at, sids}
_sessions = {}          # sid -> {dvr_id, canal, last_ping, started_at}
_starting = set()       # source_keys em processo de inicializacao
_lock     = threading.Lock()


# ── helpers internos ──────────────────────────────────────────────────────────

def _chave_fonte(dvr_id, canal, qual="sub"):
    """Substream mantem a chave antiga (dvr_id, canal) -- dashboard inalterado.
    Mainstream ganha chave propria para nao reaproveitar o ffmpeg do sub."""
    return (dvr_id, canal) if qual != "main" else (dvr_id, canal, "main")


def _chave_sessao(sess):
    return _chave_fonte(sess["dvr_id"], sess["canal"], sess.get("qual", "sub"))


def _total_fontes():
    # Conta tambem as fontes subindo: antes varios starts simultaneos passavam
    # todos pela checagem e estouravam stream_max_conexoes.
    with _lock:
        return len(_sources) + len(_starting)


def _fonte_morta(src) -> bool:
    proc = src.get("proc")
    return proc is None or proc.poll() is not None


def _descartar_fonte_morta(key, src):
    """Tira a fonte (ffmpeg ja encerrado) e as sessoes dela. Chamar COM _lock.
    As sessoes somem -> o ping do cliente devolve 404 e o player para."""
    _sources.pop(key, None)
    for sid in list(src["sids"]):
        _sessions.pop(sid, None)
    src["sids"].clear()


def _matar_fonte(src, dvr_id, canal):
    proc   = src.get("proc")
    tmpdir = src.get("tmpdir")
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
    if tmpdir and os.path.isdir(tmpdir):
        shutil.rmtree(tmpdir, ignore_errors=True)
    logger.info("stream: fonte encerrada dvr=%s canal=%s", dvr_id, canal)


def _stop_sessao(sid, motivo="encerrado"):
    with _lock:
        sess = _sessions.pop(sid, None)
        if not sess:
            return
        key = _chave_sessao(sess)
        src = _sources.get(key)
        if src:
            src["sids"].discard(sid)
            fonte_para_matar = _sources.pop(key) if not src["sids"] else None
        else:
            fonte_para_matar = None

    logger.info("stream: sessao sid=%s dvr=%s canal=%s motivo=%s",
                sid[:8], sess["dvr_id"], sess["canal"], motivo)
    if fonte_para_matar:
        _matar_fonte(fonte_para_matar, sess["dvr_id"], sess["canal"])


def _cleanup_loop():
    """Expira sessoes inativas e remove fontes orfas/mortas a cada 5 segundos.
    Protegido: uma excecao aqui matava a thread para sempre (sessoes nunca
    expiravam e os ffmpeg se acumulavam)."""
    while True:
        time.sleep(5)
        try:
            _cleanup_passo()
        except Exception:
            logger.exception("stream: erro na limpeza (a thread continua)")


def _cleanup_passo():
    now = time.monotonic()
    with _lock:
        expiradas = [
            (sid, dict(s)) for sid, s in _sessions.items()
            if now - s["last_ping"] > _TIMEOUT_S
            or now - s["started_at"] > _MAX_DURACAO
        ]
    for sid, s in expiradas:
        motivo = "inatividade" if now - s["last_ping"] > _TIMEOUT_S else "limite_tempo"
        _stop_sessao(sid, motivo)
    # limpa fontes que ficaram sem sessoes (seguranca extra)
    with _lock:
        orfas = [(k, v) for k, v in _sources.items() if not v["sids"]]
    for key, src in orfas:
        with _lock:
            _sources.pop(key, None)
        _matar_fonte(src, key[0], key[1])
        logger.warning("stream: fonte orfa removida dvr=%s canal=%s", key[0], key[1])
    # ffmpeg que morreu (DVR derrubou o RTSP): antes a fonte seguia registrada
    # e novos clientes entravam nela com spinner eterno.
    with _lock:
        mortas = [(k, v) for k, v in _sources.items() if _fonte_morta(v)]
        for key, src in mortas:
            _descartar_fonte_morta(key, src)
    for key, src in mortas:
        _matar_fonte(src, key[0], key[1])
        logger.warning("stream: ffmpeg encerrou sozinho, fonte descartada dvr=%s canal=%s",
                       key[0], key[1])


threading.Thread(target=_cleanup_loop, daemon=True).start()


def _rtsp_urls(tipo, ip, porta, usuario, senha, canal):
    """Gera lista de URLs RTSP a tentar, ordenadas por probabilidade."""
    u  = quote(usuario or "", safe="")
    p  = quote(senha   or "", safe="")
    ch = canal * 100 + 2
    hik = "rtsp://{}:{}@{}:{}/Streaming/Channels/{}".format(u, p, ip, porta, ch)
    cam = "rtsp://{}:{}@{}:{}/cam/realmonitor?channel={}&subtype=1".format(u, p, ip, porta, canal)
    h26 = "rtsp://{}:{}@{}:{}/h264/ch{:02d}/sub/av_stream".format(u, p, ip, porta, canal)
    # INPEX / OEM Uniview -- padrao proprio, nao casa com nenhum dos acima.
    # Validado no IPX-NVR3008DP: DESCRIBE 200 em c1..c8, video H.265.
    unv = "rtsp://{}:{}@{}:{}/unicast/c{}/s1/live".format(u, p, ip, porta, canal)
    tipo = _marcas.perfil_rtsp((tipo or _marcas.PADRAO).lower())
    if tipo == "hikvision":
        return [hik]
    elif tipo == "intelbras":
        return [cam, h26, hik]
    elif tipo == "jfl":
        return [h26, cam, hik]
    elif tipo == "inpex":
        return [unv]
    else:
        return [cam, hik, h26, unv]


def _rtsp_urls_main(tipo, ip, porta, usuario, senha, canal):
    """
    URLs do MAINSTREAM (stream primario, resolucao cheia) -- usadas apenas pelo
    print para o historico. Espelha gerar_streams_por_tipo() do bot.py, que ja
    valida esses caminhos em producao.

    Diferenca em relacao a _rtsp_urls(): ali o sufixo e o substream
    (Channels/N02, subtype=1); aqui e o principal (Channels/N01, subtype=0).
    """
    u = quote(usuario or "", safe="")
    p = quote(senha   or "", safe="")
    tipo = _marcas.perfil_rtsp((tipo or _marcas.PADRAO).lower())

    hik = "rtsp://{}:{}@{}:{}/Streaming/Channels/{}".format(u, p, ip, porta, canal * 100 + 1)
    cam = "rtsp://{}:{}@{}:{}/cam/realmonitor?channel={}&subtype=0".format(u, p, ip, porta, canal)
    # Firmwares divergem no zero a esquerda: _rtsp_urls() usa ch03 e o bot.py
    # usa ch3. As duas formas entram na fila -- a que responder vence.
    h26 = "rtsp://{}:{}@{}:{}/h264/ch{:02d}/main/av_stream".format(u, p, ip, porta, canal)
    h26b = "rtsp://{}:{}@{}:{}/h264/ch{}/main/av_stream".format(u, p, ip, porta, canal)
    # INPEX / OEM Uniview: s0 = mainstream, s1 = substream.
    unv = "rtsp://{}:{}@{}:{}/unicast/c{}/s0/live".format(u, p, ip, porta, canal)

    if tipo == "hikvision":
        return [hik, cam]
    if tipo == "intelbras":
        return [cam, h26, h26b, hik]
    if tipo == "jfl":
        return [h26, h26b, cam, hik]
    if tipo == "inpex":
        return [unv]
    return [cam, hik, h26, h26b, unv]


def _capturar_frame_nativo(ffmpeg_bin, url, destino, timeout_s=_PRINT_TIMEOUT_CANAL):
    """
    Captura 1 frame SEM filtro de escala -- resolucao e aspect ratio nativos.
    Retorna True se gerou arquivo nao vazio.
    """
    cmd = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-i", url,
        "-frames:v", "1",
        "-q:v", _PRINT_QSCALE,
        "-y", destino,
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return False, "timeout"
    except Exception as e:
        logger.warning("print: falha ao executar ffmpeg: %s", e)
        return False, "erro_ffmpeg"

    if proc.returncode == 0 and os.path.isfile(destino) and os.path.getsize(destino) > 0:
        return True, "ok"

    err = (proc.stderr or b"").decode("utf-8", errors="replace").lower()
    if "401" in err or "unauthorized" in err:
        return False, "auth"
    if "refused" in err or "unreachable" in err or "timed out" in err:
        return False, "offline"
    return False, "falha"


def _grade_player(n):
    """
    Mesma grade do player no dashboard (_cols em dashboard.html):
    1 canal -> 1 coluna, ate 4 -> 2, ate 9 -> 3, acima -> 4.
    O mosaico do print sai visualmente identico ao que o operador estava vendo.
    """
    cols = 1 if n <= 1 else 2 if n <= 4 else 3 if n <= 9 else 4
    rows = (n + cols - 1) // cols
    return cols, rows


def _preencher_celula(img, largura, altura):
    """
    Equivalente ao object-fit: cover do player -- amplia proporcionalmente ate
    cobrir a celula e corta o excedente pelo centro. Preenche o espaco todo sem
    distorcer; o custo e perder as bordas quando o ratio da camera difere do
    ratio da celula.
    """
    if img.width <= 0 or img.height <= 0:
        return Image.new("RGB", (largura, altura), (10, 10, 10))
    escala = max(largura / img.width, altura / img.height)
    novo_w = max(largura, round(img.width * escala))
    novo_h = max(altura, round(img.height * escala))
    redim = img.resize((novo_w, novo_h), Image.LANCZOS)
    esq = (novo_w - largura) // 2
    topo = (novo_h - altura) // 2
    return redim.crop((esq, topo, esq + largura, topo + altura))


def _celula_indisponivel(canal, motivo, largura, altura):
    """Placeholder de canal que nao respondeu -- mantem a grade alinhada."""
    rotulos = {"timeout": "TIMEOUT", "auth": "AUTH", "offline": "OFFLINE",
               "erro_ffmpeg": "ERRO", "gravacao": "ERRO AO GRAVAR"}
    img = Image.new("RGB", (largura, altura), (16, 20, 28))
    draw = ImageDraw.Draw(img)
    draw.text((largura // 2 - 46, altura // 2 - 14),
              "CAM {}".format(canal), fill=(120, 132, 148))
    draw.text((largura // 2 - 46, altura // 2 + 2),
              rotulos.get(motivo, "SEM IMAGEM"), fill=(200, 90, 90))
    return img


def _montar_mosaico_print(capturas, total_canais):
    """
    capturas: {canal: caminho_jpg | None}. Monta o mosaico na grade do player,
    celula 960x540 preenchida por cover, e devolve os bytes JPEG.
    """
    cols, rows = _grade_player(total_canais)
    cw, ch = _PRINT_CELULA_W, _PRINT_CELULA_H
    # Teto do mosaico: evita alocar centenas de MB em DVR de muitos canais.
    fator = min(1.0, 8600 / (cols * cw + rows * ch))
    cw, ch = max(160, int(cw * fator)), max(90, int(ch * fator))

    mosaico = Image.new("RGB", (cols * cw, rows * ch), (0, 0, 0))
    for i in range(total_canais):
        canal = i + 1
        caminho, motivo = capturas.get(canal, (None, "falha"))
        if caminho:
            with Image.open(caminho) as im:
                celula = _preencher_celula(im.convert("RGB"), cw, ch)
        else:
            celula = _celula_indisponivel(canal, motivo, cw, ch)
        mosaico.paste(celula, ((i % cols) * cw, (i // cols) * ch))

    buf = BytesIO()
    mosaico.save(buf, format="JPEG", quality=_PRINT_JPEG_Q,
                 subsampling=0, optimize=True)
    return buf.getvalue(), mosaico.size


def _encerrar_fontes_do_dvr(dvr_id):
    """
    Encerra todas as fontes HLS de um DVR antes de capturar o print.
    Libera os slots de stream simultaneo do gravador -- sem isso o DVR recusa
    as conexoes de mainstream em aparelhos de muitos canais.
    """
    with _lock:
        alvos = [(k, v) for k, v in list(_sources.items()) if k[0] == dvr_id]
        for key, src in alvos:
            _sources.pop(key, None)
            for sid in list(src["sids"]):
                _sessions.pop(sid, None)
    for key, src in alvos:
        _matar_fonte(src, key[0], key[1])
    if alvos:
        logger.info("print: %d fonte(s) HLS encerradas para liberar dvr=%s",
                    len(alvos), dvr_id)
    return len(alvos)


def _resolver_senha(dvr_id, row_senha_principal, cfg):
    """
    Decifra a senha do DVR via Fernet.
    Fallback para global_passwords se a senha nao estiver cadastrada ou
    dec() retornar o ciphertext (ex.: FLASK_SECRET_KEY incorreta).

    O campo global_passwords aceita senhas separadas por virgula OU quebra de
    linha (campo textarea na config) -- a primeira entrada e usada como fallback.
    """
    from .crypto import _FERNET_PREFIX  # prefixo "gAAAAA"

    senha = dec(row_senha_principal or "")

    # Detecta falha silenciosa do dec() -- retornou o proprio ciphertext
    if senha.startswith(_FERNET_PREFIX):
        logger.warning(
            "stream: dec() retornou ciphertext para dvr=%s "
            "(FLASK_SECRET_KEY incorreta ou chave ausente) -- usando fallback",
            dvr_id
        )
        senha = ""

    if not senha:
        raw = cfg.get("global_passwords", "12345") or "12345"
        lista = [s.strip() for s in re.split(r"[,\n\r]+", raw) if s.strip()]
        senha = lista[0] if lista else "12345"
        logger.debug("stream: dvr=%s usando senha global_passwords[0]", dvr_id)

    return senha


def _iniciar_ffmpeg(ffmpeg_bin, url, tmpdir, escala=_ESCALA_SUB):
    """Lanca ffmpeg em modo HLS. Suporta H.264 e H.265 (HEVC)."""
    playlist = os.path.join(tmpdir, "playlist.m3u8")
    segment  = os.path.join(tmpdir, "seg%03d.ts")
    cmd = [
        ffmpeg_bin,
        "-loglevel", "warning",
        # probesize reduzido para inicializar rapido; err_detect/max_error_rate
        # compensam os primeiros frames HEVC invalidos sem travar o pipeline
        "-probesize",        "5000000",
        "-analyzeduration",  "5000000",
        # flags de resiliencia para streams RTSP comprimidos
        "-fflags",           "+nobuffer+discardcorrupt+igndts",
        "-err_detect",       "ignore_err",
        "-flags",            "low_delay",
        "-max_error_rate",   "1.0",
        "-avoid_negative_ts","make_zero",
        "-rtsp_transport",   "tcp",
        "-i", url,
        # transcodifica para H.264 -- compativel com todos os browsers via HLS
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-vf", "scale=" + escala, "-r", "15", "-g", "15", "-sc_threshold", "0",
        "-an",
        # saida HLS segmentada
        "-f", "hls",
        "-hls_time", "1",
        "-hls_list_size", "5",
        "-hls_flags", "delete_segments+append_list+independent_segments",
        "-hls_segment_filename", segment,
        playlist,
    ]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


# Avisos do decodificador que o ffmpeg solta ao transcodificar H.265/H.264 com quadros
# incompletos (inicio no meio do GOP, perda de pacote). Com -err_detect ignore_err ele segue
# normalmente: eram ~99% dos WARNING do painel.log (centenas por hora com video ao vivo aberto).
# Agora so contam e saem num resumo INFO quando o ffmpeg termina.
_FFMPEG_RUIDO = re.compile(
    r"Skipping invalid undecodable NALU|Could not find ref with POC|Error constructing the frame RPS"
    r"|PPS id out of range|non-existing PPS \d+ referenced|\bno frame!|VPS \d+ does not exist"
    r"|deprecated pixel format used|Last message repeated \d+ times")
# ffmpeg repete a URL de entrada no erro ("Error opening input file rtsp://user:senha@host...")
_URL_CRED = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s@]+@", re.I)


def _linha_ffmpeg_segura(txt):
    return _URL_CRED.sub(r"\1***@", txt)


def _log_stderr(proc, dvr_id, canal):
    ruido = 0
    try:
        for line in iter(proc.stderr.readline, b""):
            txt = line.decode("utf-8", errors="replace").rstrip()
            if not txt:
                continue
            if _FFMPEG_RUIDO.search(txt):
                ruido += 1
                continue
            logger.warning("stream[dvr=%s canal=%s] ffmpeg: %s", dvr_id, canal, _linha_ffmpeg_segura(txt))
    except Exception:
        pass
    finally:
        if ruido:
            logger.info("stream[dvr=%s canal=%s] ffmpeg: %d aviso(s) de quadro com defeito ignorados",
                        dvr_id, canal, ruido)


# ── endpoints ─────────────────────────────────────────────────────────────────

@bp.route("/start/<int:dvr_id>", methods=["POST"])
@csrf.exempt
@login_required
def stream_start(dvr_id):
    cfg = obter_config()
    if str(cfg.get("stream_habilitado", "0")) != "1":
        return jsonify({"ok": False, "error": "stream_desabilitado"}), 403

    db  = get_db()
    row = db.execute(
        "SELECT d.id, d.ip, d.rtsp_port, d.canais, d.canais_detectados,"
        " d.tipo_stream, d.tipo_stream_detectado,"
        " d.usuario_login, d.senha_principal, d.ativo"
        " FROM dvrs d WHERE d.id = ? AND d.ativo = 1",
        (dvr_id,),
    ).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "dvr_nao_encontrado"}), 404

    tipo = row["tipo_stream_detectado"] or row["tipo_stream"] or _marcas.PADRAO

    try:
        total_canais = int(row["canais_detectados"] or row["canais"] or 1)
    except (ValueError, TypeError):
        total_canais = 1

    canal = max(1, int(request.args.get("canal", 1) or 1))
    canal = min(canal, max(1, total_canais))
    qual = "main" if (request.args.get("stream") or "").lower() == "main" else "sub"
    source_key = _chave_fonte(dvr_id, canal, qual)

    # ── fast path: fonte ja ativa -> apenas registra nova sessao ─────────────
    fonte_morta = None
    with _lock:
        src = _sources.get(source_key)
        if src and _fonte_morta(src):
            # ffmpeg ja encerrou: descarta e sobe um novo abaixo
            _descartar_fonte_morta(source_key, src)
            fonte_morta, src = src, None
        if src:
            # evicao proativa: remove sessoes sem ping nos ultimos TIMEOUT_S/2
            now_e = time.monotonic()
            stale = [s for s in list(src["sids"])
                     if s in _sessions
                     and now_e - _sessions[s]["last_ping"] > _TIMEOUT_S / 2]
            for s in stale:
                _sessions.pop(s, None)
                src["sids"].discard(s)
                logger.info("stream: sessao inativa eviccionada sid=%s dvr=%s canal=%s",
                            s[:8], dvr_id, canal)

            if len(src["sids"]) >= _MAX_SESS_POR_FONTE:
                logger.warning("stream: limite atingido dvr=%s canal=%s clientes=%d",
                               dvr_id, canal, len(src["sids"]))
                return jsonify({"ok": False, "error": "limite_sessoes"}), 429

            sid = str(uuid.uuid4())
            now = time.monotonic()
            _sessions[sid] = {"dvr_id": dvr_id, "canal": canal, "qual": qual,
                               "last_ping": now, "started_at": now}
            src["sids"].add(sid)
            logger.info("stream: proxy reusado dvr=%s canal=%s sid=%s clientes=%d",
                        dvr_id, canal, sid[:8], len(src["sids"]))
            return jsonify({"ok": True, "sid": sid, "stream": qual,
                            "playlist": "/stream/hls/{}/playlist.m3u8".format(sid)})

        if source_key in _starting:
            return jsonify({"ok": False, "error": "iniciando"}), 503

        # ── limite global de fontes (ativas + subindo), checado na mesma trava
        max_conn = int(cfg.get("stream_max_conexoes") or 4)
        if len(_sources) + len(_starting) >= max_conn:
            limite = True
        else:
            limite = False
            _starting.add(source_key)
    if fonte_morta is not None:
        _matar_fonte(fonte_morta, dvr_id, canal)
        logger.warning("stream: ffmpeg morto descartado no start dvr=%s canal=%s", dvr_id, canal)
    if limite:
        return jsonify({"ok": False, "error": "limite_conexoes"}), 429

    # ── resolve credenciais (criptografia Fernet) ─────────────────────────────
    usuario = row["usuario_login"] or cfg.get("global_user", "admin")
    senha   = _resolver_senha(dvr_id, row["senha_principal"], cfg)

    ffmpeg_bin = _achar_ffmpeg()
    if not ffmpeg_bin:
        with _lock:
            _starting.discard(source_key)
        return jsonify({"ok": False, "error": "ffmpeg_nao_encontrado"}), 503

    _gerar_urls = _rtsp_urls_main if qual == "main" else _rtsp_urls
    urls = _gerar_urls(tipo, row["ip"], int(row["rtsp_port"] or 554),
                       usuario, senha, canal)

    # ── tenta cada URL ate uma funcionar ──────────────────────────────────────
    for i, url in enumerate(urls):
        try:
            at      = url.rindex("@")
            url_log = "rtsp://***@" + url[at + 1:]
        except Exception:
            url_log = url
        logger.info("stream: dvr=%s canal=%s tentativa %d/%d %s",
                    dvr_id, canal, i + 1, len(urls), url_log)

        tmpdir = tempfile.mkdtemp(prefix="hermes_hls_")
        proc   = _iniciar_ffmpeg(ffmpeg_bin, url, tmpdir,
                                 _ESCALA_MAIN if qual == "main" else _ESCALA_SUB)
        threading.Thread(target=_log_stderr, args=(proc, dvr_id, canal),
                         daemon=True).start()

        playlist = os.path.join(tmpdir, "playlist.m3u8")
        deadline = time.monotonic() + 10
        ok = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if (os.path.exists(playlist) and os.path.getsize(playlist) > 0
                    and any(f.endswith(".ts") for f in os.listdir(tmpdir))):
                ok = True
                break
            time.sleep(0.2)

        if ok:
            sid = str(uuid.uuid4())
            now = time.monotonic()
            with _lock:
                _sources[source_key] = {"proc": proc, "tmpdir": tmpdir,
                                        "started_at": now, "sids": {sid}}
                _sessions[sid] = {"dvr_id": dvr_id, "canal": canal, "qual": qual,
                                   "last_ping": now, "started_at": now}
                _starting.discard(source_key)
            logger.info("stream: nova fonte dvr=%s canal=%s sid=%s",
                        dvr_id, canal, sid[:8])
            return jsonify({"ok": True, "sid": sid, "stream": qual,
                            "playlist": "/stream/hls/{}/playlist.m3u8".format(sid)})

        # URL falhou -- termina ffmpeg e limpa tmpdir antes de tentar proxima
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        shutil.rmtree(tmpdir, ignore_errors=True)

    with _lock:
        _starting.discard(source_key)
    return jsonify({"ok": False, "error": "stream_indisponivel"}), 503


@bp.route("/hls/<sid>/<path:filename>")
@login_required
def stream_hls_file(sid, filename):
    with _lock:
        sess = _sessions.get(sid)
        if not sess:
            abort(404)
        src = _sources.get(_chave_sessao(sess))
    if not src:
        abort(404)
    if not (filename.endswith(".m3u8") or filename.endswith(".ts")):
        abort(400)
    fpath = os.path.join(src["tmpdir"], os.path.basename(filename))
    if not os.path.exists(fpath):
        abort(404)
    mime = ("application/vnd.apple.mpegurl"
            if filename.endswith(".m3u8") else "video/MP2T")
    # Le tudo de uma vez (arquivos pequenos) e fecha na hora: no Windows o
    # ffmpeg reescreve o playlist e apaga .ts velhos enquanto o send_file os
    # mantinha abertos -> PermissionError (500) aqui e "failed to delete old
    # segment" no ffmpeg. Choque persistente -> 503 (o hls.js tenta de novo).
    dados = None
    for _tent in range(3):
        try:
            with open(fpath, "rb") as f:
                dados = f.read()
            break
        except FileNotFoundError:
            abort(404)
        except PermissionError:
            time.sleep(0.05)
    if dados is None:
        abort(503)
    resp = Response(dados, mimetype=mime)
    resp.headers["Cache-Control"] = "no-cache, no-store"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


@bp.route("/ping/<sid>", methods=["POST"])
@csrf.exempt
@login_required
def stream_ping(sid):
    with _lock:
        sess = _sessions.get(sid)
        if sess:
            now      = time.monotonic()
            sess["last_ping"] = now
            restante = max(0, _MAX_DURACAO - (now - sess["started_at"]))
            src      = _sources.get(_chave_sessao(sess))
            clientes = len(src["sids"]) if src else 1
            return jsonify({"ok": True, "restante": int(restante),
                            "clientes": clientes})
    return jsonify({"ok": False, "error": "sessao_nao_encontrada"}), 404
@bp.route("/stop/<sid>", methods=["POST"])
@csrf.exempt
@login_required
def stream_stop(sid):
    _stop_sessao(sid, "cliente_parou")
    return jsonify({"ok": True})


# ── print nativo para o historico de imagens ──────────────────────────────────

@bp.route("/print/<int:dvr_id>", methods=["POST"])
@csrf.exempt
@login_required
def stream_print(dvr_id):
    """
    Captura TODOS os canais do DVR em resolucao nativa e grava UM mosaico em
    image_bank/print_antigo, na mesma grade do player (ate 4 colunas, celula
    16:9 preenchida por cover) -- o print sai igual ao que o operador via.

    Nao reaproveita o HLS: o HLS e substream transcodificado para 854x480, o que
    limitaria o historico a essa resolucao. Aqui o ffmpeg le o mainstream direto,
    sem -vf scale, preservando resolucao e aspect ratio do gravador.

    Encerra as fontes HLS ativas deste DVR antes de comecar (o gravador tem
    limite de streams simultaneos). O front reconstroi o grid ao receber a
    resposta.
    """
    if not getattr(current_user, "is_admin", False):
        return jsonify({"ok": False, "error": "sem_permissao"}), 403

    cfg = obter_config()
    if str(cfg.get("stream_habilitado", "0")) != "1":
        return jsonify({"ok": False, "error": "stream_desabilitado"}), 403

    db  = get_db()
    row = db.execute(
        "SELECT id, codigo, ip, rtsp_port, canais, canais_detectados,"
        " tipo_stream, tipo_stream_detectado, usuario_login, senha_principal"
        " FROM dvrs WHERE id = ? AND ativo = 1",
        (dvr_id,),
    ).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "dvr_nao_encontrado"}), 404

    codigo = row["codigo"]
    tipo   = row["tipo_stream_detectado"] or row["tipo_stream"] or _marcas.PADRAO
    try:
        total_canais = int(row["canais_detectados"] or row["canais"] or 1)
    except (ValueError, TypeError):
        total_canais = 1
    total_canais = max(1, min(total_canais, 64))

    ffmpeg_bin = _achar_ffmpeg()
    if not ffmpeg_bin:
        return jsonify({"ok": False, "error": "ffmpeg_nao_encontrado"}), 503

    usuario = row["usuario_login"] or cfg.get("global_user", "admin")
    senha   = _resolver_senha(dvr_id, row["senha_principal"], cfg)

    _encerrar_fontes_do_dvr(dvr_id)

    tmpdir = tempfile.mkdtemp(prefix="hermes_print_")
    stamp  = datetime.now().strftime("%Y%m%d_%H%M%S")

    def _capturar(canal):
        destino = os.path.join(tmpdir, "cam{}.jpg".format(canal))
        motivo  = "falha"
        for url in _rtsp_urls_main(tipo, row["ip"], int(row["rtsp_port"] or 554),
                                   usuario, senha, canal):
            ok, motivo = _capturar_frame_nativo(ffmpeg_bin, url, destino)
            if ok:
                return canal, destino, "ok"
        return canal, None, motivo

    try:
        with ThreadPoolExecutor(max_workers=_PRINT_WORKERS) as pool:
            resultados = list(pool.map(_capturar, range(1, total_canais + 1)))

        capturas = {c: (arq, motivo) for c, arq, motivo in resultados}
        ok_canais = [c for c, (arq, _) in capturas.items() if arq]
        falhas    = [{"canal": c, "motivo": m} for c, (arq, m) in sorted(capturas.items())
                     if not arq]

        if not ok_canais:
            return jsonify({"ok": False, "error": "nenhum_canal",
                            "codigo": codigo, "total_canais": total_canais,
                            "salvos": [], "falhas": falhas}), 502

        # Um unico arquivo no historico -- o mosaico, na grade do player
        conteudo, dimensoes = _montar_mosaico_print(capturas, total_canais)

        pasta = os.path.join(IMAGE_BANK_DIR, "print_antigo", codigo)
        os.makedirs(pasta, exist_ok=True)
        nome_arquivo = "mosaico_{}.jpg".format(stamp)
        caminho_abs  = os.path.join(pasta, nome_arquivo)
        caminho_rel  = os.path.join("print_antigo", codigo, nome_arquivo)

        with open(caminho_abs, "wb") as f:
            f.write(conteudo)

        try:
            salvar_imagem_indexada(
                db, row["id"], codigo, "print_antigo", "captura_manual_admin",
                caminho_rel, nome_arquivo, principal=1,
                criado_por_user_id=getattr(current_user, "id", None),
                observacao="print ao vivo {}/{} canais (mainstream nativo)".format(
                    len(ok_canais), total_canais),
            )
            desativar_imagens_excedentes(db, codigo, "print_antigo")
            db.commit()
        except Exception:
            db.rollback()
            if os.path.exists(caminho_abs):
                try:
                    os.remove(caminho_abs)
                except OSError:
                    pass
            raise
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    logger.info("print: dvr=%s codigo=%s mosaico %sx%s %.0f KB canais=%d/%d falhas=%s",
                dvr_id, codigo, dimensoes[0], dimensoes[1], len(conteudo) / 1024,
                len(ok_canais), total_canais,
                [f["canal"] for f in falhas] or "-")

    return jsonify({"ok": True, "codigo": codigo,
                    "total_canais": total_canais,
                    "salvos": ok_canais, "falhas": falhas,
                    "arquivo": nome_arquivo,
                    "dimensoes": "{}x{}".format(dimensoes[0], dimensoes[1])})


# ── PTZ (speed dome IP) ───────────────────────────────────────────────────────
# Endpoints ISAPI capturados ao vivo no DS-2DE4225IW-DE (fw V5.6.18, porta 8080):
#
#   (o "1" abaixo e o CANAL -- cada celula do mosaico controla o seu)
#   PUT /ISAPI/PTZCtrl/channels/<canal>/continuous
#       <PTZData><pan>-100..100</pan><tilt>-100..100</tilt><zoom>-100..100</zoom></PTZData>
#       Move ate receber outro PUT com 0/0/0 (parar). Se o browser sumir no meio,
#       a camera NAO para -- por isso o padrao aqui e "momentary".
#
#   PUT /ISAPI/PTZCtrl/channels/1/momentary
#       <PTZData><pan>..</pan><tilt>..</tilt><zoom>..</zoom>
#                <Momentary><duration>ms</duration></Momentary></PTZData>
#       Move e para sozinha ao fim de <duration>. O player repete enquanto o
#       botao esta pressionado -- watchdog natural.
#
#   GET /ISAPI/PTZCtrl/channels/1/status       -> AbsoluteHigh (elevation/azimuth/zoom)
#   GET /ISAPI/PTZCtrl/channels/1/capabilities -> faixas continuas -100..100
#
# Auth: Digest (fallback Basic em firmwares antigos), mesmo usuario/senha do
# cadastro. Familia ISAPI apenas (hikvision/jfl).

from dvr_core.config import PORTA_HTTP_PADRAO as _PTZ_PORTA_HTTP   # se o cadastro nao diz
_PTZ_TIMEOUT_S   = 6
_PTZ_DUR_MIN_MS  = 100
_PTZ_DUR_MAX_MS  = 2000
_PTZ_TIPOS_OK    = _marcas.de_familia("isapi")

# Iris e foco NAO ficam em /PTZCtrl -- sao endpoints de entrada de video e
# NAO tem "momentary": andam ate receber um 0. Confirmado ao vivo no
# DS-7204HGHI-K1/CVBS V4.70.170 (HTTP 200 nos dois).
_LENTE_ENDPOINT  = {"iris": ("iris",  "IrisData",  "iris"),
                    "foco": ("focus", "FocusData", "focus")}


def _ptz_xml(pan, tilt, zoom, duracao_ms=0):
    """Monta o corpo <PTZData>. duracao_ms > 0 -> momentary (auto-stop)."""
    corpo = ("<pan>{}</pan><tilt>{}</tilt><zoom>{}</zoom>"
             .format(int(pan), int(tilt), int(zoom)))
    if duracao_ms > 0:
        corpo += "<Momentary><duration>{}</duration></Momentary>".format(int(duracao_ms))
    return ('<?xml version="1.0" encoding="UTF-8"?><PTZData>' + corpo + "</PTZData>")


def _lente_xml(raiz, campo, valor):
    """<IrisData><iris>N</iris></IrisData> / <FocusData><focus>N</focus></FocusData>"""
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            "<{r}><{c}>{v}</{c}></{r}>".format(r=raiz, c=campo, v=int(valor)))


def _isapi_put(ip, porta, usuario, senha, caminho, xml):
    """PUT ISAPI num caminho qualquer, Digest com fallback Basic. (ok, detalhe)"""
    import requests
    from requests.auth import HTTPDigestAuth, HTTPBasicAuth

    url = "http://{}:{}{}".format(ip, porta, caminho)
    cab = {"Content-Type": "application/xml"}
    ultimo = ""
    for auth in (HTTPDigestAuth(usuario, senha), HTTPBasicAuth(usuario, senha)):
        try:
            r = requests.put(url, data=xml.encode("utf-8"), headers=cab,
                             auth=auth, timeout=_PTZ_TIMEOUT_S)
            if r.status_code == 200:
                return True, ""
            ultimo = "HTTP {}".format(r.status_code)
            if r.status_code not in (401, 403):
                break
        except Exception as e:
            ultimo = type(e).__name__
    return False, ultimo


def _ptz_put(ip, porta, usuario, senha, canal, endpoint, xml):
    """Movimento PTZ do canal (continuous / momentary)."""
    return _isapi_put(ip, porta, usuario, senha,
                      "/ISAPI/PTZCtrl/channels/{}/{}".format(int(canal), endpoint), xml)


def _lente_put(ip, porta, usuario, senha, canal, endpoint, xml):
    """Iris / foco do canal -- outro ramo da ISAPI, fora do /PTZCtrl."""
    return _isapi_put(ip, porta, usuario, senha,
                      "/ISAPI/System/Video/inputs/channels/{}/{}".format(int(canal), endpoint), xml)


def _ptz_carregar_dvr(dvr_id):
    """
    Row do equipamento + validacao de que ele aceita PTZ. (row, erro, http)

    O controle vale para TODA a familia ISAPI (hikvision/jfl), nao so para
    `speed_dome`: em canal de DVR ele serve para ajustar lente de camera fixa
    e para mover dome ANALOGICA ligada ao canal (o DVR repassa por UTC/RS-485).
    `tipo_equipamento` continua sendo usado so na logica de HD.
    """
    db  = get_db()
    row = db.execute(
        "SELECT d.id, d.ip, d.usuario_login, d.senha_principal,"
        " d.canais, d.canais_detectados,"
        " d.tipo_stream, d.tipo_stream_detectado,"
        " COALESCE(d.tipo_equipamento, 'dvr') AS tipo_equipamento,"
        f" COALESCE(d.http_port, {int(_PTZ_PORTA_HTTP)}) AS http_port"
        " FROM dvrs d WHERE d.id = ? AND d.ativo = 1",
        (dvr_id,),
    ).fetchone()
    if not row:
        return None, "dvr_nao_encontrado", 404
    tipo = (row["tipo_stream_detectado"] or row["tipo_stream"] or "").lower()
    if tipo not in _PTZ_TIPOS_OK:
        return None, "familia_sem_isapi", 400
    return row, None, 200


def _ptz_canal(row, valor):
    """Canal pedido, limitado a 1..total de canais do equipamento."""
    try:
        total = int(row["canais_detectados"] or row["canais"] or 1)
    except (ValueError, TypeError):
        total = 1
    try:
        canal = int(valor or 1)
    except (ValueError, TypeError):
        canal = 1
    return max(1, min(canal, max(1, total)))


@bp.route("/ptz/<int:dvr_id>", methods=["POST"])
@csrf.exempt
@login_required
@limiter.limit("300 per minute")
def stream_ptz(dvr_id):
    """
    Move o canal PTZ. Corpo JSON:
      {"canal": 1..N, "pan": -100..100, "tilt": -100..100, "zoom": -100..100,
       "duracao_ms": 0..2000}
    duracao_ms > 0  -> momentary (a camera para sozinha; usado pelo player)
    duracao_ms == 0 -> continuous (move ate um /ptz/<id>/stop)
    """
    row, erro, code = _ptz_carregar_dvr(dvr_id)
    if erro:
        return jsonify({"ok": False, "error": erro}), code

    dados = request.get_json(silent=True) or {}

    def _clamp(v):
        try:
            return max(-100, min(100, int(v)))
        except (TypeError, ValueError):
            return 0

    pan   = _clamp(dados.get("pan", 0))
    tilt  = _clamp(dados.get("tilt", 0))
    zoom  = _clamp(dados.get("zoom", 0))
    canal = _ptz_canal(row, dados.get("canal", request.args.get("canal", 1)))

    try:
        dur = int(dados.get("duracao_ms", 0) or 0)
    except (TypeError, ValueError):
        dur = 0
    if dur:
        dur = max(_PTZ_DUR_MIN_MS, min(_PTZ_DUR_MAX_MS, dur))

    # Movimento nulo com duracao: nada a fazer (evita PUT inutil na camera)
    if dur and pan == 0 and tilt == 0 and zoom == 0:
        return jsonify({"ok": True, "noop": True})

    cfg     = obter_config()
    usuario = row["usuario_login"] or cfg.get("global_user", "admin")
    senha   = _resolver_senha(dvr_id, row["senha_principal"], cfg)

    endpoint = "momentary" if dur else "continuous"
    ok, det  = _ptz_put(row["ip"], int(row["http_port"] or _PTZ_PORTA_HTTP), usuario, senha, canal,
                        endpoint, _ptz_xml(pan, tilt, zoom, dur))
    if not ok:
        logger.warning("ptz: dvr=%s canal=%s %s falhou (%s) pan=%s tilt=%s zoom=%s",
                       dvr_id, canal, endpoint, det, pan, tilt, zoom)
        return jsonify({"ok": False, "error": "ptz_falhou", "detalhe": det}), 502

    logger.debug("ptz: dvr=%s canal=%s %s pan=%s tilt=%s zoom=%s dur=%s",
                 dvr_id, canal, endpoint, pan, tilt, zoom, dur)
    return jsonify({"ok": True, "modo": endpoint, "canal": canal})


@bp.route("/ptz/<int:dvr_id>/lente", methods=["POST"])
@csrf.exempt
@login_required
@limiter.limit("300 per minute")
def stream_ptz_lente(dvr_id):
    """
    Iris / foco do canal. Corpo JSON:
      {"canal": 1..N, "tipo": "iris"|"foco", "valor": -100..100}

    Diferente do pan/tilt/zoom, NAO existe momentary aqui: o movimento segue
    ate receber valor 0. O player manda o 0 ao soltar o botao e tambem quando
    a aba perde o foco ou fecha.
    """
    row, erro, code = _ptz_carregar_dvr(dvr_id)
    if erro:
        return jsonify({"ok": False, "error": erro}), code

    dados = request.get_json(silent=True) or {}
    tipo  = str(dados.get("tipo", "")).strip().lower()
    if tipo not in _LENTE_ENDPOINT:
        return jsonify({"ok": False, "error": "tipo_invalido"}), 400

    canal = _ptz_canal(row, dados.get("canal", request.args.get("canal", 1)))
    try:
        valor = max(-100, min(100, int(dados.get("valor", 0))))
    except (TypeError, ValueError):
        valor = 0

    endpoint, raiz, campo = _LENTE_ENDPOINT[tipo]

    cfg     = obter_config()
    usuario = row["usuario_login"] or cfg.get("global_user", "admin")
    senha   = _resolver_senha(dvr_id, row["senha_principal"], cfg)

    ok, det = _lente_put(row["ip"], int(row["http_port"] or _PTZ_PORTA_HTTP), usuario, senha, canal,
                         endpoint, _lente_xml(raiz, campo, valor))
    if not ok:
        logger.warning("ptz: dvr=%s canal=%s %s=%s falhou (%s)",
                       dvr_id, canal, tipo, valor, det)
        return jsonify({"ok": False, "error": "lente_falhou", "detalhe": det}), 502

    logger.debug("ptz: dvr=%s canal=%s %s=%s", dvr_id, canal, tipo, valor)
    return jsonify({"ok": True, "canal": canal, "tipo": tipo, "valor": valor})


@bp.route("/ptz/<int:dvr_id>/stop", methods=["POST"])
@csrf.exempt
@login_required
@limiter.limit("300 per minute")
def stream_ptz_stop(dvr_id):
    """Para qualquer movimento continuo em curso no canal (continuous 0/0/0)."""
    row, erro, code = _ptz_carregar_dvr(dvr_id)
    if erro:
        return jsonify({"ok": False, "error": erro}), code

    dados = request.get_json(silent=True) or {}
    canal = _ptz_canal(row, dados.get("canal", request.args.get("canal", 1)))

    cfg     = obter_config()
    usuario = row["usuario_login"] or cfg.get("global_user", "admin")
    senha   = _resolver_senha(dvr_id, row["senha_principal"], cfg)

    ok, det = _ptz_put(row["ip"], int(row["http_port"] or _PTZ_PORTA_HTTP), usuario, senha, canal,
                       "continuous", _ptz_xml(0, 0, 0))
    if not ok:
        return jsonify({"ok": False, "error": "ptz_falhou", "detalhe": det}), 502
    return jsonify({"ok": True, "canal": canal})
