"""
diagnostico_sem_camera.py
=========================
Varre todos os DVRs ativos e detecta canais com nome ignorado
("SEM CAMERA", "SEM CAM", etc.) que possuem sinal ativo — erro de configuração.

Uso:
    python diagnostico_sem_camera.py [--workers N] [--porta P] [--saida arquivo.csv]

Flags opcionais:
    --workers  N   Paralelo (padrão: 8)
    --porta    P   Porta HTTP (padrão: dvr.porta_http_padrao do hermes.toml)
    --saida    F   Arquivo CSV de saída (padrão: sem_camera_erros.csv)
    --limite   N   Processa só os primeiros N DVRs (teste)

Não altera banco nem arquivos do sistema.
"""

import sys
import os
import json
import csv
import time
import argparse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

# ---------------------------------------------------------------------------
# Importa dvr_tools (mesmo diretório)
# ---------------------------------------------------------------------------
_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raiz da cftv_app (script em ferramentas/)
sys.path.insert(0, _BASE)

import dvr_tools as mod

PORTA_HTTP = mod.PORTA_HTTP_PADRAO
NS_STRIP   = re.compile(r'\{[^}]*\}') if False else None  # ver _xml_val abaixo

# Reutiliza helpers internos do dvr_tools
_canal_ignorado       = mod._canal_ignorado
_nomes_canais_isapi   = mod._nomes_canais_isapi
_pre_verificar_acesso = mod._pre_verificar_acesso
_rpc2_call            = mod._rpc2_call
_rpc2_login           = mod._rpc2_login
_xml_val              = mod._xml_val
carregar_dvr          = mod.carregar_dvr
SERIE_ISAPI           = mod.SERIE_ISAPI


# ---------------------------------------------------------------------------
# Carrega lista completa de códigos do JSON
# ---------------------------------------------------------------------------
def _listar_codigos_ativos():
    # 2.3b: banco (ou saida_bot.json 1.7) via dvr_tools
    config = mod._carregar_config()
    if not config:
        print("ERRO: sem dados de DVR (banco e saida_bot.json indisponiveis).")
        sys.exit(1)
    dvrs = config.get("dvrs", {})
    codigos = []
    for chave, d in dvrs.items():
        cod = d.get("codigo_original") or chave
        # Pula inativos se houver campo ativo=0
        if str(d.get("ativo", "1")) == "0":
            continue
        codigos.append(cod)
    return codigos


# ---------------------------------------------------------------------------
# Verifica sinal em canal com nome ignorado — ISAPI (Hik/JFL)
# ---------------------------------------------------------------------------
def _sinal_isapi(ip, porta, auth_obj, canal):
    """
    Retorna True se o canal tem sinal (resDesc != NO VIDEO / não vazio com resolução).
    Retorna False se sem sinal ou canal não existe.
    """
    import requests
    url = f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels/{canal}"
    try:
        resp = requests.get(url, auth=auth_obj,
                            timeout=mod.HTTP_TIMEOUT)
        if resp.status_code != 200:
            return False
        root = ET.fromstring(resp.text)
        res  = (_xml_val(root, "resDesc") or "").strip().upper()
        # Sem sinal: NO VIDEO, NOVIDEO, 0X0 ou string vazia
        if not res or "NO VIDEO" in res or res in ("NOVIDEO", "0X0"):
            return False
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Verifica sinal em canal com nome ignorado — Intelbras/RPC2
# ---------------------------------------------------------------------------
def _sinal_intelbras(ip, porta, session_id, canal):
    """
    Usa devVideoInput.factory.instance + getMaxSize.
    width==0 e height==0 → sem sinal.
    """
    import requests
    r_inst = _rpc2_call(ip, porta, session_id,
                        "devVideoInput.factory.instance",
                        {"channel": canal - 1})
    obj_id = r_inst.get("result") if isinstance(r_inst.get("result"), int) else None
    if obj_id is None:
        return False

    url_rpc = f"http://{ip}:{porta}/RPC2"
    hdrs    = {"Content-Type": "application/json"}
    payload = {"method": "devVideoInput.getMaxSize",
               "params": None, "id": 200,
               "session": session_id, "object": obj_id}
    try:
        r = requests.post(url_rpc, json=payload, headers=hdrs,
                          timeout=mod.HTTP_TIMEOUT)
        if r.status_code != 200:
            return False
        data = r.json()
        w = int(data.get("params", {}).get("width",  0) or 0)
        h = int(data.get("params", {}).get("height", 0) or 0)
        return not (w == 0 and h == 0)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Processa um DVR
