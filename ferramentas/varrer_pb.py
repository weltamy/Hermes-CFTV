# -*- coding: utf-8 -*-
"""
varrer_pb.py -- acha canais PRETO E BRANCO (camera presa no IR) em todos os DVRs
e faz o APRENDIZADO do detector (canal_pb.py).

Uso (da raiz ou de qualquer pasta):
  python ferramentas/varrer_pb.py                      varre todos os DVRs online
  python ferramentas/varrer_pb.py --codigos 933 4279   so esses
  python ferramentas/varrer_pb.py --limite 30          os 30 primeiros (teste)
  python ferramentas/varrer_pb.py --calibrar <pasta>   aprende com a sua revisao
  python ferramentas/varrer_pb.py --reclassificar <pasta>  so mostra o resultado
                                                       com os limiares atuais

Varredura: 1 frame do SUBSTREAM de cada canal (ffmpeg, RTSP), canais em
sequencia dentro do DVR (limite de streams do gravador), N DVRs em paralelo.
Cada frame vira uma miniatura em instance/pb_amostras/<data_hora>/<classe>/,
com <classe> = pb | cor | sem_video. Junto: resultado.csv (todos os canais) e
dvrs_pb.csv (um DVR por linha, so os que tem canal P/B).

APRENDIZADO (rode de dia -- a noite o IR e normal e tudo sai P/B):
  1. Varra uns 30-50 DVRs (--limite ou --codigos de casos conhecidos).
  2. Abra a pasta da varredura no Explorer (modo "Icones grandes") e MOVA as
     miniaturas erradas para a pasta certa: pb/ <-> cor/ (sem_video/ tambem
     vale: o que nao da para julgar fica la e nao entra no calculo).
  3. python ferramentas/varrer_pb.py --calibrar instance/pb_amostras/<data_hora>
     -> recalcula as metricas das miniaturas, escolhe os limiares que mais
     acertam, grava instance/pb_limiares.json e lista o que ainda erra.
  Repita com outras varreduras ate o acerto ficar estavel; depois rode a
  varredura completa.

Nao altera banco nem DVR: so le o cadastro e captura imagem.
"""
import argparse
import csv
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _RAIZ)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(_RAIZ, ".env"))
except ImportError:
    pass

import canal_pb  # noqa: E402

PASTA_AMOSTRAS = os.path.join(_RAIZ, "instance", "pb_amostras")
CLASSES = ("pb", "cor", "sem_video")
HORA_INI, HORA_FIM = 8, 16        # fora disto o IR e normal -> aviso


def _db_path():
    return os.environ.get("HERMES_DB_PATH") or os.path.join(_RAIZ, "instance", "dvrs.db")


def _nome_seguro(txt):
    return re.sub(r"[^\w\-]+", "_", str(txt)).strip("_") or "dvr"


def _listar_dvrs(codigos=None, limite=None):
    con = sqlite3.connect("file:%s?mode=ro" % _db_path(), uri=True)
    sql = ("SELECT d.codigo FROM dvrs d LEFT JOIN dvr_monitor m ON m.dvr_id = d.id"
           " WHERE d.ativo = 1 AND coalesce(m.status, '') <> 'OFFLINE'")
    args = []
    if codigos:
        sql += " AND d.codigo IN (%s)" % ",".join("?" * len(codigos))
        args = list(codigos)
    sql += " ORDER BY d.codigo"
    rows = [r[0] for r in con.execute(sql, args)]
    con.close()
    return rows[:limite] if limite else rows


def _varrer_dvr(codigo, ffmpeg, pasta, lim):
    import dvr_tools
    from app.pb_auto import varrer_dvr, miniatura
    dvr = dvr_tools.carregar_dvr(codigo)
    if not dvr:
        return codigo, [], "nao_encontrado"

    def salvar(canal, im, m):
        nome = "%s_ch%02d.jpg" % (_nome_seguro(codigo), canal)
        miniatura(im).save(os.path.join(pasta, m["classe"], nome), quality=85)
        m["arquivo"] = nome

    linhas = varrer_dvr(dvr, ffmpeg, lim, salvar)
    for l in linhas:
        l["codigo"] = codigo
    st = "auth" if len(linhas) == 1 and linhas[0]["captura"] == "auth" else "ok"
    return codigo, linhas, st


def varrer(args):
    ffmpeg = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
    if not (os.path.isfile(ffmpeg) or shutil.which(ffmpeg)):
        sys.exit("ffmpeg nao encontrado (FFMPEG_BIN no .env)")
    agora = datetime.now()
    if not (HORA_INI <= agora.hour < HORA_FIM) and not args.forcar:
        sys.exit("Agora sao %s: fora das %dh-%dh o IR e normal e tudo sai P/B. "
                 "Use --forcar para rodar assim mesmo." % (agora.strftime("%H:%M"),
                                                          HORA_INI, HORA_FIM))
    lim = canal_pb.carregar_limiares()
    # Liga a fonte do banco AQUI, numa thread so: em paralelo, as threads que
    # chegam enquanto a 1a ativa a fonte caem no saida_bot.json.
    import dvr_tools
    dvr_tools._carregar_config()
    dvrs = _listar_dvrs(args.codigos, args.limite)
    if not dvrs:
        sys.exit("Nenhum DVR ativo/online encontrado.")
    pasta = os.path.join(PASTA_AMOSTRAS, agora.strftime("%Y%m%d_%H%M"))
    for c in CLASSES:
        os.makedirs(os.path.join(pasta, c), exist_ok=True)
    print("Varrendo %d DVR(s), %d em paralelo -> %s" % (len(dvrs), args.workers, pasta))

    todas, t0, feitos = [], time.time(), 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(_varrer_dvr, c, ffmpeg, pasta, lim): c for c in dvrs}
        for fut in as_completed(futs):
            feitos += 1
            try:
                codigo, linhas, st = fut.result()
            except Exception as e:
                codigo, linhas, st = futs[fut], [], "erro: %s" % e
            todas.extend(linhas)
            npb = sum(1 for l in linhas if l.get("classe") == "pb")
            print("  [%d/%d] %-12s %-6s canais=%d pb=%d" % (
                feitos, len(dvrs), codigo, st, len(linhas), npb))
    _gravar_resultado(pasta, todas)
    print("Tempo: %.0f s" % (time.time() - t0))


