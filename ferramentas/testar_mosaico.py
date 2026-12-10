# -*- coding: utf-8 -*-
"""
testar_mosaico.py -- bancada de testes para achar a melhor configuracao de
mosaico do bot (tamanho de celula x modo de encaixe x qualidade JPEG).

NAO faz parte do painel. Roda a parte, nao altera nada em producao.

O ponto: hoje o bot usa celula 480x360 com achatamento (scale=480:360 no ffmpeg
+ img.resize() no mosaico). Este script captura os canais UMA VEZ e gera o
mosaico em varias configuracoes a partir da mesma fonte, para comparar.

PIXEL ANAMORFICO -- leia antes de interpretar os numeros:
  DVR Hikvision em "1080p Lite" entrega 960x1080 com SAR 2:1. O AR ARMAZENADO
  e 0,889 mas o AR de EXIBICAO e 16:9. Quem ignora o SAR conclui que esticar
  para 960x540 "distorce 33%", quando na verdade esticar e o que DESANAMORFOSEIA
  a imagem e a deixa correta.

  Por isso a captura normaliza o SAR por padrao (scale=iw*sar:ih), levando tudo
  a pixel quadrado antes de comparar. Assim a coluna de distorcao diz a verdade
  e contain/cover passam a operar na geometria real. Use --sem-sar para ver o
  comportamento antigo, que ignora o SAR.

Uso:
  python testar_mosaico.py --codigo 2034                    # uma unidade
  python testar_mosaico.py --codigo 2034,403,14,420         # varias de uma vez
  python testar_mosaico.py --codigo 2034 --reusar           # sem tocar no DVR
  python testar_mosaico.py --pasta C:\\frames                # imagens ja salvas
  python testar_mosaico.py --sintetico 16                   # sem DVR

TETO DO TELEGRAM -- o outro fator que decide:
  O Telegram reduz fotos no servidor. Se o mosaico e mais largo que o teto, a
  largura que CHEGA por canal e teto/colunas, nao importa a celula escolhida.
  Passar disso so engorda o upload. A coluna status marca "desperdicio".

  O ponto doce e a celula que faz cols*largura == teto exatamente. Com teto 2560
  e grade 4x4 isso da 640x360 -- e razao inteira, sem reamostragem torta.

  O teto exato NAO esta na documentacao da Bot API. Confira o seu: envie um
  mosaico grande pelo bot, salve a imagem recebida e veja a dimensao. Ajuste com
  --telegram-cap (0 desliga a simulacao).

Opcoes principais:
  --celulas     480x360,640x360,854x480,960x540,1280x720
  --fit         stretch (padrao)             contain e cover tambem aceitos
  --qualidades  65,75,85,92                  qualidade JPEG
  --subsampling 0,2                          0 = 4:4:4, 2 = 4:2:0 (padrao Pillow)
  --sem-sar                                  ignora o SAR (mede o AR armazenado)
  --telegram-cap 2560                        lado maior entregue apos a reducao

Saida: testar/mosaico/<codigo>/ com JPEGs, recortes 1:1 e comparativo.html,
mais um index.html com todas as unidades testadas.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time
import urllib.parse
from io import BytesIO

try:
    from PIL import Image, ImageDraw
except ImportError:
    sys.exit("Pillow nao instalado. Rode: pip install pillow")

BASE_DIR   = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raiz da cftv_app (script em ferramentas/)
sys.path.insert(0, BASE_DIR)   # dvr_tools / mosaico_comum ficam na raiz
SAIDA_DIR  = os.path.join(BASE_DIR, "testar", "mosaico")
FONTE_DIR  = os.path.join(SAIDA_DIR, "_fonte")
JSON_PATH  = os.path.join(BASE_DIR, "saida_bot.json")

# sendPhoto do Telegram: largura + altura <= 10000 e arquivo <= 10 MB
TELEGRAM_SOMA_MAX = 10000
TELEGRAM_BYTES_MAX = 10 * 1024 * 1024


# ---------------------------------------------------------------------------
# Ambiente
# ---------------------------------------------------------------------------

def carregar_env():
    """Le o .env da raiz sem depender de python-dotenv."""
    caminho = os.path.join(BASE_DIR, ".env")
    if not os.path.isfile(caminho):
        return
    with open(caminho, "r", encoding="utf-8", errors="replace") as f:
        for linha in f:
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            k, v = linha.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def ffmpeg_bin():
    return os.getenv("FFMPEG_BIN", "ffmpeg")


# ---------------------------------------------------------------------------
# Captura -- resolucao NATIVA, sem filtro de escala
# ---------------------------------------------------------------------------

def escapar_rtsp(valor):
    return urllib.parse.quote(str(valor), safe="@")


def urls_do_canal(dvr, canal, usuario, senha):
    """Mainstream primeiro, substream como reserva. Mesma logica do bot.py."""
    ip = dvr["ip"]
    port = dvr.get("rtsp_port", 554)
    u, p = escapar_rtsp(usuario), escapar_rtsp(senha)
    tipo = (dvr.get("tipo_stream_detectado") or dvr.get("tipo_stream") or "").lower()
    from dvr_core import marcas
    tipo = marcas.perfil_rtsp(tipo)

    if tipo == "hikvision":
        return [f"rtsp://{u}:{p}@{ip}:{port}/Streaming/Channels/{canal*100+1}",
                f"rtsp://{u}:{p}@{ip}:{port}/Streaming/Channels/{canal*100+2}"]
    if tipo in ("intelbras", "jfl"):
        return [f"rtsp://{u}:{p}@{ip}:{port}/cam/realmonitor?channel={canal}&subtype=0",
                f"rtsp://{u}:{p}@{ip}:{port}/h264/ch{canal}/main/av_stream",
                f"rtsp://{u}:{p}@{ip}:{port}/cam/realmonitor?channel={canal}&subtype=1"]
    return [f"rtsp://{u}:{p}@{ip}:{port}/Streaming/Channels/{canal*100+1}",
            f"rtsp://{u}:{p}@{ip}:{port}/cam/realmonitor?channel={canal}&subtype=0"]


def ffprobe_bin():
    fb = ffmpeg_bin()
    cand = os.path.join(os.path.dirname(fb), "ffprobe.exe" if os.name == "nt" else "ffprobe")
    return cand if os.path.isfile(cand) else "ffprobe"


def sondar_stream(url, timeout_s=12):
    """
    Le width/height/SAR/DAR do stream. Sem isso nao da para saber que um
    960x1080 e na verdade 16:9 anamorfico.
    """
    cmd = [ffprobe_bin(), "-v", "error", "-rtsp_transport", "tcp",
           "-select_streams", "v:0", "-show_entries",
           "stream=width,height,sample_aspect_ratio,display_aspect_ratio",
           "-of", "default=nw=1", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except Exception:
        return {}
    info = {}
    for linha in (r.stdout or "").splitlines():
        if "=" in linha:
            k, v = linha.split("=", 1)
            info[k.strip()] = v.strip()
    return info


def sar_fator(info):
    """SAR como float. 'N/A', '0:1' ou ausente -> 1.0 (pixel quadrado)."""
    sar = (info.get("sample_aspect_ratio") or "").strip()
    if ":" not in sar:
        return 1.0
    try:
        num, den = (int(x) for x in sar.split(":"))
    except ValueError:
        return 1.0
    if num <= 0 or den <= 0:
        return 1.0
    return num / den


def capturar_nativo(url, destino, timeout_s=15, normalizar_sar=True):
    """
    1 frame em resolucao nativa.

    normalizar_sar -> aplica scale=iw*sar:ih, que converte pixel anamorfico em
    pixel quadrado (960x1080 SAR 2:1 vira 1920x1080). E o unico jeito de as
    comparacoes seguintes usarem a geometria que o operador realmente ve.
    """
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error",
           "-rtsp_transport", "tcp", "-i", url]
    if normalizar_sar:
        cmd += ["-vf", "scale=iw*sar:ih,setsar=1"]
    cmd += ["-frames:v", "1", "-q:v", "2", "-y", destino]
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0 and os.path.isfile(destino) and os.path.getsize(destino) > 0


def montar_fila_senhas(dvr, globais):
    fila = []
    for s in [dvr.get("ultima_senha_valida"), dvr.get("senha_principal"),
              *(dvr.get("senhas_fallback") or []), *globais]:
        s = str(s or "").strip()
        if s and s not in fila:
            fila.append(s)
    return fila


def carregar_json_dvrs():
    # 2.3b: DVRs do banco (ou saida_bot.json 1.7 com senhas decifradas)
    import dvr_tools as _dt
    cfg = _dt._carregar_config()
    if not cfg:
        sys.exit(f"Sem dados de DVR (banco e {JSON_PATH} indisponiveis).")
    return cfg


def achar_dvr(dados, codigo):
    for chave, d in dados.get("dvrs", {}).items():
        if str(d.get("codigo_original") or chave).strip().upper() == codigo.strip().upper():
            return d
    return None


def capturar_do_dvr(codigo, fonte_dir, dados=None, normalizar_sar=True):
    dados = dados or carregar_json_dvrs()
    alvo = achar_dvr(dados, codigo)
    if not alvo:
        print(f"  ! codigo '{codigo}' nao existe no saida_bot.json -- pulando")
        return [], []

    usuario = alvo.get("usuario_login") or dados.get("global_user", "admin")
    senhas = montar_fila_senhas(alvo, dados.get("global_passwords") or [])
    canais = int(alvo.get("canais_detectados") or alvo.get("canais") or 1)

    print(f"DVR {codigo} | {alvo.get('ip')} | {alvo.get('modelo','?')} | {canais} canais")
    print("Capturando" + (" (normalizando SAR -> pixel quadrado)" if normalizar_sar
                          else " (SAR ignorado -- AR armazenado)") + "...")

    os.makedirs(fonte_dir, exist_ok=True)
    arquivos, notas = [], []
    for canal in range(1, canais + 1):
        destino = os.path.join(fonte_dir, f"canal{canal:02d}.jpg")
        url_ok = None
        for senha in senhas:
            for url in urls_do_canal(alvo, canal, usuario, senha):
                if capturar_nativo(url, destino, normalizar_sar=normalizar_sar):
                    url_ok = url
                    break
            if url_ok:
                break

        if not url_ok:
            print(f"  canal {canal:2}  FALHOU")
            arquivos.append(None)
            notas.append(f"canal {canal}: falhou")
            continue

        info = sondar_stream(url_ok)
        sar = sar_fator(info)
        with Image.open(destino) as im:
            saida = f"{im.width}x{im.height}"
        origem = f"{info.get('width','?')}x{info.get('height','?')}"
        if abs(sar - 1.0) > 0.01:
            nota = (f"{origem} SAR {info.get('sample_aspect_ratio')} "
                    f"(DAR {info.get('display_aspect_ratio','?')}) -> {saida}")
            print(f"  canal {canal:2}  {nota}   [anamorfico]")
        else:
            nota = f"{origem} SAR 1:1 -> {saida}"
            print(f"  canal {canal:2}  {saida}")
        arquivos.append(destino)
        notas.append(nota)
    return arquivos, notas


def carregar_da_pasta(pasta):
    exts = (".jpg", ".jpeg", ".png", ".bmp")
    arquivos = sorted(os.path.join(pasta, f) for f in os.listdir(pasta)
                      if f.lower().endswith(exts))
    if not arquivos:
        sys.exit(f"Nenhuma imagem em {pasta}")
    print(f"{len(arquivos)} imagem(ns) de {pasta}")
    for a in arquivos:
        with Image.open(a) as im:
            print(f"  {os.path.basename(a):24} {im.width}x{im.height}")
    return arquivos


def gerar_sinteticos(n, fonte_dir=None):
    """
    Mistura proposital de resolucoes -- o cenario real da operacao. Inclui o
    960x1080 anamorfico do Hikvision 1080p Lite ja desanamorfoseado para
    1920x1080, que e o que a captura com SAR normalizado entrega.
    """
    FONTE = fonte_dir or FONTE_DIR
    os.makedirs(FONTE, exist_ok=True)
    perfis = [(1920, 1080), (1280, 720), (854, 480), (704, 576)]
    arquivos = []
    print(f"Gerando {n} canais sinteticos (resolucoes misturadas)...")
    for i in range(n):
        w, h = perfis[i % len(perfis)]
        img = Image.new("RGB", (w, h), (18, 22, 30))
        d = ImageDraw.Draw(img)
        # circulo: se sair oval no mosaico, houve distorcao
        r = min(w, h) // 3
        d.ellipse([w//2 - r, h//2 - r, w//2 + r, h//2 + r], outline=(90, 200, 255), width=max(2, h//120))
        # grade fina: mede perda de nitidez por qualidade JPEG
        passo = max(6, h // 45)
        for x in range(0, w, passo):
            d.line([(x, 0), (x, h)], fill=(70, 70, 80))
        # texto tipo OSD: e o que precisa continuar legivel
        d.rectangle([8, 8, 8 + w//2, 8 + h//9], fill=(0, 0, 0))
        d.text((16, 16), f"CAM {i+1:02d}  {w}x{h}  2026-07-30 14:32:07", fill=(255, 255, 255))
        destino = os.path.join(FONTE, f"canal{i+1:02d}.jpg")
        img.save(destino, "JPEG", quality=98)
        arquivos.append(destino)
        print(f"  canal {i+1:2}  {w}x{h}")
    return arquivos, [f"sintetico {w}x{h}" for w, h in
                      (perfis[i % len(perfis)] for i in range(n))]


# ---------------------------------------------------------------------------
# Montagem do mosaico
# ---------------------------------------------------------------------------

def obter_grade_mosaico(n):
    """Identica a do bot.py -- comparacao so vale com a mesma grade."""
    if n <= 1:
        return 1, 1
    if n <= 4:
        return 2, 2
    if n <= 9:
        return 3, 3
    if n <= 16:
        return 4, 4
    cols = math.ceil(math.sqrt(n))
    return cols, math.ceil(n / cols)


def encaixar(img, largura, altura, modo):
    """
    stretch -- o comportamento atual: forca a celula, distorce se o ratio diferir
    contain -- reduz ate caber, sobra barra preta, nao distorce
    cover   -- amplia ate cobrir e corta o excedente, nao distorce, preenche tudo
    """
    if modo == "stretch":
        return img.resize((largura, altura), Image.LANCZOS)

    escala = (min if modo == "contain" else max)(largura / img.width, altura / img.height)
    nw, nh = max(1, round(img.width * escala)), max(1, round(img.height * escala))
    redim = img.resize((nw, nh), Image.LANCZOS)

    if modo == "cover":
        esq, topo = (nw - largura) // 2, (nh - altura) // 2
        return redim.crop((esq, topo, esq + largura, topo + altura))

    tile = Image.new("RGB", (largura, altura), (0, 0, 0))
    tile.paste(redim, ((largura - nw) // 2, (altura - nh) // 2))
    return tile


def montar(imagens, celula, modo, qualidade, subsampling):
    cw, ch = celula
    n = len(imagens)
    cols, rows = obter_grade_mosaico(n)
    mosaico = Image.new("RGB", (cols * cw, rows * ch), (0, 0, 0))
    for i, img in enumerate(imagens):
        mosaico.paste(encaixar(img, cw, ch, modo), ((i % cols) * cw, (i // cols) * ch))
    buf = BytesIO()
    mosaico.save(buf, "JPEG", quality=qualidade, subsampling=subsampling, optimize=True)
    return mosaico, buf.getvalue()


def distorcao_media(imagens, celula):
    """% medio de deformacao do ratio se a celula for forcada (modo stretch)."""
    cw, ch = celula
    ar_cel = cw / ch
    desvios = [abs(im.width / im.height - ar_cel) / ar_cel * 100 for im in imagens]
    return sum(desvios) / len(desvios) if desvios else 0.0


def celula_entregue(tam_mosaico, celula, cols, cap):
    """
    O Telegram reduz fotos no servidor. Se o mosaico e mais largo que `cap`, ele
    encolhe -- e a largura QUE CHEGA por canal passa a ser cap/cols,
    independente do tamanho da celula que voce escolheu.

    Consequencia: acima de um certo ponto, celula maior nao entrega nada no
    Telegram, so engorda o arquivo (ainda vale para o que e gravado no painel).

    cap <= 0 desliga a simulacao. O valor exato nao esta na documentacao da Bot
    API -- confira o seu enviando um mosaico e olhando a dimensao recebida.
    """
    cw, ch = celula
    w, h = tam_mosaico
    if cap <= 0 or max(w, h) <= cap:
        return cw, ch, False
    fator = cap / max(w, h)
    return int(w * fator) // cols, int(ch * fator), True


def recorte_um_para_um(mosaico, celula, lado=280):
    """
    Recorte 1:1 do centro da primeira celula. E aqui que da para julgar
    qualidade JPEG de verdade -- no mosaico inteiro reduzido tudo parece igual.
    """
    cw, ch = celula
    cx, cy = min(cw, mosaico.width) // 2, min(ch, mosaico.height) // 2
    meio = lado // 2
    esq = max(0, min(cx - meio, mosaico.width - lado))
    topo = max(0, min(cy - meio, mosaico.height - lado))
    lado_w = min(lado, mosaico.width)
    lado_h = min(lado, mosaico.height)
    return mosaico.crop((esq, topo, esq + lado_w, topo + lado_h))


# ---------------------------------------------------------------------------
# Relatorio
# ---------------------------------------------------------------------------

def escrever_html(resultados, destino, n_canais, fontes_info):
    linhas = []
    for r in resultados:
        alerta = ""
        if r["soma"] > TELEGRAM_SOMA_MAX:
            alerta = "<span class='ruim'>recusado pelo Telegram (w+h &gt; 10000)</span>"
        elif r["bytes"] > TELEGRAM_BYTES_MAX:
            alerta = "<span class='ruim'>acima de 10 MB</span>"
        elif r["distorcao"] > 15:
            alerta = f"<span class='aviso'>distor&ccedil;&atilde;o {r['distorcao']:.0f}%</span>"
        else:
            alerta = "<span class='bom'>ok</span>"
        linhas.append(f"""
    <div class="cartao">
      <h3>{r['nome']}</h3>
      <div class="meta">
        c&eacute;lula {r['celula'][0]}x{r['celula'][1]} &middot; {r['modo']} &middot;
        q{r['qualidade']} &middot; {'4:4:4' if r['subsampling'] == 0 else '4:2:0'}
      </div>
      <div class="meta">
        mosaico {r['w']}x{r['h']} &middot; <b>{r['kb']:.0f} KB</b> &middot; {alerta}
      </div>
      <a href="{r['arquivo']}" target="_blank"><img src="{r['arquivo']}" alt="mosaico"></a>
      <div class="rot">recorte 1:1 (zoom real)</div>
      <a href="{r['recorte']}" target="_blank"><img class="crop" src="{r['recorte']}" alt="recorte"></a>
    </div>""")

    html = f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<title>Comparativo de mosaico - Hermes</title><style>
body{{font-family:system-ui,Segoe UI,sans-serif;background:#0f1420;color:#dbe3ef;margin:0;padding:24px}}
h1{{font-size:19px;font-weight:600;margin:0 0 4px}}
.sub{{color:#8b9ab0;font-size:13px;margin-bottom:20px;line-height:1.6}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:16px}}
.cartao{{background:#161d2c;border:1px solid #243044;border-radius:10px;padding:12px}}
h3{{font-size:13px;margin:0 0 6px;font-family:ui-monospace,Consolas,monospace;color:#9ecbff;font-weight:600}}
.meta{{font-size:11px;color:#8b9ab0;margin-bottom:6px;font-family:ui-monospace,Consolas,monospace}}
img{{width:100%;display:block;border-radius:6px;background:#000}}
img.crop{{width:auto;max-width:100%;image-rendering:pixelated}}
.rot{{font-size:10px;color:#66748c;margin:8px 0 4px;text-transform:uppercase;letter-spacing:.05em}}
.bom{{color:#4ade80}}.aviso{{color:#fbbf24}}.ruim{{color:#f87171}}
</style></head><body>
<h1>Comparativo de mosaico &mdash; {n_canais} canais</h1>
<div class="sub">
Fontes: {fontes_info}<br>
Clique numa imagem para abrir em tamanho real. O <b>recorte 1:1</b> &eacute; onde
se julga a qualidade JPEG &mdash; no mosaico reduzido tudo parece bom.<br>
<b>stretch</b> = comportamento atual (for&ccedil;a a c&eacute;lula, distorce) &middot;
<b>contain</b> = barras pretas, sem distor&ccedil;&atilde;o &middot;
<b>cover</b> = preenche cortando as bordas, sem distor&ccedil;&atilde;o
</div>
<div class="grid">{''.join(linhas)}</div>
</body></html>"""
    with open(destino, "w", encoding="utf-8") as f:
        f.write(html)