# ---------------------------------------------------------------------------
def _processar_dvr(codigo, porta):
    """
    Retorna lista de dicts para canais com nome ignorado + sinal ativo.
    Erros/offline retornam lista vazia + log no campo 'erro'.
    """
    dvr = carregar_dvr(codigo)
    if not dvr:
        return [], f"{codigo}: não encontrado no JSON"

    ip    = dvr["ip"]
    tipo  = dvr["tipo"]
    canais = dvr["canais"]

    # Autenticação
    try:
        acesso = _pre_verificar_acesso(dvr, porta)
    except Exception as e:
        return [], f"{codigo}: exceção em _pre_verificar_acesso: {e}"

    if acesso["status"] != "ok":
        return [], f"{codigo} ({ip}): {acesso['status']} — {acesso.get('motivo','')}"

    auth_obj   = acesso.get("auth_obj")
    session_id = acesso.get("session_id")

    erros = []

    # Lê nomes dos canais
    if tipo in SERIE_ISAPI:
        nomes = _nomes_canais_isapi(ip, porta, auth_obj)
        for canal in range(1, canais + 1):
            nome = nomes.get(canal, "")
            if not _canal_ignorado(nome):
                continue
            tem_sinal = _sinal_isapi(ip, porta, auth_obj, canal)
            if tem_sinal:
                erros.append({
                    "codigo":    codigo,
                    "ip":        ip,
                    "tipo":      tipo,
                    "canal":     canal,
                    "nome_canal": nome,
                    "tem_sinal": "SIM",
                })
    else:
        # Intelbras — lê ChannelTitle via RPC2
        if not session_id:
            return [], f"{codigo}: sem session_id (Intelbras)"
        resp_nomes = _rpc2_call(ip, porta, session_id,
                                "configManager.getConfig",
                                {"name": "ChannelTitle"})
        tabela = (resp_nomes.get("params", {}).get("table", [])
                  if resp_nomes.get("result") else [])

        def _nome(idx):
            if idx < len(tabela):
                item = tabela[idx]
                return (item.get("Name", "") if isinstance(item, dict)
                        else str(item)).strip()
            return f"Cam {idx+1:02d}"

        for canal in range(1, canais + 1):
            nome = _nome(canal - 1)
            if not _canal_ignorado(nome):
                continue
            tem_sinal = _sinal_intelbras(ip, porta, session_id, canal)
            if tem_sinal:
                erros.append({
                    "codigo":    codigo,
                    "ip":        ip,
                    "tipo":      tipo,
                    "canal":     canal,
                    "nome_canal": nome,
                    "tem_sinal": "SIM",
                })

    return erros, None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Detecta canais SEM CAMERA com sinal ativo")
    parser.add_argument("--workers", type=int,  default=8,
                        help="Threads paralelas (padrão: 8)")
    parser.add_argument("--porta",   type=int,  default=PORTA_HTTP,
                        help=f"Porta HTTP dos DVRs (padrão: {PORTA_HTTP})")
    parser.add_argument("--saida",   default="sem_camera_erros.csv",
                        help="Arquivo CSV de saída")
    parser.add_argument("--limite",  type=int,  default=0,
                        help="Limitar a N DVRs (0 = todos)")
    args = parser.parse_args()

    codigos = _listar_codigos_ativos()
    if args.limite:
        codigos = codigos[:args.limite]

    total    = len(codigos)
    inicio   = time.time()
    erros_encontrados = []
    dvrs_offline      = []
    concluidos        = [0]

    print(f"\n{'='*60}")
    print(f"  Diagnóstico SEM CAMERA com sinal")
    print(f"  DVRs a verificar : {total}")
    print(f"  Workers          : {args.workers}")
    print(f"  Porta HTTP       : {args.porta}")
    print(f"  Saída            : {args.saida}")
    print(f"{'='*60}\n")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_processar_dvr, cod, args.porta): cod
                   for cod in codigos}
        for fut in as_completed(futures):
            cod = futures[fut]
            concluidos[0] += 1
            pct = concluidos[0] / total * 100
            try:
                erros, msg_erro = fut.result()
                if msg_erro:
                    dvrs_offline.append(msg_erro)
                if erros:
                    erros_encontrados.extend(erros)
                    for e in erros:
                        print(f"  ⚠  {e['codigo']} ({e['ip']}) "
                              f"canal {e['canal']:>2} [{e['nome_canal']}] — SINAL ATIVO")
            except Exception as ex:
                dvrs_offline.append(f"{cod}: exceção inesperada: {ex}")

            # Progresso a cada 50
            if concluidos[0] % 50 == 0 or concluidos[0] == total:
                elapsed = time.time() - inicio
                print(f"  [{concluidos[0]:>4}/{total}] {pct:5.1f}%  "
                      f"erros={len(erros_encontrados)}  "
                      f"offline/skip={len(dvrs_offline)}  "
                      f"{elapsed:.0f}s")

    # --- Relatório final ---
    elapsed = time.time() - inicio
    print(f"\n{'='*60}")
    print(f"  RESULTADO")
    print(f"  DVRs verificados  : {total}")
    print(f"  DVRs offline/skip : {len(dvrs_offline)}")
    print(f"  Canais com erro   : {len(erros_encontrados)}")
    print(f"  Tempo total       : {elapsed:.0f}s")
    print(f"{'='*60}\n")

    # --- Salva CSV ---
    csv_path = os.path.join(_BASE, args.saida)
    campos = ["codigo", "ip", "tipo", "canal", "nome_canal", "tem_sinal"]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos)
        w.writeheader()
        w.writerows(erros_encontrados)
    print(f"  CSV salvo em: {csv_path}")

    # --- Log de offline/skip ---
    if dvrs_offline:
        log_path = os.path.join(_BASE, "sem_camera_offline.log")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(f"Gerado em: {datetime.now()}\n\n")
            f.write("\n".join(dvrs_offline))
        print(f"  Log offline: {log_path}")

    print()


if __name__ == "__main__":
    main()
