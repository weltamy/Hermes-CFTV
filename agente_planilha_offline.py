# -*- coding: utf-8 -*-
"""
agente_planilha_offline.py

Agente que mantém a planilha "RELAÇÃO DVR'S OFFLINE" (Google Sheets) em dia
a partir do monitor do Hermes (tabela dvr_monitor).

Ciclo do agente (perceber -> decidir -> agir -> relatar):
  1. PERCEBER : lê status/offline_desde dos DVRs no banco e o estado da planilha.
  2. DECIDIR  : para cada DVR, decide adicionar / marcar verde / desmarcar / atualizar dias.
  3. AGIR     : aplica tudo em lote (poucas chamadas de API).
  4. RELATAR  : imprime e grava no log o que fez.

Regras:
  - Aba GERAL, seção "DVRS OFFLINE": entra DVR com >= 2 dias offline.
  - Aba "OFF A MAIS DE 05 DIAS": entra DVR com > 5 dias offline.
  - Coluna G (DIAS OFF): dias offline, atualizada a cada execução.
  - Voltou a ficar online -> linha verde + "ONLINE" na coluna G.
    O responsável confere e apaga as linhas verdes manualmente.
  - Caiu de novo antes de ser apagado -> volta para vermelho.
  - Seções "UNIDADES DESATIVADAS" e "OBSERVAÇÕES ESPECÍFICAS" nunca são tocadas,
    e DVR que já aparece nelas não é adicionado de novo.

Uso:
  python agente_planilha_offline.py                  # executa no Google Sheets
  python agente_planilha_offline.py --simular        # só mostra o plano, não grava
  python agente_planilha_offline.py --xlsx ARQ.xlsx  # edita um .xlsx local (backup em ARQ.bak.xlsx)

Configuração (.env na raiz):
  PLANILHA_OFFLINE_XLSX caminho do .xlsx — se definido, usa Excel em vez do Google Sheets
  PLANILHA_OFFLINE_ID   ID da planilha (trecho da URL entre /d/ e /edit)
  GOOGLE_SA_JSON        caminho do JSON da service account (compartilhe a planilha
                        com o e-mail dela como Editor)

Agendamento: agendar_agente_planilha.ps1 (07h30 e 15h00).
"""

import os
import re
import sys
import json
import sqlite3
import logging
import shutil
import argparse
import time
from datetime import datetime

# ── Configuração ──────────────────────────────────────────────────────────────
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH     = os.path.join(PROJECT_DIR, "instance", "dvrs.db")
STATE_PATH  = os.path.join(PROJECT_DIR, "agente_planilha_state.json")
LOG_PATH    = os.path.join(PROJECT_DIR, "agente_planilha.log")

# Nomes de abas e limites: hermes.toml, secao [planilha_offline].
sys.path.insert(0, PROJECT_DIR)
import hermes_config as _hc
DIAS_GERAL    = int(_hc.cfg("planilha_offline.dias_geral"))     # >= N dias offline -> aba geral
DIAS_MAIS_DE5 = int(_hc.cfg("planilha_offline.dias_mais_de"))   # >  N dias offline -> aba "a mais de"

ABA_GERAL      = str(_hc.cfg("planilha_offline.aba_geral"))
ABA_MAIS5_PREF = str(_hc.cfg("planilha_offline.aba_mais_dias_prefixo"))   # busca por prefixo
SECAO_OFFLINE  = str(_hc.cfg("planilha_offline.secao_offline"))           # seção gerenciada na aba geral

# Colunas (1-based): A=QTD B=CÓDIGO C=NOME D=BAIRRO E=ZONA F=OBS G=DIAS OFF
COL_COD, COL_DIAS = 2, 7
COR_VERDE    = "34A853"
COR_VERMELHO = "E06666"
COR_CABEC    = "4A86E8"

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(PROJECT_DIR, ".env"))
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8"),
              logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("agente_planilha")