# ---------------------------------------------------------------------------

def par_wh(txt):
    w, h = txt.lower().split("x")
    return int(w), int(h)


def rodar_unidade(rotulo, arquivos, notas, saida, celulas, modos, quals, subs, cap):
    """Gera todas as combinacoes de uma unidade. Devolve a lista de resultados."""
    imagens, resolucoes = [], []
    for a in arquivos:
        if not a or not os.path.isfile(a):
            im = Image.new("RGB", (640, 480), (20, 20, 20))
            ImageDraw.Draw(im).text((20, 20), "SEM IMAGEM", fill=(255, 255, 255))
        else:
            with Image.open(a) as src:
                im = src.convert("RGB")
        imagens.append(im)
        resolucoes.append(f"{im.width}x{im.height}")
    if not imagens:
        print("  ! nenhuma imagem de origem -- pulando")
        return []

    os.makedirs(saida, exist_ok=True)
    n = len(imagens)
    cols, rows = obter_grade_mosaico(n)
    distintas = sorted(set(resolucoes))
    print(f"\n{rotulo}: {n} canais | grade {cols}x{rows} | apos SAR: {', '.join(distintas)}")
    if len(distintas) > 1:
        print("  (resolucoes misturadas)")

    cab = f"{'configuracao':34} {'mosaico':12} {'KB':>7} {'w+h':>6} {'distorcao':>10}  status"
    print(cab)
    print("-" * len(cab))

    resultados = []
    for celula in celulas:
        dist = distorcao_media(imagens, celula)
        for modo in modos:
            for q in quals:
                for sub in subs:
                    mosaico, dados = montar(imagens, celula, modo, q, sub)
                    nome = f"{celula[0]}x{celula[1]}_{modo}_q{q}_s{sub}"
                    arq = f"mosaico_{nome}.jpg"
                    rec = f"recorte_{nome}.png"
                    with open(os.path.join(saida, arq), "wb") as f:
                        f.write(dados)
                    recorte_um_para_um(mosaico, celula).save(os.path.join(saida, rec), "PNG")

                    soma = mosaico.width + mosaico.height
                    kb = len(dados) / 1024
                    d = dist if modo == "stretch" else 0.0
                    ent_cw, _, cortado = celula_entregue(mosaico.size, celula, cols, cap)
                    if soma > TELEGRAM_SOMA_MAX:
                        status = "RECUSADO Telegram"
                    elif len(dados) > TELEGRAM_BYTES_MAX:
                        status = "acima de 10 MB"
                    elif d > 15:
                        status = "distorce"
                    elif cortado:
                        status = f"desperdicio (entrega {ent_cw}px/canal)"
                    else:
                        status = "ok"
                    print(f"{nome:34} {mosaico.width}x{mosaico.height:<7} "
                          f"{kb:7.0f} {soma:6} {d:9.1f}%  {status}")
                    resultados.append({
                        "unidade": rotulo, "nome": nome, "celula": celula, "modo": modo,
                        "qualidade": q, "subsampling": sub, "w": mosaico.width,
                        "h": mosaico.height, "kb": kb, "bytes": len(dados), "soma": soma,
                        "distorcao": d, "arquivo": arq, "recorte": rec,
                        "entregue_cw": ent_cw, "desperdicio": cortado,
                    })

    if cap > 0:
        ideal = cap // cols
        print(f"  ponto doce para grade {cols}x{rows} e teto {cap}: "
              f"celula {ideal}x{round(ideal*9/16)} "
              f"(cols*largura == teto, sem desperdicio nem reamostragem torta)")

    info = f"{n} canais &middot; grade {cols}x{rows} &middot; {', '.join(distintas)}"
    if notas:
        info += "<br>" + " &middot; ".join(notas[:8]) + (" ..." if len(notas) > 8 else "")
    escrever_html(resultados, os.path.join(saida, "comparativo.html"), n, info)
    return resultados


