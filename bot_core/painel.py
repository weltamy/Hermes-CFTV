# -*- coding: utf-8 -*-
"""bot_core/painel.py -- COMUNICACAO COM O PAINEL (aprendizado: so canais -- CLAUDE.md item 11)
(dividido do antigo bot.py em 27/11/2026; codigo sem alteracao)"""
from .base import (BytesIO, Image, MOSAICO_JPEG_Q, MOSAICO_SUBSAMPLING, PANEL_API_TOKEN, 
    PANEL_API_URL, PANEL_APPROVE_API_URL, PANEL_IMAGE_API_URL, PANEL_IMAGE_FILE_API_URL, 
    PANEL_IMAGE_LIST_API_URL, PANEL_REJECT_API_URL, PANEL_REQUEST_NOTIFS_URL, 
    PANEL_UPDATE_API_URL, base64, datetime, logging, requests)  # noqa: F401

# =============================================================================
# COMUNICAÇÃO COM O PAINEL
# =============================================================================

def registrar_solicitacao_no_painel(telegram_user_id: int, username: str, nome: str, setor: str):
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    payload = {
        "telegram_user_id": telegram_user_id,
        "username": username,
        "nome": nome,
        "setor": setor,
    }
    try:
        resp = requests.post(PANEL_API_URL, json=payload, headers=headers, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.Timeout:
        logging.error("Timeout ao conectar com painel.")
        return {"status": "erro_timeout"}
    except requests.exceptions.ConnectionError:
        logging.error("Erro de conexão com painel.")
        return {"status": "erro_conexao"}
    except Exception:
        logging.exception("Erro inesperado ao enviar solicitação.")
        return {"status": "erro"}


def aprovar_solicitacao_via_painel(request_id: int, tipo: str):
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    payload = {"request_id": request_id, "tipo": tipo}
    resp = requests.post(PANEL_APPROVE_API_URL, json=payload, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.json()


def rejeitar_solicitacao_via_painel(request_id: int):
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    payload = {"request_id": request_id}
    resp = requests.post(PANEL_REJECT_API_URL, json=payload, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.json()


def obter_notifs_solicitacao(request_id: int) -> list:
    """Busca os pares (admin_id, message_id) das notificações de uma solicitação.
    Usado para editar as mensagens dos demais admins após conclusão.
    """
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    try:
        resp = requests.get(
            f"{PANEL_REQUEST_NOTIFS_URL}/{request_id}/notifs",
            headers=headers, timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("notifs", []) if data.get("ok") else []
    except Exception as e:
        logging.warning("Falha ao obter notifs da solicitacao %s: %s", request_id, e)
        return []


# Aprendizado: o bot envia SOMENTE canais_detectados. Senha e tipo de stream
# sao exclusivos da thread serial_auto do painel (decisao de 25/09/2026, ver
# CLAUDE.md item 11) — por isso as chamadas passam None, None de proposito.
def enviar_aprendizado_para_painel(
    codigo: str,
    ip: str,
    senha_valida: str | None,
    tipo_stream_validado: str | None,
    modelo_detectado: str = "",
    canais_detectados: int | None = None,
):
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    payload = {
        "codigo": codigo,
        "ip": ip,
        "senha_valida": senha_valida or "",
        "tipo_stream_validado": tipo_stream_validado or "",
        "modelo_detectado": modelo_detectado or "",
        "canais_detectados": canais_detectados if canais_detectados is not None else "",
    }
    try:
        resp = requests.post(PANEL_UPDATE_API_URL, json=payload, headers=headers, timeout=20)
        resp.raise_for_status()
    except Exception as e:
        logging.exception("Falha ao atualizar aprendizado no painel: %s", e)


def salvar_imagem_no_painel(codigo: str, categoria: str, imagem: Image.Image, origem: str, overwrite: bool = False):
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    buffer = BytesIO()
    # Sem parametro o Pillow grava em quality=75 com 4:2:0, ou seja o mosaico que
    # sai bonito no Telegram era re-comprimido PIOR ao entrar no historico do
    # painel. Alinhado ao padrao do mosaico (q92, 4:4:4).
    imagem.save(buffer, format="JPEG", quality=MOSAICO_JPEG_Q,
                subsampling=MOSAICO_SUBSAMPLING, optimize=True)
    payload = {
        "codigo": codigo,
        "categoria": categoria,
        "imagem_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
        "nome_arquivo": f"cam1_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg",
        "origem": origem,
        "overwrite": overwrite,
    }
    try:
        resp = requests.post(PANEL_IMAGE_API_URL, json=payload, headers=headers, timeout=25)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logging.exception("Falha ao salvar imagem no painel: %s", e)
        return {"ok": False, "error": str(e)}


def consultar_imagens_no_painel(codigo: str, categoria: str) -> list[dict]:
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    try:
        resp = requests.get(
            PANEL_IMAGE_LIST_API_URL,
            params={"codigo": codigo, "categoria": categoria},
            headers=headers,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("ok"):
            return data.get("imagens", [])
        logging.warning("API /api/images retornou ok=False: %s", data)
        return []
    except Exception as e:
        logging.exception("Falha ao consultar imagens no painel: %s", e)
        return []


def baixar_imagem_do_painel(imagem_id: int) -> bytes | None:
    headers = {"X-Panel-Token": PANEL_API_TOKEN}
    url = f"{PANEL_IMAGE_FILE_API_URL}/{imagem_id}/file"
    try:
        resp = requests.get(url, headers=headers, timeout=20)
        resp.raise_for_status()
        return resp.content
    except Exception as e:
        logging.exception("Falha ao baixar imagem id=%s do painel: %s", imagem_id, e)
        return None
