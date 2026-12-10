"""
exportar.py — Geração de arquivos Excel para exportação dos relatórios Hermes.

Cada função recebe os dados já computados pela rota principal e retorna
um objeto BytesIO com o .xlsx pronto para ser enviado ao cliente.
"""

import io
from datetime import datetime

try:
    import openpyxl
    from openpyxl.styles import (Font, PatternFill, Alignment,
                                  Border, Side, numbers)
    from openpyxl.utils import get_column_letter
    OPENPYXL_OK = True
except ImportError:
    OPENPYXL_OK = False


# ---------------------------------------------------------------------------
# Helpers de estilo
# ---------------------------------------------------------------------------

_HEADER_FILL   = PatternFill("solid", fgColor="1E3A5F")
_HEADER_FONT   = Font(bold=True, color="FFFFFF", size=10)
_ALT_FILL      = PatternFill("solid", fgColor="F0F4FA")
_BORDER_SIDE   = Side(style="thin", color="D1D5DB")
_THIN_BORDER   = Border(
    left=_BORDER_SIDE, right=_BORDER_SIDE,
    top=_BORDER_SIDE,  bottom=_BORDER_SIDE
)
_WARN_FILL     = PatternFill("solid", fgColor="FEF3C7")
_DANGER_FILL   = PatternFill("solid", fgColor="FEE2E2")
_OK_FILL       = PatternFill("solid", fgColor="DCFCE7")


def _rotulo(texto):
    """Troca Zona/Bairro/Cliente pelos rotulos da instalacao (unidades.rotulos)."""
    import hermes_config as _hc
    r = _hc.rotulos()
    mapa = {"Zona": r["zona"], "Zonas": r["zonas"], "Bairro": r["bairro"],
            "Bairros": r["bairros"], "Cliente": r["cliente"], "Clientes": r["clientes"]}
    return " ".join(mapa.get(p, p) for p in str(texto).split(" "))


def _sheet_header(ws, colunas):
    """Escreve a linha de cabeçalho formatada."""
    ws.append([_rotulo(c) for c in colunas])
    for cell in ws[1]:
        cell.font      = _HEADER_FONT
        cell.fill      = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border    = _THIN_BORDER
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"


def _auto_width(ws, min_w=10, max_w=45):
    """Ajusta largura das colunas pelo conteúdo."""
    for col in ws.columns:
        length = max(
            len(str(cell.value or "")) for cell in col
        )
        ws.column_dimensions[col[0].column_letter].width = min(
            max(length + 2, min_w), max_w
        )


def _estilo_linha(ws, row_idx, fill=None):
    for cell in ws[row_idx]:
        cell.border    = _THIN_BORDER
        cell.alignment = Alignment(vertical="center")
        if fill:
            cell.fill = fill
        elif row_idx % 2 == 0:
            cell.fill = _ALT_FILL


def _rodape(ws, tipo, now_str):
    ws.append([])
    ws.append([f"Gerado em: {now_str}  |  Hermes — Relatório: {tipo}"])


def _new_wb(titulo):
    wb = openpyxl.Workbook()
    wb.properties.title   = titulo
    wb.properties.creator = "Hermes CFTV"
    return wb


# ---------------------------------------------------------------------------
# Disponibilidade
# ---------------------------------------------------------------------------

def gerar_disponibilidade(offline_24h, zona_rows, now_str):
    wb = _new_wb("Disponibilidade")
    ws = wb.active
    ws.title = "DVRs Offline"

    cols = ["Código", "Local", "Zona", "Bairro", "IP",
            "Status", "Offline desde", "Horas offline",
            "Sub-estado", "Observação", "Tipo de falha"]
    _sheet_header(ws, cols)

    for i, r in enumerate(offline_24h, 2):
        horas = r.get("horas", 0)
        ws.append([
            r.get("codigo"), r.get("nome_local"), r.get("zona"),
            r.get("bairro"), r.get("ip"), r.get("status"),
            r.get("offline_desde"), horas,
            r.get("sub_estado"), r.get("observacao"), r.get("tipo_falha"),
        ])
        fill = _DANGER_FILL if horas >= 48 else _WARN_FILL if horas >= 24 else None
        _estilo_linha(ws, i, fill)

    _auto_width(ws)
    _rodape(ws, "Disponibilidade", now_str)

    if zona_rows:
        ws2 = wb.create_sheet(_rotulo("Por Zona")[:31])
        _sheet_header(ws2, ["Zona", "Total", "Online", "Inacessíveis", "Disponibilidade %"])
        for i, r in enumerate(zona_rows, 2):
            ws2.append([
                r.get("zona"), r.get("total"), r.get("online"),
                r.get("inacessiveis"), r.get("pct"),
            ])
            _estilo_linha(ws2, i)
        _auto_width(ws2)

    return _to_bytes(wb)


# ---------------------------------------------------------------------------
# Câmeras
# ---------------------------------------------------------------------------