def escrever_index(por_unidade, destino):
    blocos = []
    for rotulo, res in por_unidade.items():
        if not res:
            continue
        val = [r for r in res if r["soma"] <= TELEGRAM_SOMA_MAX
               and r["bytes"] <= TELEGRAM_BYTES_MAX]
        leve = min(val, key=lambda r: r["kb"]) if val else None
        blocos.append(f"""
    <div class="cartao">
      <h3><a href="{rotulo}/comparativo.html">unidade {rotulo}</a></h3>
      <div class="meta">{len(res)} combina&ccedil;&otilde;es &middot;
      {'menor v&aacute;lido: ' + leve['nome'] + f" ({leve['kb']:.0f} KB)" if leve else 'sem op&ccedil;&atilde;o v&aacute;lida'}</div>
    </div>""")
    html = f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<title>Testes de mosaico - Hermes</title><style>
body{{font-family:system-ui,Segoe UI,sans-serif;background:#0f1420;color:#dbe3ef;margin:0;padding:24px}}
h1{{font-size:19px;font-weight:600;margin:0 0 16px}}
.cartao{{background:#161d2c;border:1px solid #243044;border-radius:10px;padding:12px;margin-bottom:10px}}
h3{{font-size:14px;margin:0 0 4px}}a{{color:#9ecbff;text-decoration:none}}a:hover{{text-decoration:underline}}
.meta{{font-size:11px;color:#8b9ab0;font-family:ui-monospace,Consolas,monospace}}
</style></head><body><h1>Testes de mosaico por unidade</h1>{''.join(blocos)}</body></html>"""
    with open(destino, "w", encoding="utf-8") as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser(description="Bancada de testes do mosaico do bot Hermes")
    fonte = ap.add_mutually_exclusive_group(required=True)
    fonte.add_argument("--codigo", help="codigo(s) do DVR, separados por virgula: 2034,403,14,420")
    fonte.add_argument("--pasta", help="pasta com imagens ja capturadas")
    fonte.add_argument("--sintetico", type=int, metavar="N", help="gera N canais de teste")
    ap.add_argument("--reusar", action="store_true",
                    help="reaproveita a captura anterior, sem tocar no DVR")
    ap.add_argument("--sem-sar", dest="sem_sar", action="store_true",
                    help="ignora o SAR (mede o AR armazenado -- comportamento antigo)")
    # stretch e o padrao: com SAR normalizado, esticar para uma celula 16:9 e
    # geometricamente correto e mantem o mosaico uniforme, sem corte nem barra.
    # contain/cover ficam disponiveis mas fora do padrao.
    ap.add_argument("--celulas", default="480x360,640x360,854x480,960x540,1280x720")
    ap.add_argument("--fit", default="stretch")
    ap.add_argument("--qualidades", default="65,75,85,92")
    ap.add_argument("--subsampling", default="0,2")
    ap.add_argument("--telegram-cap", dest="telegram_cap", type=int, default=2560,
                    help="lado maior que o Telegram entrega apos reduzir (0 desliga)")
    ap.add_argument("--saida", default=SAIDA_DIR)
    args = ap.parse_args()

    carregar_env()
    celulas = [par_wh(c) for c in args.celulas.split(",") if c.strip()]
    modos = [m.strip() for m in args.fit.split(",") if m.strip()]
    quals = [int(q) for q in args.qualidades.split(",") if q.strip()]
    subs = [int(s) for s in args.subsampling.split(",") if s.strip()]
    combos = len(celulas) * len(modos) * len(quals) * len(subs)

    unidades = ([c.strip() for c in args.codigo.split(",") if c.strip()]
                if args.codigo else ["fonte"])
    print(f"{len(unidades)} unidade(s) x {combos} combinacoes = {len(unidades)*combos} mosaicos\n")

    dados = carregar_json_dvrs() if args.codigo and not args.reusar else None
    por_unidade = {}
    t0 = time.time()

    for rotulo in unidades:
        saida_u = os.path.join(args.saida, rotulo)
        fonte_u = os.path.join(saida_u, "_fonte")
        notas = []

        if args.reusar and os.path.isdir(fonte_u):
            arquivos = sorted(os.path.join(fonte_u, f) for f in os.listdir(fonte_u)
                              if f.lower().endswith(".jpg"))
            print(f"Unidade {rotulo}: reusando {len(arquivos)} captura(s)")
        elif args.codigo:
            arquivos, notas = capturar_do_dvr(rotulo, fonte_u, dados,
                                              normalizar_sar=not args.sem_sar)
        elif args.pasta:
            arquivos = carregar_da_pasta(args.pasta)
        else:
            arquivos, notas = gerar_sinteticos(args.sintetico, fonte_u)

        por_unidade[rotulo] = rodar_unidade(rotulo, arquivos, notas, saida_u,
                                           celulas, modos, quals, subs, args.telegram_cap)

    index = os.path.join(args.saida, "index.html")
    escrever_index(por_unidade, index)

    print(f"\n{sum(len(v) for v in por_unidade.values())} mosaicos em {time.time()-t0:.1f}s")
    print(f"Indice geral: {index}")

    # ── consolidado: qual configuracao serve para TODAS as unidades ───────────
    validas = {}
    for rotulo, res in por_unidade.items():
        if not res:
            continue
        for r in res:
            if r["soma"] <= TELEGRAM_SOMA_MAX and r["bytes"] <= TELEGRAM_BYTES_MAX:
                validas.setdefault(r["nome"], []).append(r)
    testadas = len([v for v in por_unidade.values() if v])
    universais = {k: v for k, v in validas.items() if len(v) == testadas}
    if universais and testadas > 1:
        print(f"\nConfiguracoes validas nas {testadas} unidades (pior caso de tamanho):")
        ranking = sorted(universais.items(), key=lambda kv: max(r["kb"] for r in kv[1]))
        for nome, rs in ranking[:8]:
            pior = max(r["kb"] for r in rs)
            dist = max(r["distorcao"] for r in rs)
            print(f"  {nome:34} ate {pior:6.0f} KB   distorcao max {dist:5.1f}%")


if __name__ == "__main__":
    main()
