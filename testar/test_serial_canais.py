# -*- coding: utf-8 -*-
"""Aprendizado de canais na serial_auto (troca de DVR) -- sem rede.
Rodar da raiz:  python testar/test_serial_canais.py"""
import os, sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from dvr_core import serial as S
from app import serial_auto as SA

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:58s} {info}")
    if not cond: falhas.append(nome)

# --- contagem a partir das respostas do equipamento ---
ch = '<VideoInputChannel version="1.0"><id>{0}</id></VideoInputChannel>'
lista8 = "<VideoInputChannelList>" + "".join(ch.format(i) for i in range(1, 9)) + "</VideoInputChannelList>"
ok(S.canais_do_xml_isapi(lista8) == 8, "ISAPI: 8 VideoInputChannel")
ok(S.canais_do_xml_isapi("<VideoInputChannelList></VideoInputChannelList>") == 0, "ISAPI: lista vazia -> 0")
proxy = "<InputProxyChannelList>" + '<InputProxyChannel version="2.0"><id>1</id></InputProxyChannel>' * 3 + "</InputProxyChannelList>"
ok(S.canais_do_xml_isapi(proxy) == 3, "ISAPI NVR: 3 InputProxyChannel")
ok(S.canais_do_xml_isapi(None) == 0, "ISAPI: sem texto -> 0")
ok(S.canais_do_count_info({"CurLocal": 8, "CurRemote": 4}) == 8, "RPC2 1025 - A: 8 analogicos (ignora 4 IP)")
ok(S.canais_do_count_info({"CurLocal": 0, "CurRemote": 8}) == 8, "RPC2 NVR 1025 - LPR: 0 analog -> 8 IP")
ok(S.canais_do_count_info(None) == 0, "RPC2: sem channelCountInfo -> 0")
ok(S.canais_ao_vivo("intelbras", "1.2.3.4", 8080, session_id=None) == 0, "RPC2 sem sessao -> 0 (nao grava)")
ok(S.canais_ao_vivo("hikvision", "1.2.3.4", 8080, auth_obj=None) == 0, "ISAPI sem auth -> 0 (nao grava)")

# --- troca de DVR ---
ok(not SA._dvr_trocado("DS-7208HGHI-M1 / T0820240101AAWR1", "DS-7208HGHI-M1/T0820240101AAWR1"),
   "so espacos no modelo do serial -> mesmo DVR")
ok(SA._dvr_trocado("iDS-7204HQHI-M1/S0420221118CCWRK9", "iDS-7208HGHI-M1/CVBS0820240717CCWRL5"),
   "2501: serial diferente -> trocado")
ok(not SA._dvr_trocado("", "iDS-7208HGHI-M1/CVBS08"), "primeiro serial (antigo vazio) -> nao e troca")

def row(serial="iDS-7204HQHI-M1/S0420221118CCWRK9", canais=4, det=4, tipo="dvr"):
    return {"numero_serie": serial, "canais": canais, "canais_detectados": det, "tipo_equipamento": tipo}
NOVO = "iDS-7208HGHI-M1/CVBS0820240717CCWRL5"

ok(SA._canais_a_aprender(row(), {"serial": NOVO, "canais": 8}) == 8, "2501: troca 4 -> 8 canais grava 8")
ok(SA._canais_a_aprender(row(), {"serial": row()["numero_serie"], "canais": 8}) == 0,
   "mesmo DVR com contagem diferente -> nao grava")
ok(SA._canais_a_aprender(row(canais=9, det=9), {"serial": row()["numero_serie"], "canais": 8}) == 0,
   "1025 - A (8 + 1 IP no cadastro), mesmo DVR -> intocado")
ok(SA._canais_a_aprender(row(), {"serial": NOVO, "canais": 0}) == 0, "troca mas leitura falhou -> nao grava")
ok(SA._canais_a_aprender(row(canais=8, det=8), {"serial": NOVO, "canais": 8}) == 0,
   "troca com a mesma quantidade -> nada a gravar")
ok(SA._canais_a_aprender(row(canais=8, det=4), {"serial": NOVO, "canais": 8}) == 8,
   "troca: canais_detectados defasado -> corrige")
ok(SA._canais_a_aprender(row(tipo="speed_dome"), {"serial": NOVO, "canais": 8}) == 0, "speed dome -> nunca")

# --- aviso de troca (app/troca_dvr.py) ---
from contextlib import nullcontext
from app import troca_dvr as T

ok(T.canais_novos(4, 8) == [5, 6, 7, 8], "4 -> 8: canais novos 5 a 8")
ok(T.canais_novos(8, 4) == [] and T.canais_novos(8, 8) == [], "menos ou iguais -> nenhum novo")
inop = [{"canal": 2, "nome": "Camera 02"}, {"canal": 7, "nome": "Camera 07"}, {"canal": 6, "nome": "Camera 06"}]
ok([i["canal"] for i in T.sem_camera_entre(inop, [5, 6, 7, 8])] == [6, 7],
   "sem video so entre os novos (canal 2 antigo fica fora)")
txt = T.texto_aviso("2501", "iDS-7204HQHI-M1/S", "iDS-7208HGHI-M1/CVBS", 4, 8, [5, 6, 7, 8],
                    [{"canal": 7, "nome": "Camera 07"}])
ok("DVR trocado: 2501" in txt and "Canais: 4 -> 8" in txt and "canal 7: Camera 07" in txt
   and "SEM CAMERA" in txt, "texto: troca, canais e canal sem video")
ok("nao conferido" in T.texto_aviso("x", "a", "b", 4, 8, [5], None), "texto: conferencia falhou -> avisa")
ok("MENOS canais" in T.texto_aviso("x", "a", "b", 8, 4, [], []), "texto: DVR novo com menos canais")
ok(T.botao_historico("2501")["inline_keyboard"][0][0]["callback_data"] == "addhist:2501", "botao addhist:<codigo>")
ok(T.botao_historico("X" * 70) is None, "codigo longo demais -> sem botao (limite 64 bytes)")


class ModFalso:
    SERIE_ISAPI, SERIE_ONVIF = ("hikvision", "jfl"), ("inpex",)
    def __init__(self): self.canais_pedidos = None
    def carregar_dvr(self, c): return {"ip": "1.2.3.4", "tipo": "hikvision", "usuario": "u", "fila_senhas": []}
    def porta_http_dvr(self, d, p): return p
    def ocupar_dvr(self, c, espera=0): return nullcontext()
    def _encerrar_sessoes_thread(self): pass
    def _pre_verificar_acesso(self, d, p): return {"status": "ok", "auth_obj": object()}
    def _grav_videoinput(self, ip, p, a, canais, tipo):
        self.canais_pedidos = canais
        return 5, [{"canal": 3, "nome": "Camera 03"}, {"canal": 8, "nome": "Camera 08"}]

enviados = []
T._admins = lambda: [111, 222]
T.enviar_mensagem_telegram = lambda chat, texto, reply_markup=None: enviados.append((chat, texto, reply_markup))
mf = ModFalso()
txt = T.avisar(mf, "2501", "iDS-7204HQHI-M1/S", "iDS-7208HGHI-M1/CVBS", 4, 8)
ok(mf.canais_pedidos == 8, "confere os 8 canais do DVR novo")
ok("canal 8: Camera 08" in txt and "canal 3" not in txt, "aviso: so o canal novo sem video (8)")
ok([e[0] for e in enviados] == [111, 222] and enviados[0][2]["inline_keyboard"], "enviado aos 2 admins com botao")

print()
if falhas:
    print(f"FALHAS: {len(falhas)}"); sys.exit(1)
print("Todos os testes passaram.")