def norm_codigo(v) -> str:
    """'4202 - B', '4202 B', ' 650E', 4137.0 -> '4202B', '4202B', '650E', '4137'."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"[\s\-]", "", str(v)).upper()


def codigo_planilha(cod_hermes: str) -> str:
    """'4202 - B' -> '4202 B' (formato já usado na planilha)."""
    return re.sub(r"\s*-\s*", " ", cod_hermes).strip()


# ── Backends de planilha ──────────────────────────────────────────────────────
# Mesma interface para Google Sheets e .xlsx local, para dar para testar sem API.

class _Aba:
    titulo: str
    def valores(self) -> list[list]: ...
    def escrever(self, linha: int, col: int, valores: list): ...
    def pintar(self, linha: int, col_ini: int, col_fim: int, cor: str): ...
    def garantir_linhas(self, n: int): ...
    def aplicar(self): ...


class AbaGoogle(_Aba):
    def __init__(self, ws):
        self.ws, self.titulo = ws, ws.title
        self._dados, self._formatos = [], []

    def valores(self):
        return self.ws.get_all_values()

    def escrever(self, linha, col, valores):
        from gspread.utils import rowcol_to_a1
        self._dados.append({"range": rowcol_to_a1(linha, col), "values": [valores]})

    def pintar(self, linha, col_ini, col_fim, cor):
        from gspread.utils import rowcol_to_a1
        r, g, b = (int(cor[i:i + 2], 16) / 255 for i in (0, 2, 4))
        self._formatos.append({
            "range": f"{rowcol_to_a1(linha, col_ini)}:{rowcol_to_a1(linha, col_fim)}",
            "format": {"backgroundColor": {"red": r, "green": g, "blue": b}},
        })

    def garantir_linhas(self, n):
        if n > self.ws.row_count:
            self.ws.add_rows(n - self.ws.row_count)

    def aplicar(self):
        if self._dados:
            self.ws.batch_update(self._dados, value_input_option="USER_ENTERED")
        if self._formatos:
            self.ws.batch_format(self._formatos)


class AbaXlsx(_Aba):
    def __init__(self, ws):
        self.ws, self.titulo = ws, ws.title

    def valores(self):
        return [["" if c is None else c for c in r] for r in self.ws.iter_rows(values_only=True)]

    def escrever(self, linha, col, valores):
        for i, v in enumerate(valores):
            self.ws.cell(linha, col + i, v)

    def pintar(self, linha, col_ini, col_fim, cor):
        from openpyxl.styles import PatternFill
        f = PatternFill("solid", fgColor="FF" + cor)
        for c in range(col_ini, col_fim + 1):
            self.ws.cell(linha, c).fill = f

    def garantir_linhas(self, n):
        pass

    def aplicar(self):
        pass


def abrir_google():
    import gspread
    sheet_id = os.environ.get("PLANILHA_OFFLINE_ID")
    sa_json  = os.environ.get("GOOGLE_SA_JSON")
    if not sheet_id or not sa_json:
        raise RuntimeError("Defina PLANILHA_OFFLINE_ID e GOOGLE_SA_JSON no .env")
    sh = gspread.service_account(filename=sa_json).open_by_key(sheet_id)
    return [AbaGoogle(ws) for ws in sh.worksheets()], None


def abrir_xlsx(caminho):
    import openpyxl
    wb = openpyxl.load_workbook(caminho)
    return [AbaXlsx(ws) for ws in wb.worksheets], wb


# ── 1. PERCEBER ───────────────────────────────────────────────────────────────

def ler_hermes() -> dict:
    """{codigo_normalizado: {codigo, nome, bairro, zona, offline, dias}} dos DVRs ativos."""
    agora = datetime.now()
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute("""
        SELECT d.codigo, d.nome_local, d.bairro, d.zona, m.status, m.offline_desde
          FROM dvrs d JOIN dvr_monitor m ON m.dvr_id = d.id
         WHERE d.ativo = 1
    """).fetchall()
    con.close()

    dvrs = {}
    for r in rows:
        offline = (r["status"] or "").upper() == "OFFLINE"
        dias = 0.0
        if offline and r["offline_desde"]:
            try:
                desde = datetime.strptime(r["offline_desde"], "%Y-%m-%d %H:%M:%S")
                dias = (agora - desde).total_seconds() / 86400
            except ValueError:
                pass
        dvrs[norm_codigo(r["codigo"])] = {
            "codigo": r["codigo"], "nome": r["nome_local"] or "",
            "bairro": r["bairro"] or "", "zona": r["zona"] or "",
            "offline": offline, "dias": dias,
        }
    # Planilha às vezes usa o código-base ('147') para o kit A do Hermes ('147 - A')
    for chave in list(dvrs):
        m = re.fullmatch(r"(\d+)A", chave)
        if m and m.group(1) not in dvrs:
            dvrs[m.group(1)] = dvrs[chave]
    return dvrs


def mapear_aba(aba: _Aba, marcador_inicio) -> dict:
    """
    Lê a aba e devolve:
      inicio   : linha do cabeçalho/título da área gerenciada
      gerid    : {cod_norm: linha} das linhas dentro da área gerenciada
      todos    : set de todos os códigos da aba (para não duplicar)
      fora     : códigos ANTES da área gerenciada (desativadas / observações)
      ultima   : última linha preenchida da área gerenciada
    """
    vals = aba.valores()
    inicio = None
    for i, row in enumerate(vals, start=1):
        if marcador_inicio(row):
            inicio = i
            break
    if inicio is None:
        raise RuntimeError(f"Aba '{aba.titulo}': início da área gerenciada não encontrado")

    todos, fora, gerid, ultima = set(), set(), {}, inicio
    for i, row in enumerate(vals, start=1):
        cod = norm_codigo(row[COL_COD - 1]) if len(row) >= COL_COD else ""
        if not cod or cod in ("CÓDIGO", "CODIGO"):
            continue
        todos.add(cod)
        if i > inicio:
            gerid.setdefault(cod, i)
            ultima = i
        else:
            fora.add(cod)
    return {"inicio": inicio, "gerid": gerid, "todos": todos, "fora": fora,
            "ultima": ultima, "vals": vals}


# ── 2. DECIDIR  +  3. AGIR ────────────────────────────────────────────────────

def processar_aba(aba, mapa, dvrs, limiar_ok, cabecalho_linha, estado, simular,
                  ignorar=frozenset()) -> dict:
    """Aplica as regras numa aba. `ignorar`: códigos que nunca devem ser adicionados."""
    verdes = set(estado.setdefault(aba.titulo, []))
    rel = {"adicionados": [], "verde": [], "desmarcados": [], "sem_hermes": []}

    # Cabeçalho da coluna G
    linha_cab = mapa["vals"][cabecalho_linha - 1] if len(mapa["vals"]) >= cabecalho_linha else []
    if len(linha_cab) < COL_DIAS or not str(linha_cab[COL_DIAS - 1]).strip():
        aba.escrever(cabecalho_linha, COL_DIAS, ["DIAS OFF"])
        aba.pintar(cabecalho_linha, COL_DIAS, COL_DIAS, COR_CABEC)

    # Linhas já existentes na área gerenciada
    for cod, linha in mapa["gerid"].items():
        d = dvrs.get(cod)
        if d is None:
            rel["sem_hermes"].append(cod)
            continue
        if d["offline"]:
            aba.escrever(linha, COL_DIAS, [int(d["dias"])])
            if cod in verdes:                          # caiu de novo antes de ser apagado
                aba.pintar(linha, 1, COL_DIAS, COR_VERMELHO)
                verdes.discard(cod)
                rel["desmarcados"].append(cod)
        elif cod not in verdes:                        # voltou -> verde
            aba.escrever(linha, COL_DIAS, ["ONLINE"])
            aba.pintar(linha, 1, COL_DIAS, COR_VERDE)
            verdes.add(cod)
            rel["verde"].append(cod)

    # Novos offline acima do limiar e ausentes da aba
    # (um DVR pode ter 2 chaves — '147A' e '147'; basta uma já estar na aba)
    chaves = {}
    for c, d in dvrs.items():
        chaves.setdefault(id(d), set()).add(c)
    bloqueados = mapa["todos"] | ignorar
    novos, vistos = [], set()
    for d in dvrs.values():
        if id(d) in vistos:
            continue
        vistos.add(id(d))
        if d["offline"] and limiar_ok(d["dias"]) and not (chaves[id(d)] & bloqueados):
            novos.append(d)
    novos.sort(key=lambda d: -d["dias"])
    linha = mapa["ultima"]
    if novos:
        aba.garantir_linhas(linha + len(novos))
    for d in novos:
        linha += 1
        n = linha - mapa["inicio"] + 1                 # mantém o padrão =ROW(Dn)-1
        aba.escrever(linha, 1, [
            f"=ROW(D{n})-1", codigo_planilha(d["codigo"]), d["nome"],
            d["bairro"], d["zona"], "", int(d["dias"]),
        ])
        aba.pintar(linha, 1, COL_DIAS, COR_VERMELHO)
        rel["adicionados"].append(f'{d["codigo"]} ({int(d["dias"])}d)')

    # Linha apagada pelo responsável sai do estado
    verdes &= set(mapa["gerid"])
    estado[aba.titulo] = sorted(verdes)

    if not simular:
        aba.aplicar()
    return rel


def salvar_xlsx(wb, caminho, tentativas=5, espera=60):
    """Grava no próprio arquivo (backup antes). Se estiver aberto no Excel, espera e tenta de novo."""
    shutil.copy2(caminho, os.path.splitext(caminho)[0] + ".bak.xlsx")
    for n in range(1, tentativas + 1):
        try:
            wb.save(caminho)
            log.info("Gravado em %s", caminho)
            return
        except PermissionError:
            log.warning("Arquivo aberto no Excel — feche-o (tentativa %d/%d, nova em %ds)",
                        n, tentativas, espera)
            if n < tentativas:
                time.sleep(espera)
    raise RuntimeError(f"Não foi possível gravar {caminho}: arquivo aberto no Excel")


# ── 4. RELATAR ────────────────────────────────────────────────────────────────

def relatar(titulo, rel):
    log.info("[%s] +%d adicionados | %d verdes | %d desmarcados | %d sem cadastro ativo no Hermes",
             titulo, len(rel["adicionados"]), len(rel["verde"]),
             len(rel["desmarcados"]), len(rel["sem_hermes"]))
    for k in ("adicionados", "verde", "desmarcados", "sem_hermes"):
        if rel[k]:
            log.info("   %-12s %s", k + ":", ", ".join(rel[k]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--simular", action="store_true", help="não grava nada, só relata")
    ap.add_argument("--xlsx", help="usa um .xlsx local em vez do Google Sheets")
    args = ap.parse_args()
    args.xlsx = args.xlsx or os.environ.get("PLANILHA_OFFLINE_XLSX") or None

    log.info("=== Agente planilha offline — início%s ===", " (SIMULAÇÃO)" if args.simular else "")
    try:
        dvrs = ler_hermes()
        log.info("Hermes: %d DVRs ativos, %d offline", len(dvrs), sum(d["offline"] for d in dvrs.values()))

        abas, wb = abrir_xlsx(args.xlsx) if args.xlsx else abrir_google()
        geral = next(a for a in abas if a.titulo.strip().upper() == ABA_GERAL)
        mais5 = next(a for a in abas if a.titulo.strip().upper().startswith(ABA_MAIS5_PREF))

        state_path = (os.path.splitext(args.xlsx)[0] + "_state.json") if args.xlsx else STATE_PATH
        try:
            with open(state_path, encoding="utf-8") as f:
                estado = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            estado = {}

        # GERAL: área gerenciada começa no título "DVRS OFFLINE..."; cabeçalho na linha 2
        m_geral = mapear_aba(geral, lambda r: str(r[0]).strip().upper().startswith(SECAO_OFFLINE))
        rel = processar_aba(geral, m_geral, dvrs, lambda d: d >= DIAS_GERAL, 2, estado, args.simular)
        relatar(geral.titulo, rel)

        # +5 DIAS: área gerenciada começa no cabeçalho (linha com "CÓDIGO")
        m_mais5 = mapear_aba(mais5, lambda r: len(r) >= COL_COD and norm_codigo(r[COL_COD - 1]) in ("CÓDIGO", "CODIGO"))
        rel = processar_aba(mais5, m_mais5, dvrs, lambda d: d > DIAS_MAIS_DE5, m_mais5["inicio"],
                            estado, args.simular, ignorar=m_geral["fora"])
        relatar(mais5.titulo, rel)

        if not args.simular:
            if wb is not None:
                salvar_xlsx(wb, args.xlsx)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(estado, f, ensure_ascii=False, indent=2)
        log.info("=== fim ===")
    except Exception:
        log.exception("Falha na execução do agente")
        sys.exit(1)


if __name__ == "__main__":
    main()