def _gravar_resultado(pasta, linhas):
    campos = ["codigo", "canal", "captura", "hora", "resolucao", "classe", "barra",
              "croma", "croma_rel", "frac_cor", "brilho", "contraste", "frac_escuro",
              "barra_esq", "barra_dir", "arquivo"]
    linhas.sort(key=lambda l: (str(l["codigo"]), l["canal"]))
    with open(os.path.join(pasta, "resultado.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, campos, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(linhas)
    with open(os.path.join(pasta, "resultado.json"), "w", encoding="utf-8") as f:
        json.dump(linhas, f, ensure_ascii=False, indent=1)

    por_dvr = {}
    for l in linhas:
        if l.get("classe") == "pb":
            d = por_dvr.setdefault(l["codigo"], {"pb": [], "barra": []})
            d["pb"].append(l["canal"])
            if l.get("barra"):
                d["barra"].append(l["canal"])
    with open(os.path.join(pasta, "dvrs_pb.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["codigo", "qtd_pb", "canais_pb", "canais_com_barra"])
        for cod, d in sorted(por_dvr.items(), key=lambda kv: -len(kv[1]["pb"])):
            w.writerow([cod, len(d["pb"]), ",".join(map(str, d["pb"])),
                        ",".join(map(str, d["barra"]))])

    cap = [l for l in linhas if l.get("classe")]
    print("\nCanais capturados: %d de %d" % (len(cap), len(linhas)))
    for c in CLASSES:
        print("  %-9s %d" % (c, sum(1 for l in cap if l["classe"] == c)))
    print("  com barra lateral: %d" % sum(1 for l in cap if l.get("barra")))
    print("DVRs com canal P/B: %d  (dvrs_pb.csv)" % len(por_dvr))


def _amostras_da_pasta(pasta):
    """Rotulo = pasta onde a miniatura esta AGORA (depois da sua revisao)."""
    out = []
    for rot in CLASSES:
        d = os.path.join(pasta, rot)
        if not os.path.isdir(d):
            continue
        for nome in sorted(os.listdir(d)):
            if nome.lower().endswith((".jpg", ".jpeg", ".png")):
                out.append((nome, canal_pb.analisar(os.path.join(d, nome)), rot))
    return out


def _mostrar_erros(amostras, lim):
    erros = 0
    for nome, m, rot in amostras:
        cl = canal_pb.classificar(m, lim)
        if cl != rot:
            erros += 1
            print("  ERRO %-28s voce: %-9s detector: %-9s croma_rel=%.2f frac_cor=%.4f"
                  " brilho=%.0f contraste=%.0f escuro=%.2f" % (
                      nome, rot, cl, m["croma_rel"], m["frac_cor"], m["brilho"],
                      m["contraste"], m["frac_escuro"]))
    return erros


def calibrar(pasta, salvar=True):
    amostras = _amostras_da_pasta(pasta)
    if not amostras:
        sys.exit("Nenhuma miniatura em %s/{pb,cor,sem_video}" % pasta)
    base = canal_pb.carregar_limiares()
    print("Limiares atuais: %s" % base)
    print("Erros com os limiares atuais:")
    e0 = _mostrar_erros(amostras, base)
    print("  -> %d erro(s)" % e0)
    if not salvar:
        return
    lim, rel = canal_pb.calibrar([(m, r) for _, m, r in amostras], base)
    print("\nLimiares aprendidos: croma_rel_max=%.3f frac_cor_max=%.4f escuro_max=%.3f" % (
        lim["croma_rel_max"], lim["frac_cor_max"], lim["escuro_max"]))
    print("Amostras: pb=%d cor=%d sem_video=%d  acerto=%s" % (
        rel["pb"], rel["cor"], rel["sem_video"], rel["acerto"]))
    print("Erros com os limiares novos:")
    e1 = _mostrar_erros(amostras, lim)
    print("  -> %d erro(s)" % e1)
    pb = sorted(m["croma_rel"] for _, m, r in amostras if r == "pb")
    cor = sorted(m["croma_rel"] for _, m, r in amostras if r == "cor")
    if pb and cor:
        print("Faixa croma_rel  pb: %.2f-%.2f   cor: %.2f-%.2f" % (pb[0], pb[-1], cor[0], cor[-1]))
    canal_pb.salvar_limiares(lim, rel)
    print("Gravado: %s" % canal_pb.ARQ_LIMIARES)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--codigos", nargs="+")
    ap.add_argument("--limite", type=int)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--forcar", action="store_true", help="roda fora do horario diurno")
    ap.add_argument("--calibrar", metavar="PASTA")
    ap.add_argument("--reclassificar", metavar="PASTA")
    args = ap.parse_args()
    if args.calibrar:
        calibrar(args.calibrar)
    elif args.reclassificar:
        calibrar(args.reclassificar, salvar=False)
    else:
        varrer(args)


if __name__ == "__main__":
    main()
