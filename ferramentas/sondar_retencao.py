"""
sondar_retencao.py — validacao ao vivo da coleta de dias de gravacao.

Roda ANTES de ligar a coleta no diagnostico, para confirmar que o protocolo
responde em cada familia (Hikvision, JFL, Intelbras) e medir o tempo de
resposta da janela larga.

Uso:
    python sondar_retencao.py 482 "46 - A" "163 - A"
    python sondar_retencao.py --auto 6          # 6 online por familia, do banco
    python sondar_retencao.py --auto 3 --janela 60

Nao escreve nada no banco. Somente leitura nos DVRs.
"""

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # raiz da cftv_app (script em ferramentas/)

import dvr_tools as dt
from dvr_core.config import PORTA_HTTP_PADRAO
import dvr_core.retencao as _RET

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "instance", "dvrs.db")  # raiz da cftv_app


def _online_por_familia(qtd):
    """Pega DVRs ONLINE do banco, distribuidos entre as familias."""
    if not os.path.exists(DB):
        print(f"Banco nao encontrado: {DB}")
        return []
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = con.execute("""
        SELECT d.codigo, d.ip, d.tipo_stream, d.canais
        FROM dvrs d JOIN dvr_monitor m ON m.dvr_id = d.id
        WHERE d.ativo = 1 AND m.status = 'ONLINE'
          AND COALESCE(d.tipo_equipamento,'') != 'speed_dome'
        ORDER BY d.codigo
    """).fetchall()
    con.close()
    por_fam = {}
    for r in rows:
        por_fam.setdefault(r["tipo_stream"] or "?", []).append(r["codigo"])
    escolhidos = []
    for fam, lista in por_fam.items():
        print(f"  {fam}: {len(lista)} online — sondando {min(qtd, len(lista))}")
        escolhidos.extend(lista[:qtd])
    return escolhidos