_GRAV_FILL = {
    "CRITICO":     _DANGER_FILL,
    "ALERTA":      _WARN_FILL,
    "CONFORME":    _OK_FILL,
    "REGULAR":     None,
    "EM_FORMACAO": None,
    "SEM_DADOS":   None,
    "N/A":         None,
}

_GRAV_ROTULO = {
    "CONFORME": "Conforme", "REGULAR": "Regular", "ALERTA": "Alerta",
    "CRITICO": "Crítico", "EM_FORMACAO": "Em formação",
    "SEM_DADOS": "Sem dados", "N/A": "N/A",
}


def _aba_gravacao(wb, rows_grav, zonas_grav, trend_grav, meta_dias=30):
    """
    Abas de disponibilidade de gravacoes, anexadas a planilha de Cameras.

    `dias` de equipamento nao medido sai em branco, nao como -1: planilha que
    vai para secretaria nao pode ter sentinela tecnica no meio dos numeros.
    """
    if not rows_grav:
        return

    ws = wb.create_sheet("Disponibilidade Gravações")
    _sheet_header(ws, [
        "Código", "Local", "Zona", "Dias de gravação", "Pior canal",
        "Classe", "Projetado", "Dias projetados", "Piso da janela",
        "Gravando desde", "HD (GB)", "Uso HD %", "Medido em", "Motivo",
    ])

    for i, r in enumerate(rows_grav, 2):
        dias  = r.get("dias", -1)
        dmin  = r.get("dias_min", -1)
        efet  = r.get("dias_efetivo", -1)
        proj  = bool(r.get("projetado"))
        ws.append([
            r.get("codigo"), r.get("nome_local"), r.get("zona"),
            dias if dias >= 0 else None,
            dmin if dmin >= 0 else None,
            _GRAV_ROTULO.get(r.get("classe"), r.get("classe")),
            "sim" if proj else "",
            efet if (proj and efet >= 0) else None,
            "sim" if r.get("aprox") else "",
            r.get("desde") or "",
            round(float(r.get("hd_gb") or 0), 1) or None,
            round(float(r.get("hd_uso") or 0), 1),
            r.get("verificado_em") or "",
            r.get("motivo") or "",
        ])
        _estilo_linha(ws, i, _GRAV_FILL.get(r.get("classe")))

    _auto_width(ws)
    _rodape(ws, f"Disponibilidade de Gravações (meta {meta_dias} dias)",
            datetime.now().strftime("%d/%m/%Y %H:%M"))

    if zonas_grav:
        ws2 = wb.create_sheet(_rotulo("Gravação por Zona")[:31])
        _sheet_header(ws2, ["Zona", "Retenção média (dias)", "Equipamentos medidos",
                            "Críticos", "Alerta", "% da meta"])
        for i, z in enumerate(zonas_grav, 2):
            ws2.append([z.get("zona"), z.get("media"), z.get("n"),
                        z.get("criticos"), z.get("alerta"), z.get("pct")])
            fill = (_DANGER_FILL if (z.get("media") or 0) <= 10 else
                    _WARN_FILL if (z.get("media") or 0) <= 20 else None)
            _estilo_linha(ws2, i, fill)
        _auto_width(ws2)

    if trend_grav:
        ws3 = wb.create_sheet("Queda de Retenção")
        _sheet_header(ws3, ["Código", "Local", "Zona", "Antes (dias)",
                            "Hoje (dias)", "Variação", "Medido em", "Classe"])
        for i, r in enumerate(trend_grav, 2):
            ws3.append([
                r.get("codigo"), r.get("nome_local"), r.get("zona"),
                r.get("antes"), r.get("agora"), r.get("variacao"),
                r.get("dia_antes"),
                _GRAV_ROTULO.get(r.get("classe"), r.get("classe")),
            ])
            var = int(r.get("variacao") or 0)
            fill = _DANGER_FILL if var <= -15 else _WARN_FILL if var <= -5 else None
            _estilo_linha(ws3, i, fill)
        _auto_width(ws3)


def gerar_cameras(rows_cam, now_str, grav=None, meta_dias=30):
    wb = _new_wb("Câmeras com Falha")
    ws = wb.active
    ws.title = "Câmeras com Falha"

    cols = ["Código", "Local", "Zona", "Bairro", "IP", "Status",
            "Canais total", "Canais ativos", "Câm. sem sinal",
            "Desconfigrados", "Intermitentes", "Verificado em"]
    _sheet_header(ws, cols)

    for i, r in enumerate(rows_cam, 2):
        ws.append([
            r.get("codigo"), r.get("nome_local"), r.get("zona"),
            r.get("bairro"), r.get("ip"), r.get("status"),
            r.get("canais_total"), r.get("canais_ativos"),
            r.get("cameras_sem_sinal"),
            r.get("canais_desconfig"), r.get("canais_intermitentes"),
            r.get("verificado_em"),
        ])
        sem_sinal = int(r.get("cameras_sem_sinal") or 0)
        fill = _DANGER_FILL if sem_sinal >= 3 else _WARN_FILL if sem_sinal >= 1 else None
        _estilo_linha(ws, i, fill)

    _auto_width(ws)
    _rodape(ws, "Câmeras", now_str)

    # Abas de disponibilidade de gravacoes (mesmo botao de export da pagina)
    if grav:
        _aba_gravacao(wb, grav.get("rank_grav") or [],
                      grav.get("grav_zonas") or [],
                      grav.get("grav_trend") or [], meta_dias)

    return _to_bytes(wb)


