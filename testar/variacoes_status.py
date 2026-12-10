# -*- coding: utf-8 -*-
"""
Variacoes sinteticas das fixtures REAIS para cobrir todos os ramos de status
do monitorar() (HD com erro, sem HD, relogio errado, gravacao, falha de auth,
offline herdando ERRO DE HD...). Usado so para COMPARAR duas versoes do
codigo (referencia x atual): o resultado nao precisa bater com um DVR real,
precisa ser IGUAL nas duas.
    python testar/fixtures_dvr.py resultados saida.json testar/variacoes_status.py
"""
import base64, copy, json, os, re


def variacoes(DIR):
    def carregar(nome):
        return json.load(open(os.path.join(DIR, nome), encoding="utf-8"))

    def troca_corpo(fx, rota, fn):
        for t in fx["trocas"]:
            if rota in t["req"] and "corpo_b64" in t:
                txt = base64.b64decode(t["corpo_b64"]).decode("utf-8")
                t["corpo_b64"] = base64.b64encode(fn(txt).encode("utf-8")).decode()
        return fx

    def v(base, nome, kwargs=None, mut=None):
        fx = copy.deepcopy(carregar(base))
        if mut:
            r = mut(fx)                      # pode alterar no lugar e devolver outra coisa
            fx = r if isinstance(r, dict) else fx
        if kwargs:
            fx["kwargs"] = kwargs
        return (f"VAR_{nome}", fx)

    hik, intel = "482__monitorar.json", "1024_A__monitorar.json"
    H, I = carregar(hik), carregar(intel)
    sonda401 = H["trocas"][0]                       # 401 + Digest realm: e um Hikvision
    l1, l2 = I["trocas"][0], I["trocas"][1]         # desafio RPC2 / login ok
    l2f = copy.deepcopy(l2); l2f["corpo_b64"] = base64.b64encode(
        base64.b64decode(l2["corpo_b64"]).replace(b'"result":true', b'"result":false')).decode()
    nao_dvr = {"req": "GET /", "status": 404, "headers": {"Content-Type": "text/html"},
               "corpo_b64": base64.b64encode(b"<html>not found</html>").decode(), "encoding": "utf-8"}

    onv = "4185_X__monitorar.json"
    fault_onvif = {"req": "POST /onvif/device_service", "status": 400,
                   "headers": {"Content-Type": "application/soap+xml"},
                   "corpo_b64": base64.b64encode(
                       b'<?xml version="1.0"?><SOAP-ENV:Envelope xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope">'
                       b'<SOAP-ENV:Body><SOAP-ENV:Fault><SOAP-ENV:Code><SOAP-ENV:Value>SOAP-ENV:Sender</SOAP-ENV:Value>'
                       b'<SOAP-ENV:Subcode><SOAP-ENV:Value>ter:NotAuthorized</SOAP-ENV:Value></SOAP-ENV:Subcode></SOAP-ENV:Code>'
                       b'<SOAP-ENV:Reason><SOAP-ENV:Text>Sender not Authorized</SOAP-ENV:Text></SOAP-ENV:Reason>'
                       b'</SOAP-ENV:Fault></SOAP-ENV:Body></SOAP-ENV:Envelope>').decode(), "encoding": "utf-8"}

    def com_trocas(trocas, pings=None):
        def m(f):
            f["trocas"] = copy.deepcopy(trocas)
            if pings is not None:
                f["pings"] = copy.deepcopy(pings)
            return f
        return m

    def sem_device(t):
        d = json.loads(t); d["params"]["device"] = []; return json.dumps(d)
    off_rtsp = "4313__monitorar.json"        # 8080 e 80 sem resposta, RTSP ok
    out = [
        # HD (ISAPI)
        v(hik, "hik_hd_erro",  mut=lambda f: troca_corpo(f, "Storage", lambda t: t.replace("<status>ok</status>", "<status>error</status>"))),
        v(hik, "hik_hd_vazio", mut=lambda f: troca_corpo(f, "Storage", lambda t: re.sub(r"<hdd .*</hdd>", "", t, flags=re.S))),
        v(hik, "hik_hd_semcap", mut=lambda f: troca_corpo(f, "Storage", lambda t: re.sub(r"<capacity>\d+</capacity>", "<capacity>0</capacity>", t))),
        # relogio 2 h errado (ISAPI)
        v(hik, "hik_dt_errado", mut=lambda f: troca_corpo(f, "System/time", lambda t: re.sub(r"T(\d\d):", lambda m: "T%02d:" % ((int(m.group(1)) + 2) % 24), t, count=1))),
        # HD + relogio
        v(hik, "hik_hd_e_dt", mut=lambda f: troca_corpo(troca_corpo(f, "Storage", lambda t: t.replace("<status>ok</status>", "<status>error</status>")),
                                                       "System/time", lambda t: re.sub(r"T(\d\d):", lambda m: "T%02d:" % ((int(m.group(1)) + 3) % 24), t, count=1))),
        # gravacao vinda do diagnostico (dados_gravacao)
        v(hik, "grav_desconfig", {"dados_gravacao": {"canais_desconfig": [2], "canais_intermitentes": [], "canais_ping_alto": []}}),
        v(hik, "grav_consulta_falhou", {"dados_gravacao": {"canais_desconfig": [], "canais_intermitentes": [], "canais_ping_alto": [1, 3]}}),
        v(hik, "grav_intermitente", {"dados_gravacao": {"canais_desconfig": [], "canais_intermitentes": [4], "canais_ping_alto": [1]}}),
        v(hik, "grav_sem_dado", {"dados_gravacao": {"sem_dado": True}}),
        v(hik, "grav_ok", {"dados_gravacao": {"canais_desconfig": [], "canais_intermitentes": [], "canais_ping_alto": []}}),
        v(hik, "hd_erro_pula_grav", {"dados_gravacao": {"canais_desconfig": [1]}},
          mut=lambda f: troca_corpo(f, "Storage", lambda t: t.replace("<status>ok</status>", "<status>error</status>"))),
        # falha de autenticacao (todas as senhas 401)
        # falha de autenticacao: sonda + 401 nas 2 senhas + confirmacao do equipamento
        v(hik, "hik_senha_errada",   mut=com_trocas([sonda401, sonda401, sonda401, sonda401])),
        v(hik, "hik_outro_equip",    mut=com_trocas([sonda401, sonda401, sonda401, nao_dvr])),
        v(hik, "hik_outro_equip_hd_ant", {"status_anterior": "ERRO DE HD"},
          mut=com_trocas([sonda401, sonda401, sonda401, nao_dvr])),
        # sem conexao
        v(off_rtsp, "off_rtsp_ok"),
        v(off_rtsp, "off_rtsp_ok_hd_ant", {"status_anterior": "ERRO DE HD"}),
        v(off_rtsp, "off_total", mut=lambda f: f["pings"][2].update(ok=False, erro="TimeoutError", msg="timed out")),
        v(off_rtsp, "off_total_hd_ant", {"status_anterior": "ERRO DE HD"},
          mut=lambda f: f["pings"][2].update(ok=False, erro="TimeoutError", msg="timed out")),
        v(off_rtsp, "porta80_dvr", mut=lambda f: (f["pings"][1].update(ok=True), f["trocas"].append(copy.deepcopy(sonda401)))),
        v(off_rtsp, "porta80_dvr_hd_ant", {"status_anterior": "ERRO DE HD+OFFLINE"},
          mut=lambda f: (f["pings"][1].update(ok=True), f["trocas"].append(copy.deepcopy(sonda401)))),
        v(off_rtsp, "porta80_outro", mut=lambda f: (f["pings"][1].update(ok=True), f["trocas"].append(copy.deepcopy(nao_dvr)))),
        # Intelbras: HD
        v(intel, "int_hd_state_erro", mut=lambda f: troca_corpo(f, "getDeviceInfos", lambda t: t.replace('"State":"Running"', '"State":"Error"'))),
        v(intel, "int_hd_semcap", mut=lambda f: troca_corpo(f, "getDeviceInfos", lambda t: re.sub(r'"Capacity":[\d.]+', '"Capacity":0', t))),
        v(intel, "int_hd_vazio", mut=lambda f: troca_corpo(f, "getDeviceInfos", sem_device)),
        v(intel, "int_dt_errado", mut=lambda f: troca_corpo(f, "getCurrentTime", lambda t: re.sub(r'(\d\d):(\d\d):(\d\d)"', lambda m: '%02d:%s:%s"' % ((int(m.group(1)) + 1) % 24, m.group(2), m.group(3)), t, count=1))),
        v(intel, "int_senha_errada", mut=com_trocas([l1, l2f, l1, l2f, l1])),
        v(intel, "int_outro_equip",  mut=com_trocas([l1, l2f, l1, l2f, nao_dvr])),
        # ONVIF / INPEX (4185)
        v(onv, "onvif_grav_parada", mut=lambda f: troca_corpo(f, "RecordStatus", lambda t: re.sub(r'"RecordStatus":\s*1', '"RecordStatus": 0', t))),
        v(onv, "onvif_grav_um_parado", mut=lambda f: troca_corpo(f, "RecordStatus", lambda t: re.sub(r'"RecordStatus":\s*1', '"RecordStatus": 0', t, count=1))),
        v(onv, "onvif_dt_errado", mut=lambda f: troca_corpo(f, "device_service", lambda t: re.sub(r"(<[^>]*Hour>)(\d+)(<)", lambda m: "%s%d%s" % (m.group(1), (int(m.group(2)) + 2) % 24, m.group(3)), t))),
        v(onv, "onvif_senha_errada", mut=com_trocas([fault_onvif] * 12)),
        v(onv, "onvif_outro_equip", mut=com_trocas([nao_dvr] * 12)),
        v(onv, "onvif_outro_equip_hd_ant", {"status_anterior": "ERRO DE HD"}, mut=com_trocas([nao_dvr] * 12)),
    ]
    return out
