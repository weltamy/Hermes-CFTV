# -*- coding: utf-8 -*-
"""bot_core/topologia.py -- TOPOLOGIA: telas do bot (mapa, DVR, canal ao vivo)

Modulo com acesso proprio: admin sempre; demais so com "Topologia: Sim" em Usuarios (Bot) no
painel (access_control.topologia_user_ids). So leitura: o croqui e editado no painel.
A navegacao troca a foto na mesma mensagem. Callbacks:
  topo:mapa | topo:prob | topo:d:<code> | topo:c:<code>:<ch> | topo:all:<code> | topo:noc:<code>"""
import re

from .base import (BytesIO, ContextTypes, GLOBAL_TO_PER_CH, InlineKeyboardButton, InlineKeyboardMarkup,
    asyncio, datetime, logging)
from telegram import InputMediaPhoto
from telegram.error import BadRequest
from .busca import (normalizar_codigo)
from .imagem import (capturar_canal_com_tipos_e_senhas, dvr_online, montar_fila_senhas, obter_tipos_teste)
from .painel import (consultar_topologia)
from .print_vivo import (processar_dvr)
from .noturna import (processar_verificar_noturna)
from .topologia_mapa import (cameras_do_dvr, desenhar_dvr, desenhar_mapa, eh_guarita, eh_nvr, hora_status,
    qtd_sem_sinal, rotulo, sentido, status_camera, status_dvr, status_monitor, texto_status)

SEM_PERMISSAO = "⛔ A Topologia não está liberada para você. Peça a um administrador do painel."
PAINEL_FORA = "❌ Não foi possível carregar a Topologia. O painel não respondeu."
ICONE = {"ok": "", "off": "🔴", "alerta": "⚠️", "nd": "⚪"}
FILTRO_CANAL = "scale=1280:720"
TIMEOUT_CANAL = GLOBAL_TO_PER_CH * 3
MAX_LINHAS_MAPA, MAX_LINHAS_PROBLEMA = 5, 12     # a legenda do Telegram tem teto de 1024 caracteres
POR_LINHA = 4


def pode_ver_topologia(context: ContextTypes.DEFAULT_TYPE, user) -> bool:
    liberados = context.bot_data.get("access_control", {}).get("topologia_user_ids", set())
    return bool(user and user.id in liberados)


# ── textos e teclados ───────────────────────────────────────────────────────