# ---------------------------------------------------------------------------
# Manutenção
# ---------------------------------------------------------------------------

def gerar_manutencao(rows, now_str):
    wb = _new_wb("Manutenção Aberta")
    ws = wb.active
    ws.title = "Manutenção Aberta"

    cols = ["Código", "Local", "Zona", "Bairro", "IP",
            "Canal", "Aberto em", "Horas aberto",
            "Status", "Agendado para", "Observação"]
    _sheet_header(ws, cols)

    STATUS_FILL = {
        "pendente":   _DANGER_FILL,
        "programado": _WARN_FILL,
        "concluido":  _OK_FILL,
    }
    for i, r in enumerate(rows, 2):
        ws.append([
            r.get("codigo"), r.get("nome_local"), r.get("zona"),
            r.get("bairro"), r.get("ip"),
            r.get("canal"), r.get("dt_inicio"),
            r.get("duracao_aberto"),
            r.get("status_atend"), r.get("dt_agendamento"),
            r.get("observacao"),
        ])
        fill = STATUS_FILL.get(str(r.get("status_atend") or "").lower())
        _estilo_linha(ws, i, fill)

    _auto_width(ws)
    _rodape(ws, "Manutenção", now_str)
    return _to_bytes(wb)


# ---------------------------------------------------------------------------
# Equipamentos
# ---------------------------------------------------------------------------

def gerar_equipamentos(rows_eq, alertas_hd, now_str):
    wb = _new_wb("Equipamentos")
    ws = wb.active
    ws.title = "Equipamentos"

    cols = ["Código", "Local", "Zona", "Bairro",
            "Modelo", "Fabricante", "Canais",
            "Firmware", "Serial",
            "HD (GB)", "HD livre (GB)", "HD uso %", "Status HD",
            "Status monitor", "Verificado em"]
    _sheet_header(ws, cols)

    for i, r in enumerate(rows_eq, 2):
        ws.append([
            r.get("codigo"), r.get("nome_local"), r.get("zona"), r.get("bairro"),
            r.get("modelo"), r.get("tipo_stream"), r.get("canais"),
            r.get("firmware"), r.get("serial"),
            r.get("hd_capacidade_gb"), r.get("hd_livre_gb"), r.get("hd_uso_pct"),
            r.get("hd_status"), r.get("mon_status"), r.get("verificado_em"),
        ])
        fill = _WARN_FILL if r.get("hd_alerta") else None
        _estilo_linha(ws, i, fill)

    _auto_width(ws)

    if alertas_hd:
        ws2 = wb.create_sheet("Alertas HD")
        _sheet_header(ws2, ["Código", "Local", "Zona", "Modelo",
                             "HD (GB)", "HD uso %", "Status HD", "Verificado em"])
        for i, r in enumerate(alertas_hd, 2):
            ws2.append([
                r.get("codigo"), r.get("nome_local"), r.get("zona"), r.get("modelo"),
                r.get("hd_capacidade_gb"), r.get("hd_uso_pct"),
                r.get("hd_status"), r.get("verificado_em"),
            ])
            _estilo_linha(ws2, i, _WARN_FILL)
        _auto_width(ws2)

    _rodape(ws, "Equipamentos", now_str)
    return _to_bytes(wb)


# ---------------------------------------------------------------------------
# Prioridade de Atendimento (interferencia)
# ---------------------------------------------------------------------------

def gerar_interferencia(rows_int, now_str):
    wb = _new_wb("Prioridade de Atendimento")
    ws = wb.active
    ws.title = "Prioridade de Atendimento"

    cols = ["Rank", "Código", "Local", "Zona", "Bairro",
            "Status", "Câm. sem sinal", "Desconfigrados",
            "Intermitentes", "Score", "Verificado em"]
    _sheet_header(ws, cols)

    for i, r in enumerate(rows_int, 2):
        score = int(r.get("score_int") or 0)
        ws.append([
            i - 1,
            r.get("codigo"), r.get("nome_local"), r.get("zona"), r.get("bairro"),
            r.get("status"),
            r.get("cameras_sem_sinal"), r.get("canais_desconfig_n"),
            r.get("canais_interm_n"), score, r.get("verificado_em"),
        ])
        fill = _DANGER_FILL if score >= 6 else _WARN_FILL if score >= 3 else None
        _estilo_linha(ws, i, fill)

    _auto_width(ws)
    _rodape(ws, "Prioridade de Atendimento", now_str)
    return _to_bytes(wb)


# ---------------------------------------------------------------------------
# Interno
# ---------------------------------------------------------------------------

def _to_bytes(wb):
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