def sondar(codigo, porta_http=PORTA_HTTP_PADRAO, janela=None, orcamento=None, verbose=False):
    """Sonda um equipamento e devolve uma linha de resultado."""
    linha = {"codigo": codigo, "ip": "", "tipo": "", "canais": 0,
             "uso_pct": None, "hd_status": "", "dias": None, "dias_min": None,
             "desde": "", "classe": "", "projetado": False, "aprox": False,
             "ignorados": "", "sem_grav": "", "seg": 0.0, "obs": "",
             "retentavel": False, "tentativa": 1,
             "relogio": 0, "descart": 0}

    dvr = dt.carregar_dvr(codigo)
    if not dvr:
        linha["obs"] = "codigo nao encontrado no saida_bot.json"
        return linha

    linha.update(ip=dvr["ip"], tipo=dvr["tipo"], canais=dvr["canais"])

    if dvr.get("sem_armazenamento"):
        linha.update(classe="N/A", obs="sem armazenamento local")
        return linha

    # Silencia os prints do dvr_tools (login RPC2, ISAPI Storage etc).
    import io as _io
    if not verbose:
        try:
            dt._set_thread_stdout(_io.StringIO())
        except Exception:
            pass

    try:
        t0 = time.time()
        acesso = dt._pre_verificar_acesso(dvr, porta_http)
        if acesso["status"] != "ok":
            linha["seg"] = round(time.time() - t0, 1)
            linha["obs"] = f"{acesso['status']}: {acesso.get('motivo','')}"[:70]
            return linha

        porta = dt.porta_http_de(dvr["tipo"], porta_http)
        auth  = acesso.get("auth_obj")
        sid   = acesso.get("session_id")

        hd = dt._hd_uso_dados(dvr["ip"], porta, dvr["tipo"], auth, sid)
        linha["uso_pct"]   = hd.get("uso_pct")
        linha["hd_status"] = hd.get("status", "") or hd.get("erro", "")

        janela_anterior = _RET.RETENCAO_JANELAS
        if janela:
            # Degraus abaixo da janela pedida continuam valendo como fallback.
            # (Fase 3f) a constante mora em dvr_core.retencao: alterar dt.X nao teria efeito
            _RET.RETENCAO_JANELAS = tuple(
                [int(janela)] + [j for j in janela_anterior if j < int(janela)]
            ) or (int(janela),)
        try:
            dados = dt._retencao_dados(
                dvr["ip"], porta, dvr["tipo"], dvr["canais"], auth, sid,
                hd_uso_pct=hd.get("uso_pct"), hd_status=hd.get("status", ""),
                orcamento_seg=orcamento)
        finally:
            _RET.RETENCAO_JANELAS = janela_anterior

        linha["seg"] = dados.get("segundos", round(time.time() - t0, 1))
        linha.update(dias=dados["dias"], dias_min=dados["dias_min"],
                     desde=dados["desde"], classe=dados["classe"],
                     projetado=dados["projetado"], aprox=dados["aprox"],
                     retentavel=bool(dados.get("retentavel")),
                     relogio=int(dados.get("relogio_diff_seg") or 0),
                     descart=int(dados.get("descartados") or 0),
                     ignorados=",".join(str(c) for c in dados["canais_ignorados"]),
                     sem_grav=",".join(str(c) for c in dados["canais_sem_gravacao"]),
                     obs=(dados.get("erro") or dados.get("motivo", ""))[:60])

        janelas = {c: d.get("janela") for c, d in dados["detalhe"].items()}
        if set(v for v in janelas.values() if v) - {dt.RETENCAO_JANELAS[0]}:
            linha["obs"] = f"janelas={janelas} | {linha['obs']}"[:60]
        return linha
    finally:
        if not verbose:
            try:
                dt._set_thread_stdout(None)
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("codigos", nargs="*", help="codigos de DVR a sondar")
    ap.add_argument("--auto", type=int, default=0,
                    help="pega N DVRs ONLINE por familia direto do banco")
    ap.add_argument("--porta", type=int, default=PORTA_HTTP_PADRAO)
    ap.add_argument("--janela", type=int, default=0,
                    help=f"janela inicial de busca em dias (default {dt.RETENCAO_JANELAS[0]})")
    ap.add_argument("--orcamento", type=int, default=dt.RETENCAO_ORCAMENTO_SEG,
                    help=f"tempo maximo por equipamento em segundos "
                         f"(default {dt.RETENCAO_ORCAMENTO_SEG})")
    ap.add_argument("--verbose", action="store_true",
                    help="mostra os prints internos do dvr_tools")
    ap.add_argument("--tentativas", type=int, default=1,
                    help="rodadas de retentativa; cada rodada extra repete SOMENTE "
                         "os que falharam por timeout, com orcamento maior")
    ap.add_argument("--pausa", type=int, default=20,
                    help="segundos de espera antes de cada rodada extra (default 20)")
    args = ap.parse_args()

    codigos = list(args.codigos)
    if args.auto:
        print("Selecionando DVRs online do banco:")
        codigos.extend(_online_por_familia(args.auto))
    if not codigos:
        ap.error("informe codigos ou use --auto N")

    print()
    print(f"SONDAGEM DE RETENCAO  |  {datetime.now():%d/%m/%Y %H:%M}  |  "
          f"janela {args.janela or dt.RETENCAO_JANELAS[0]} dias  |  "
          f"{dt.RETENCAO_MAX_CANAIS} canais/equip  |  "
          f"orcamento {args.orcamento}s")
    print(f"Faixas: >{dt.RETENCAO_CONFORME_MIN}d CONFORME | "
          f">{dt.RETENCAO_REGULAR_MIN}d REGULAR | "
          f">{dt.RETENCAO_ALERTA_MIN}d ALERTA | resto CRITICO")
    print("-" * 146)
    print(f"{'CODIGO':<10}{'TIPO':<11}{'IP':<16}{'USO HD':<8}{'DIAS':<7}"
          f"{'PIOR':<6}{'CLASSE':<12}{'IGNOR':<8}{'S/GRAV':<8}"
          f"{'RELOG':<8}{'DESC':<6}{'SEG':<6}OBS")
    print("-" * 146)

    def uma_passada(lista, orcamento, tentativa):
        saida = []
        for cod in lista:
            try:
                r = sondar(cod, args.porta, args.janela, orcamento, args.verbose)
            except Exception as e:
                r = {"codigo": cod, "tipo": "", "ip": "", "uso_pct": None,
                     "dias": None, "dias_min": None, "classe": "EXCECAO",
                     "seg": 0.0, "projetado": False, "aprox": False,
                     "ignorados": "", "sem_grav": "", "retentavel": False,
                     "relogio": 0, "descart": 0,
                     "obs": f"{type(e).__name__}: {e}"[:60]}
            r["tentativa"] = tentativa
            saida.append(r)
            _imprimir(r)
            sys.stdout.flush()
        return saida

    def _imprimir(r):
        uso  = "-" if r["uso_pct"] is None else f"{r['uso_pct']:.0f}%"
        dias = "-" if r["dias"] is None else str(r["dias"]) + ("+" if r.get("aprox") else "")
        pior = "-" if r["dias_min"] is None else str(r["dias_min"])
        marca = "*" if r.get("projetado") else ""
        tent  = "" if r.get("tentativa", 1) == 1 else f" [T{r['tentativa']}]"
        rel   = r.get("relogio", 0) or 0
        relog = "-" if abs(rel) <= 3600 else f"{rel/3600:+.0f}h"
        desc  = str(r.get("descart", 0) or "-")
        print(f"{str(r['codigo']):<10}{r['tipo']:<11}{r['ip']:<16}{uso:<8}"
              f"{dias:<7}{pior:<6}{(r['classe'] + marca):<12}"
              f"{(r.get('ignorados') or '-'):<8}{(r.get('sem_grav') or '-'):<8}"
              f"{relog:<8}{desc:<6}{r['seg']:<6}{r['obs']}{tent}")

    # Rodadas: a 1a cobre todos; as extras so os que falharam por timeout,
    # com orcamento maior. O JFL 1005 respondeu na 4a execucao seguida — o
    # link e intermitente, nao o equipamento.
    finais    = {}
    pendentes = list(codigos)
    for t in range(1, max(1, args.tentativas) + 1):
        if not pendentes:
            break
        if t > 1:
            print(f"\n>>> tentativa {t}/{args.tentativas} — {len(pendentes)} com falha "
                  f"transitoria; aguardando {args.pausa}s")
            time.sleep(args.pausa)
            print("-" * 132)
        orcamento = args.orcamento + (t - 1) * 15
        for r in uma_passada(pendentes, orcamento, t):
            finais[r["codigo"]] = r
        pendentes = [c for c in pendentes if finais[c].get("retentavel")]

    resultados = list(finais.values())

    print("-" * 146)
    print("* classe vinda de projecao (HD ainda enchendo)")
    print("+ valor no teto da janela — a retencao real pode ser maior")
    print("IGNOR  canais sem camera / NO VIDEO / inoperantes — nao sondados")
    print("S/GRAV canais COM camera e sem nenhum arquivo na janela "
          "(desconfiguracao, nao retencao curta)")
    print(f"RELOG  desvio do relogio do DVR (a medida e compensada por ele acima de 1h; "
          f"acima de {dt.RETENCAO_RELOGIO_MAX_SEG//86400} dias vira SEM_DADOS)")
    print(f"DESC   registros de gravacao com data corrompida que foram pulados "
          f"(teto de sanidade: {dt.RETENCAO_MAX_DIAS} dias)")

    # Resumo
    por_classe = {}
    for r in resultados:
        por_classe[r["classe"] or "?"] = por_classe.get(r["classe"] or "?", 0) + 1
    print()
    print("Resumo:", "  ".join(f"{k}={v}" for k, v in sorted(por_classe.items())))

    medidos = [r["seg"] for r in resultados if r["dias"] is not None]
    recup   = [r["codigo"] for r in resultados
               if r["dias"] is not None and r.get("tentativa", 1) > 1]
    falta   = [r["codigo"] for r in resultados if r.get("retentavel")]
    relogs  = [r["codigo"] for r in resultados if abs(r.get("relogio",0) or 0) > 3600]
    descs   = [r["codigo"] for r in resultados if r.get("descart")]
    if medidos:
        print(f"Tempo por equipamento: min {min(medidos)}s  "
              f"medio {sum(medidos)/len(medidos):.1f}s  max {max(medidos)}s")
        print(f"Sucesso: {len(medidos)}/{len(resultados)}")
    else:
        print("ATENCAO: nenhum equipamento devolveu dias — protocolo nao confirmado.")
    if recup:
        print(f"Recuperados em retentativa: {', '.join(recup)}")
    if falta:
        print(f"Ainda com falha transitoria apos {args.tentativas} tentativa(s): "
              f"{', '.join(falta)}")
    if relogs:
        print(f"Relogio desajustado (medida compensada): {', '.join(relogs)}")
    if descs:
        print(f"Registros com data corrompida ignorados em: {', '.join(descs)}")
    print()


if __name__ == "__main__":
    main()
