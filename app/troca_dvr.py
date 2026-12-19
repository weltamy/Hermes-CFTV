# -*- coding: utf-8 -*-
"""
troca_dvr.py -- aviso de DVR trocado com outra quantidade de canais (18/12/2026).

Chamado pela serial_auto quando ela grava canais novos (serial mudou = DVR trocado;
o cadastro e o stream ja foram atualizados la). Aqui:
  1. canais a mais em relacao ao cadastro antigo (o historico de imagens so tem os antigos);
  2. confere ao vivo quais desses estao sem video (nome "SEM CAMERA" ja fica de fora);
  3. avisa os admins no Telegram, com o botao "Adicionar ao historico", que o bot trata
     (`addhist:<codigo>` -> mesma previa Salvar/Cancelar do menu).
Nao renomeia nada: o operador confere e renomeia para SEM CAMERA.
"""
import logging
import sqlite3

from .database import conectar
from .telegram import enviar_mensagem_telegram

logger = logging.getLogger("hermes")

CALLBACK_HISTORICO = "addhist:"
_LIMITE_CALLBACK = 64          # bytes do callback_data no Telegram
_PORTA_PADRAO = 8080


def canais_novos(antes, depois) -> list:
    antes, depois = int(antes or 0), int(depois or 0)
    return list(range(antes + 1, depois + 1)) if depois > antes else []


def sem_camera_entre(inoperantes, novos) -> list:
    alvo = set(novos)
    return sorted((i for i in inoperantes if int(i["canal"]) in alvo), key=lambda i: int(i["canal"]))


def texto_aviso(codigo, modelo_antes, modelo_depois, antes, depois, novos, sem_camera) -> str:
    """sem_camera: lista [{canal, nome}] ou None (nao deu para conferir)."""
    linhas = [f"\U0001f504 DVR trocado: {codigo}",
              f"Modelo: {modelo_antes or '?'} -> {modelo_depois or '?'}",
              f"Canais: {antes} -> {depois} (cadastro e stream atualizados)"]
    if int(depois) < int(antes):
        linhas.append("Atencao: o DVR novo tem MENOS canais que o antigo.")
    if novos:
        linhas.append("Canais novos: " + ", ".join(map(str, novos)))
        if sem_camera is None:
            linhas.append("Video dos canais novos: nao conferido (ver no painel).")
        elif sem_camera:
            linhas.append("Sem video -- conferir e renomear para SEM CAMERA:")
            linhas += [f"  canal {i['canal']}: {i.get('nome') or '-'}" for i in sem_camera]
        else:
            linhas.append("Todos os canais novos com video.")
    linhas.append("Historico de imagens: adicione um print novo pelo botao.")
    return "\n".join(linhas)


def botao_historico(codigo):
    dado = f"{CALLBACK_HISTORICO}{codigo}"
    if len(dado.encode("utf-8")) > _LIMITE_CALLBACK:
        return None
    return {"inline_keyboard": [[{"text": "\U0001f4f8 Adicionar ao historico", "callback_data": dado}]]}


def _inoperantes_ao_vivo(mod, codigo, canais):
    """[{canal, nome}] sem video, ou None se nao deu para conferir (ONVIF, sem acesso)."""
    dvr = mod.carregar_dvr(codigo)
    if not dvr:
        return None
    tipo = dvr.get("tipo", "")
    if tipo in mod.SERIE_ONVIF:
        return None
    porta = mod.porta_http_dvr(dvr, _PORTA_PADRAO)
    with mod.ocupar_dvr(codigo, espera=60):
        try:
            if tipo in mod.SERIE_ISAPI:
                acesso = mod._pre_verificar_acesso(dvr, porta)
                if acesso.get("status") != "ok" or acesso.get("auth_obj") is None:
                    return None
                _, inop = mod._grav_videoinput(dvr["ip"], porta, acesso["auth_obj"], canais, tipo)
            else:
                _, inop = mod._grav_intelbras(dvr["ip"], porta, dvr.get("usuario"),
                                              dvr.get("fila_senhas"), canais)
            return inop
        finally:
            mod._encerrar_sessoes_thread()


def _admins() -> list:
    con = conectar(timeout=10)
    try:
        con.row_factory = sqlite3.Row
        return [r["telegram_user_id"] for r in con.execute(
            "SELECT telegram_user_id FROM access_users WHERE tipo = 'admin' AND ativo = 1")]
    finally:
        con.close()


def avisar(mod, codigo, modelo_antes, modelo_depois, antes, depois) -> str:
    """Monta e envia o aviso; devolve o texto (tambem vai para o log do worker)."""
    novos = canais_novos(antes, depois)
    sem_camera = []
    if novos:
        try:
            inop = _inoperantes_ao_vivo(mod, codigo, int(depois))
        except Exception as e:
            logger.warning("TrocaDVR: %s conferencia de video falhou: %s", codigo, e)
            inop = None
        sem_camera = None if inop is None else sem_camera_entre(inop, novos)
    texto = texto_aviso(codigo, modelo_antes, modelo_depois, antes, depois, novos, sem_camera)
    logger.info("TrocaDVR: %s", texto.replace("\n", " | "))
    try:
        destinos = _admins()
    except Exception as e:
        logger.error("TrocaDVR: %s sem lista de admins: %s", codigo, e)
        return texto
    markup = botao_historico(codigo)
    for chat_id in destinos:
        enviar_mensagem_telegram(chat_id, texto, reply_markup=markup)
    return texto