def _botao(texto: str, callback: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(texto.strip(), callback_data=callback)


def _botao_dvr(dados: dict, code: str) -> InlineKeyboardButton:
    return _botao(f"{ICONE[status_dvr(dados, code)]} {rotulo(code)}", f"topo:d:{code}")


def _em_linhas(botoes: list, n: int = POR_LINHA) -> list[list]:
    return [botoes[i:i + n] for i in range(0, len(botoes), n)]


def _ordem(dados: dict) -> list[str]:
    """DVRs por prefixo e letra (1025-A, B... 1024-A...), depois LPR e guaritas."""
    codes = [d["code"] for d in dados["itens"]]
    prefixos = list(dict.fromkeys(c.split("-")[0] for c in codes))
    return sorted(codes, key=lambda c: (eh_guarita(c), eh_nvr(c), prefixos.index(c.split("-")[0]), c))


def _com_problema(dados: dict) -> list[str]:
    ruins = [c for c in _ordem(dados) if status_dvr(dados, c) != "ok"]
    return sorted(ruins, key=lambda c: ("off", "alerta", "nd").index(status_dvr(dados, c)))


def _linha_problema(dados: dict, code: str) -> str:
    texto = texto_status(dados, code)
    if status_monitor(dados, code) == "ok" and qtd_sem_sinal(dados, code):
        postes = {c["ch"]: c.get("poste") for c in cameras_do_dvr(dados, code)}
        canais = dados["dvrs"][code].get("sem_sinal") or []
        if canais:
            texto = "sem sinal " + ", ".join(
                f"CH {n}" + (f" (poste {postes[n]})" if str(postes.get(n)).isdigit() else "") for n in canais[:4])
            texto += f" +{len(canais) - 4}" if len(canais) > 4 else ""
    return f"{ICONE[status_dvr(dados, code)]} {rotulo(code)}: {texto}"


def montar_tela_mapa(dados: dict, so_problema: bool = False):
    """(legenda, teclado) do mapa geral."""
    estados = [status_dvr(dados, c) for c in _ordem(dados)]
    ruins = _com_problema(dados)
    n_cam = sum(qtd_sem_sinal(dados, c) for c in dados["dvrs"])
    linhas = [f"🗺 {dados.get('titulo') or 'Topologia'}",
              f"✅ {estados.count('ok')} online · ⚠️ {estados.count('alerta')} alerta · 🔴 {estados.count('off')} offline"
              + (f" · ⚪ {estados.count('nd')} sem dados" if "nd" in estados else "")]
    if n_cam:
        linhas.append(f"📷 {n_cam} câmera{'s' if n_cam > 1 else ''} sem sinal")
    teto = MAX_LINHAS_PROBLEMA if so_problema else MAX_LINHAS_MAPA
    linhas += [_linha_problema(dados, c) for c in ruins[:teto]]
    if len(ruins) > teto:
        linhas.append(f"… e mais {len(ruins) - teto}")
    if so_problema and not ruins:
        linhas.append("Nenhum DVR com problema.")
    linhas.append(f"Status de {hora_status(dados)}. Toque no DVR para ver as câmeras.")

    codes = ruins if so_problema else _ordem(dados)
    normais = [_botao_dvr(dados, c) for c in codes if not eh_guarita(c)]
    guaritas = [_botao_dvr(dados, c) for c in codes if eh_guarita(c)]
    teclado = _em_linhas(normais) + _em_linhas(guaritas, 2)
    teclado.append([_botao("🗺 Todos", "topo:mapa") if so_problema else _botao("⚠️ Só com problema", "topo:prob"),
                    _botao("🔄 Atualizar", "topo:prob" if so_problema else "topo:mapa")])
    return "\n".join(linhas), InlineKeyboardMarkup(teclado)


def _linhas_switch(dados: dict, item: dict) -> list[str]:
    ips = [ip for ip in re.split(r"[/,;\s]+", item.get("switch") or "") if ip]
    saida = []
    for ip in ips:
        sw = dados["switches"].get(ip)
        saida.append(f"Switch {ip}" + ("" if sw is None else " (online)" if sw.get("online") else " (sem resposta)"))
    return saida


def montar_tela_dvr(dados: dict, item: dict):
    code, e = item["code"], dados["dvrs"].get(item["code"]) or {}
    cams = cameras_do_dvr(dados, code)
    rack = "" if eh_guarita(code) else " · " + item.get("rack", "").replace("RACK", "Rack")
    linhas = [f"{ICONE[status_dvr(dados, code)]} {rotulo(code)}{rack}".strip(), texto_status(dados, code)]
    if e.get("offline_desde") and status_dvr(dados, code) == "off":
        linhas.append(f"Offline desde {e['offline_desde'][:16]}")
    linhas += [f"IP {e.get('ip') or item.get('ip')}", *_linhas_switch(dados, item)]
    teclado = []
    if e.get("encontrado"):
        linhas.append("Toque no canal para ver a foto do momento.")
        teclado = _em_linhas([_botao(f"{'⚠️' if status_camera(dados, c) else ''} CH {c['ch']}",
                                     f"topo:c:{code}:{c['ch']}") for c in cams])
        teclado.append([_botao("Print ao vivo (todos)", f"topo:all:{code}"),
                        _botao("Imagem noturna", f"topo:noc:{code}")])
    ordem = _ordem(dados)
    i = ordem.index(code)
    if len(ordem) > 1:
        ant, prox = ordem[i - 1], ordem[(i + 1) % len(ordem)]
        teclado.append([_botao(f"‹ {rotulo(ant)}", f"topo:d:{ant}"), _botao(f"{rotulo(prox)} ›", f"topo:d:{prox}")])
    teclado.append([_botao("⬅️ Mapa", "topo:mapa")])
    return "\n".join(linhas), InlineKeyboardMarkup(teclado)


def montar_tela_canal(dados: dict, cam: dict, nota: str):
    code = cam["dvr"]
    cams = cameras_do_dvr(dados, code)
    poste = str(cam.get("poste") or "")
    lugar = f" · poste {poste}" if poste.isdigit() else ""
    linhas = [f"📷 {rotulo(code)} · CH {cam['ch']}{lugar}"]
    if not eh_guarita(code):
        linhas.append(sentido(cam))
    linhas.append(nota)
    teclado = [[_botao("🔄 Outra foto", f"topo:c:{code}:{cam['ch']}")]]
    if len(cams) > 1:
        i = cams.index(cam)
        ant, prox = cams[i - 1], cams[(i + 1) % len(cams)]
        teclado.append([_botao(f"‹ CH {ant['ch']}", f"topo:c:{code}:{ant['ch']}"),
                        _botao(f"CH {prox['ch']} ›", f"topo:c:{code}:{prox['ch']}")])
    teclado.append([_botao(f"⬅️ {rotulo(code)}", f"topo:d:{code}")])
    return "\n".join(linhas), InlineKeyboardMarkup(teclado)


# ── telegram ────────────────────────────────────────────────────────────────

async def _trocar_foto(query, foto: BytesIO, legenda: str, teclado) -> None:
    try:
        await query.edit_message_media(InputMediaPhoto(foto, caption=legenda), reply_markup=teclado)
    except BadRequest as e:
        if "not modified" in str(e).lower():
            return
        logging.warning("topologia: nao deu para trocar a foto (%s); enviando outra mensagem", e)
        foto.seek(0)
        await query.message.reply_photo(photo=foto, caption=legenda, reply_markup=teclado)


async def _trocar_legenda(query, legenda: str, teclado=None) -> None:
    try:
        await query.edit_message_caption(caption=legenda, reply_markup=teclado)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning("topologia: nao deu para trocar a legenda (%s)", e)


async def abrir_topologia(query, context: ContextTypes.DEFAULT_TYPE, user) -> None:
    """Botao do menu: manda o mapa numa mensagem nova."""
    if not pode_ver_topologia(context, user):
        await query.message.reply_text(SEM_PERMISSAO)
        return
    dados = await asyncio.to_thread(consultar_topologia)
    if not dados:
        await query.message.reply_text(PAINEL_FORA)
        return
    legenda, teclado = montar_tela_mapa(dados)
    foto = await asyncio.to_thread(desenhar_mapa, dados)
    await query.message.reply_photo(photo=foto, caption=legenda, reply_markup=teclado)


async def tratar_topologia(query, context: ContextTypes.DEFAULT_TYPE, user) -> None:
    """Callbacks topo:*. Permissao conferida a cada toque (pode ter sido retirada no painel)."""
    if not pode_ver_topologia(context, user):
        await query.message.reply_text(SEM_PERMISSAO)
        return
    dados = await asyncio.to_thread(consultar_topologia)
    if not dados:
        await query.message.reply_text(PAINEL_FORA)
        return

    acao, _, resto = query.data.removeprefix("topo:").partition(":")
    if acao in ("mapa", "prob"):
        legenda, teclado = montar_tela_mapa(dados, so_problema=acao == "prob")
        await _trocar_foto(query, await asyncio.to_thread(desenhar_mapa, dados), legenda, teclado)
        return

    code, _, canal = resto.partition(":")
    item = next((d for d in dados["itens"] if d["code"] == code), None)
    if not item:
        await query.message.reply_text("❌ Este DVR não está mais no croqui. Abra a Topologia de novo.")
        return
    if acao == "d":
        legenda, teclado = montar_tela_dvr(dados, item)
        await _trocar_foto(query, await asyncio.to_thread(desenhar_dvr, dados, item), legenda, teclado)
        return

    chave, dvr = _cadastro(context, dados, code)
    if not dvr:
        await query.message.reply_text(f"❌ {rotulo(code)} não está no cadastro ativo do Hermes.")
    elif acao == "all":
        await processar_dvr(query, context, chave, dvr)
    elif acao == "noc":
        await processar_verificar_noturna(query, context, chave, dvr)
    elif acao == "c":
        cam = next((c for c in cameras_do_dvr(dados, code) if str(c["ch"]) == canal), None)
        if cam:
            await _mostrar_canal(query, context, dados, cam, dvr)
        else:
            await query.message.reply_text(f"❌ CH {canal} não está mais no croqui de {rotulo(code)}.")


def _cadastro(context, dados: dict, code: str):
    """(chave, dvr) do cadastro do bot pelo codigo que o painel casou com o croqui."""
    codigo = normalizar_codigo((dados["dvrs"].get(code) or {}).get("codigo"))
    for chave, d in context.bot_data["dvrs"].items():
        if codigo and normalizar_codigo(d.get("codigo_original") or chave) == codigo:
            return chave, d
    return None, None


async def _mostrar_canal(query, context, dados: dict, cam: dict, dvr: dict) -> None:
    await _trocar_legenda(query, f"📷 Capturando {rotulo(cam['dvr'])} · CH {cam['ch']}…")
    imagem, motivo = None, "timeout"
    try:
        async with asyncio.timeout(TIMEOUT_CANAL):
            if await asyncio.to_thread(dvr_online, dvr["ip"], int(dvr.get("rtsp_port") or 554)):
                imagem, motivo, _s, _t = await asyncio.to_thread(
                    capturar_canal_com_tipos_e_senhas, dvr, cam["ch"], normalizar_codigo(cam["dvr"]),
                    dvr.get("usuario_login") or context.bot_data.get("global_user", "admin"),
                    montar_fila_senhas(dvr, context.bot_data.get("global_passwords", [])),
                    obter_tipos_teste(dvr), FILTRO_CANAL)
            else:
                motivo = "offline"
    except asyncio.TimeoutError:
        logging.warning("topologia: timeout em %s CH %s", cam["dvr"], cam["ch"])
    if imagem is None:
        nota = {"offline": "❌ DVR offline.", "auth_fail": "❌ Senha recusada pelo DVR.",
                "timeout": "⏱ O DVR demorou para responder. Tente de novo."}.get(
                    motivo, "❌ Não foi possível capturar este canal.")
        if status_camera(dados, cam) == "semsinal" and motivo in ("timeout", "fail"):
            nota = "⚠️ Câmera sem sinal no DVR: não há imagem para mostrar."
        legenda, teclado = montar_tela_canal(dados, cam, nota)
        # volta ao esquema do DVR: a foto na tela pode ser de outro canal
        item = next(d for d in dados["itens"] if d["code"] == cam["dvr"])
        await _trocar_foto(query, await asyncio.to_thread(desenhar_dvr, dados, item), legenda, teclado)
        return
    buf = BytesIO()
    imagem.save(buf, format="JPEG", quality=90)
    buf.seek(0)
    legenda, teclado = montar_tela_canal(dados, cam, datetime.now().strftime("%d/%m/%Y %H:%M"))
    await _trocar_foto(query, buf, legenda, teclado)
