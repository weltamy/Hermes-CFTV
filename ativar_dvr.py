"""
ativar_dvr.py - Descoberta + ativacao + provisionamento em lote de DVRs novos
=============================================================================
Script INDEPENDENTE (nao faz parte do painel Flask). Para testar antes de
integrar ao Hermes.

Fluxo por DVR (novo / de fabrica, ainda INATIVO):
  1. DESCOBRIR    -> SADP (UDP multicast) encontra DVRs na rede e le o campo
                     <Activated>. Lista IP, serial, modelo, porta, ativado?
  2. ATIVAR       -> define a senha admin de ativacao (padrao <senha_ativacao>) via
                     PUT /ISAPI/System/activate (metodo confirmado ao vivo).
  3. USUARIOS     -> cadastra os usuarios padrao (le de credentials.json,
                     mesmos do configurar_dvr.py).
  4. SENHA ADMIN  -> troca a senha do admin conforme dvr.senha_admin.estrategia (hermes.toml)
                     (mesma regra do atualizar_usuarios).
  5. IMPORTAR CFG -> se houver config em configs/<modelo>.bin, importa
                     (DVR reinicia e volta na porta HTTP do arquivo importado).

Compativel com Hikvision (DS-*, iDS-*, IDS-*) e JFL (OEM Hikvision -> ISAPI).
Reaproveita as funcoes ja testadas de configurar_dvr.py e importar_config.py.

Marca / lote:
  python ativar_dvr.py listar
  python ativar_dvr.py ativar 192.168.1.64
  python ativar_dvr.py provisionar 192.168.1.64
  python ativar_dvr.py provisionar-todos          (todos os inativos achados)
  python ativar_dvr.py provisionar 192.168.1.64 10.99.18.65 10.99.18.66

Ativacao CONFIRMADA (firmware 4.8xx, esquema RSA) — ver modulo ativar_crypto.py:
    handshake RSA via POST /ISAPI/Security/challenge e depois
    PUT /ISAPI/System/activate. Algoritmo decifrado do encryption.js/cryptico.min.js
    do proprio DVR e validado byte-a-byte. _ativar_system_activate() delega a ele.

Dependencias: pip install requests pycryptodome
"""

import os
import sys
import re
import time
import uuid
import socket
import struct
import base64
import argparse
import xml.etree.ElementTree as ET
from datetime import datetime

# --- reaproveita tudo o que ja foi testado nos scripts existentes -----------
# (ambos ficam na mesma pasta deste script)
import configurar_dvr as CFG
import importar_config as IMP

try:
    import requests
    from requests.auth import HTTPDigestAuth
except ImportError:
    print("ERRO: pip install requests")
    sys.exit(1)


# =============================================================================
# CONSTANTES
# =============================================================================

SEP = "-" * 62
HTTP_TIMEOUT = getattr(CFG, "HTTP_TIMEOUT", 10)

# Senha admin usada NO MOMENTO DA ATIVACAO (temporaria; trocada no passo 4).
# Vem do credentials.json -> admin.senha_ativacao (ou --senha-ativacao).
SENHA_ATIVACAO_PADRAO = (
    CFG._CREDS.get("admin", {}).get("senha_ativacao") or ""
)

# SADP (Search Active Devices Protocol) - descoberta na rede local
SADP_MCAST = "239.255.255.250"
SADP_PORT  = 37020



def _mascara(s):
    # Senha nunca em claro na saida (terminal e log SSE do painel). 3 primeiros
    # caracteres + asteriscos em quantidade FIXA (nao revela o tamanho).
    if not s: return ""
    return s[:3] + "*****"

def _titulo(txt):
    print(f"\n{SEP}\n  {txt}\n{SEP}")


def _agora():
    return datetime.now().strftime("%d/%m/%Y %H:%M:%S")


# =============================================================================
# 1) DESCOBERTA VIA SADP
# =============================================================================
# O SADP e o mesmo protocolo que o "SADP Tool" da Hikvision usa. Enviamos um
# pacote "inquiry" para o grupo multicast 239.255.255.250:37020 e os dispositivos
# respondem com um <ProbeMatch> contendo IP, serial, modelo, portas e - o que
# mais importa aqui - <Activated>true|false</Activated>.

def _parse_probematch(xml_txt):
    """Extrai os campos uteis de um <ProbeMatch>. Tolerante a variacoes de fw."""
    def g(tag):
        m = re.search(rf"<{tag}>([^<]*)</{tag}>", xml_txt, re.IGNORECASE)
        return m.group(1).strip() if m else ""

    activated_raw = g("Activated").lower()
    return {
        "ip":        g("IPv4Address"),
        "serial":    g("DeviceSN") or g("DeviceDescription"),
        "modelo":    g("DeviceType") or g("DeviceModel"),
        "descricao": g("DeviceDescription"),
        "mac":       g("MAC"),
        "http_port": int(g("HttpPort")) if g("HttpPort").isdigit() else 80,
        "cmd_port":  int(g("CommandPort")) if g("CommandPort").isdigit() else 8000,
        "mask":      g("IPv4SubnetMask"),
        "gateway":   g("IPv4Gateway"),
        "dhcp":      g("DHCP").lower() == "true",
        # inativo = Activated explicitamente "false"
        "ativado":   activated_raw == "true",
        "ativado_conhecido": activated_raw in ("true", "false"),
    }


def descobrir_dvrs(timeout=6, tentativas=3, verbose=True):
    """
    Faz descoberta SADP e retorna lista de dicts (um por dispositivo).
    Nao filtra por marca aqui - o campo 'ativado' e o que interessa.
    """
    probe_uuid = str(uuid.uuid4())
    probe = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f"<Probe><Uuid>{probe_uuid}</Uuid><Types>inquiry</Types>"
        f"<Version>1.0</Version></Probe>"
    ).encode()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        # escuta na porta do SADP para capturar respostas multicast e unicast
        sock.bind(("", SADP_PORT))
    except OSError:
        sock.bind(("", 0))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    try:
        mreq = struct.pack("=4sl", socket.inet_aton(SADP_MCAST), socket.INADDR_ANY)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    except OSError:
        pass
    sock.settimeout(1.0)

    if verbose:
        print(f"[SADP] Enviando inquiry para {SADP_MCAST}:{SADP_PORT} "
              f"(escutando {timeout}s)...")

    for _ in range(tentativas):
        try:
            sock.sendto(probe, (SADP_MCAST, SADP_PORT))
        except OSError as ex:
            if verbose:
                print(f"  AVISO envio SADP: {ex}")
        time.sleep(0.2)

    achados = {}
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            data, addr = sock.recvfrom(16384)
        except socket.timeout:
            continue
        except OSError:
            break
        txt = data.decode("utf-8", "ignore")
        if "ProbeMatch" not in txt:
            continue
        info = _parse_probematch(txt)
        if not info["ip"]:
            info["ip"] = addr[0]
        achados[info["ip"]] = info

    sock.close()

    lista = sorted(achados.values(), key=lambda d: d["ip"])
    if verbose:
        print(f"[SADP] {len(lista)} dispositivo(s) respondeu(ram).")
    return lista


def listar(timeout=6):
    """Comando 'listar': mostra tudo o que o SADP achou, destacando inativos."""
    _titulo(f"DESCOBERTA SADP  |  {_agora()}")
    dvrs = descobrir_dvrs(timeout=timeout)
    if not dvrs:
        print("\n  Nenhum dispositivo respondeu ao SADP.")
        print("  Verifique: mesma rede/subrede, firewall UDP 37020, VLAN.")
        return []

    print(f"\n  {'IP':<16}{'ATIVADO':<9}{'PORTA':<7}{'MODELO':<22}SERIAL")
    print(f"  {'-'*15:<16}{'-'*8:<9}{'-'*6:<7}{'-'*21:<22}{'-'*20}")
    for d in dvrs:
        if not d["ativado_conhecido"]:
            estado = "?"
        else:
            estado = "sim" if d["ativado"] else "NAO"
        print(f"  {d['ip']:<16}{estado:<9}{d['http_port']:<7}"
              f"{(d['modelo'] or '')[:21]:<22}{(d['serial'] or '')[:24]}")

    inativos = [d for d in dvrs if d["ativado_conhecido"] and not d["ativado"]]
    print(f"\n  Inativos (prontos para ativar): {len(inativos)}")
    for d in inativos:
        print(f"    - {d['ip']}:{d['http_port']}  {d['modelo']}")
    return dvrs


# =============================================================================
# 2) ATIVACAO VIA ISAPI
# =============================================================================

def _status_ativacao(ip, porta):
    """
    Le /ISAPI/System/deviceInfo (sem auth em muitos fw inativos) e a
    capabilities de login para inferir se o DVR ja esta ativado.
    Retorna (ativado: bool|None, modelo, serial).
    """
    modelo = serial = ""
    ativado = None
    try:
        r = requests.get(f"http://{ip}:{porta}/ISAPI/System/deviceInfo",
                         timeout=HTTP_TIMEOUT)
        if r.status_code == 200:
            modelo = (re.search(r"<model>([^<]*)</model>", r.text) or [None, ""])[1] \
                     if "<model>" in r.text else ""
            m_mod = re.search(r"<model>([^<]*)</model>", r.text)
            m_ser = re.search(r"<serialNumber>([^<]*)</serialNumber>", r.text)
            modelo = m_mod.group(1).strip() if m_mod else ""
            serial = m_ser.group(1).strip() if m_ser else ""
    except Exception:
        pass
    # Status de ativacao. Ordem confirmada em DVR real (HAR 10.99.17.200):
    #   plataforma std-cgi -> GET /SDK/activateStatus -> <Activated>
    # Fallback: /ISAPI/System/status (fw Hikvision mais novos).
    for ep in ("/SDK/activateStatus", "/ISAPI/System/status"):
        try:
            r = requests.get(f"http://{ip}:{porta}{ep}", timeout=HTTP_TIMEOUT)
            m = re.search(r"<Activated>([^<]+)</Activated>", r.text, re.IGNORECASE)
            if m:
                ativado = m.group(1).strip().lower() == "true"
                break
        except Exception:
            continue
    return ativado, modelo, serial


def _ativar_system_activate(ip, porta, senha):
    """
    METODO CONFIRMADO E VALIDADO (firmware 4.8xx, esquema RSA+AES).
    Delega ao modulo ativar_crypto (handshake RSA via /ISAPI/Security/challenge,
    depois PUT /ISAPI/System/activate). O algoritmo foi decifrado do encryption.js
    + cryptico.min.js do proprio DVR e validado byte-a-byte. Retorna True/False.
    """
    import ativar_crypto
    ok, det = ativar_crypto.ativar_dvr_challenge(ip, porta_http=porta, senha=senha)
    print(f"  {'OK' if ok else 'FALHA'}  {det}")
    return ok


def ativar_dvr(ip, porta_http=80, senha_ativacao=None, _auto=False):
    """
    Ativa um DVR inativo definindo a senha admin de ativacao.
    Retorna (ok: bool, senha_ativacao_usada).
    """
    ip = str(ip).strip()
    porta = int(porta_http)
    senha_ativacao = senha_ativacao or SENHA_ATIVACAO_PADRAO
    if not senha_ativacao:
        print("  FALHA  credentials.json sem admin.senha_ativacao (ou use --senha-ativacao).")
        return False, ""

    _titulo(f"ATIVAR DVR  |  {ip}:{porta}")
    print(f"  Hora            : {_agora()}")
    print(f"  Senha ativacao  : {CFG._mascara(senha_ativacao)}")

    if not CFG._ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return False, senha_ativacao

    ativado, modelo, serial = _status_ativacao(ip, porta)
    if modelo:
        print(f"  Modelo          : {modelo}")
    if serial:
        print(f"  Serial          : {serial}")
    if ativado is True:
        print(f"  JA ATIVADO  -> pulando ativacao (use 'provisionar' direto).")
        return True, senha_ativacao
    elif ativado is None:
        print(f"  AVISO  Nao foi possivel confirmar o status; tentando ativar.")

    # --- Metodo CONFIRMADO: PUT /ISAPI/System/activate + base64(encodePwd) ---
    if _ativar_system_activate(ip, porta, senha_ativacao):
        time.sleep(3)  # da tempo do servico subir com a nova senha
        return True, senha_ativacao

    print(f"  FALHA  Ativacao rejeitada.")
    print(f"         Confirme: DVR realmente INATIVO (GET /SDK/activateStatus),")
    print(f"         senha dentro da politica [8-16, >=2 tipos], porta correta.")
    return False, senha_ativacao


# =============================================================================
# 3+4) USUARIOS + TROCA DA SENHA ADMIN (pos-ativacao, senha ainda = ativacao)
# =============================================================================
# Nao da para usar atualizar_usuarios_ip() aqui: ela autentica SOMENTE com
# <senha_pos_reset>. Recem-ativado, o admin esta com a senha de ativacao. Entao
# reaproveitamos os HELPERS de configurar_dvr para montar o passo equivalente.

def _trocar_senha_admin(ip, porta, auth, uid, senha_atual, nova_senha,
                        session=None, session_tag="", aes_key=None):
    """
    Troca a senha do admin. No firmware 4.8xx (V4.83+) o PUT precisa dos campos
    CIFRADOS em AES (security=1&iv=), igual a criacao de usuario — em texto puro
    da HTTP 400 "Invalid XML Content". Faz AES primeiro; cai no texto puro
    (CFG._alterar_senha_admin) como fallback p/ firmware antigo.

    Corpo AES (espelha _criar_usuario de configurar_dvr):
      PUT /ISAPI/Security/users/{uid}?security=1&iv=<hex>
      <User><id>{uid}</id>
            <userName>AES(base64("admin"))</userName>
            <loginPassword>AES(base64(senha_atual))</loginPassword>
            <password>AES(base64(nova_senha))</password>
            <userLevel>Administrator</userLevel>
            <attribute><inherent>true</inherent></attribute></User>
    """
    if session is not None and aes_key is not None and getattr(CFG, "_AES_OK", False):
        import secrets
        iv = secrets.token_hex(16)
        try:
            un = CFG._enc_field("admin",       aes_key, iv)
            lp = CFG._enc_field(senha_atual,   aes_key, iv)
            pw = CFG._enc_field(nova_senha,    aes_key, iv)
        except Exception as ex:
            print(f"  AVISO AES admin encrypt falhou ({ex}); tentando texto puro")
            un = None
        if un is not None:
            body = ('<?xml version="1.0" encoding="UTF-8"?>'
                    f"<User><id>{uid}</id>"
                    f"<userName>{un}</userName>"
                    f"<loginPassword>{lp}</loginPassword>"
                    f"<password>{pw}</password>"
                    "<userLevel>Administrator</userLevel>"
                    "<attribute><inherent>true</inherent></attribute></User>")
            hdrs = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
            if session_tag:
                hdrs["SessionTag"] = session_tag
            try:
                r = session.put(
                    f"http://{ip}:{porta}/ISAPI/Security/users/{uid}?security=1&iv={iv}",
                    data=body.encode("utf-8"), headers=hdrs, timeout=HTTP_TIMEOUT)
                if r.status_code == 200:
                    print(f"  SENHA ADMIN ALTERADA (AES) nova='{_mascara(nova_senha)}'")
                    return True
                sub = re.search(r"<subStatusCode>([^<]+)</subStatusCode>", r.text)
                sc  = re.search(r"<statusString>([^<]+)</statusString>", r.text)
                print(f"  AES admin HTTP {r.status_code} "
                      f"{sub.group(1) if sub else ''} {sc.group(1) if sc else ''} — fallback texto puro")
            except Exception as ex:
                print(f"  ERRO AES admin: {type(ex).__name__}: {ex} — fallback texto puro")

    # fallback: texto puro (firmware antigo)
    return CFG._alterar_senha_admin(ip, porta, auth, uid, nova_senha)


def cadastrar_usuarios_e_admin(ip, porta_http, senha_atual, canais=None, _auto=False,
                               perfil_usuarios="padrao"):
    """
    Autentica com a senha ATUAL do admin (a de ativacao), cadastra os usuarios
    e troca a senha do admin conforme dvr.senha_admin.estrategia (hermes.toml).
    perfil_usuarios: "padrao" (tecnico/sistema/unidade) ou "terceirizado"
    (mesmos + 'temp'). As listas vem do credentials.json (usuarios_padrao /
    usuarios_terceirizado), iguais as usadas em configurar/usuarios.
    Retorna (ok, senha_admin_final, modelo, firmware).
    """
    ip = str(ip).strip()
    porta = int(porta_http)
    lista_users = (CFG._USUARIOS_TERCEIRIZADO if perfil_usuarios == "terceirizado"
                   else CFG.USUARIOS_NOVOS)

    _titulo(f"USUARIOS ({perfil_usuarios.upper()}) + SENHA ADMIN  |  {ip}:{porta}")

    auth, senha_ok = CFG._autenticar(ip, porta, CFG.USUARIO_MASTER, [senha_atual],
                                     verbose=True)
    if not auth:
        print(f"  FALHA  admin/{CFG._mascara(senha_atual)} nao autenticou.")
        return False, None, "", ""

    info = CFG._obter_info_equipamento(ip, porta, auth)
    firmware = info.get("firmware", "")
    build    = info.get("build", "")
    serial   = info.get("serial", "")
    sufixo   = CFG._extrair_sufixo_serial(serial)
    nova_senha_admin = CFG.senha_admin_para(serial)   # None = manter (hermes.toml)

    print(f"  Modelo   : {info.get('modelo','') or 'N/D'}")
    print(f"  Serial   : {serial or 'N/D'}  (sufixo '{sufixo}')")
    print(f"  Firmware : {firmware or 'N/D'}  build {build or 'N/D'}")
    print(f"  Nova senha admin: {_mascara(nova_senha_admin)}" if nova_senha_admin
          else "  Senha admin: mantida (dvr.senha_admin.estrategia = manter)")

    # canais: argumento > deviceInfo > VideoInput > fallback 16
    if not canais and info.get("canais"):
        canais = info["canais"]
    if not canais:
        try:
            r_vi = requests.get(
                f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels",
                auth=auth, timeout=HTTP_TIMEOUT)
            if r_vi.status_code == 200:
                n = sum(1 for _ in CFG._xml_iter(ET.fromstring(r_vi.text),
                                                 "VideoInputChannel"))
                if n:
                    canais = n
        except Exception:
            pass
    if not canais:
        canais = 16
    print(f"  Canais   : {canais}")

    compat, msg_fw = CFG._checar_firmware(firmware, build)
    if compat is False:
        print(f"  [BLOQUEADO] {msg_fw}")
        return False, nova_senha_admin or senha_ok, info.get("modelo", ""), firmware
    print(f"  [{'OK' if compat else 'AVISO'}] {msg_fw}")

    # --- cadastra usuarios padrao (Session Login p/ AES em V4.83+) ---
    sess, sess_tag, _, _, aes_k = CFG._session_login(ip, porta, senha_ok)
    if sess:
        print(f"  Session Login OK (AES).")
    criados = 0
    for cfg in lista_users:
        print(f"\n  -> '{cfg['nome']}' nivel={cfg['nivel']} perfil={cfg['perfil']}")
        if CFG._criar_usuario(ip, porta, auth,
                              nome=cfg["nome"], senha=cfg["senha"],
                              nivel=cfg["nivel"], perfil=cfg["perfil"],
                              canais=canais, firmware=firmware,
                              session=sess, session_tag=sess_tag, aes_key=aes_k):
            criados += 1
    print(f"\n  Usuarios criados: {criados}/{len(lista_users)}")

    # --- troca a senha do admin ---
    usuarios = CFG._listar_usuarios(ip, porta, auth)
    uid_admin = next((u["id"] for u in usuarios if u["inherent"]), "1") if usuarios else "1"
    if not nova_senha_admin:
        print("  Senha admin mantida (dvr.senha_admin.estrategia = manter).")
        ok = criados == len(lista_users)
        return ok, senha_ok, info.get("modelo", ""), firmware

    senha_alterada = _trocar_senha_admin(ip, porta, auth, uid_admin, senha_ok,
                                         nova_senha_admin, sess, sess_tag, aes_k)

    # --- confirma nova senha ---
    auth2, _ = CFG._autenticar(ip, porta, CFG.USUARIO_MASTER, [nova_senha_admin],
                               verbose=False)
    if auth2:
        print(f"  OK  Nova senha admin autenticou.")
    else:
        print(f"  AVISO  Nova senha admin NAO autenticou - verifique manualmente.")

    ok = (criados == len(lista_users)) and senha_alterada
    return ok, nova_senha_admin, info.get("modelo", ""), firmware


# =============================================================================
# ORQUESTRADOR: provisionar um DVR (ativar -> usuarios -> admin -> config)
# =============================================================================

def _avaliar_config(modelo, firmware):
    """
    Decide se importa a config REUSANDO a logica do importar_config.py (fonte
    unica, sem regra duplicada):
      - Rastreio de nome: IMP._localizar_config (exato com/sem barra + fallback
        progressivo, ex. DS-7208HGHI-K1-CVBS -> DS-7208HGHI-K1 -> DS-7208HGHI).
      - Firmware: IMP._is_hikvision + IMP._firmware_atende_minimo (>= FIRMWARE_MINIMO).
        JFL (nao-Hik) NAO checa firmware; Hikvision exige >= V4.80.
    Regra resultante:
      - Sem .bin p/ o modelo         -> nao importa.
      - JFL com .bin                 -> importa.
      - Hikvision >= V4.80 com .bin  -> importa.
      - Hikvision < V4.80            -> rejeita (atualizar firmware).
    Retorna (importar: bool, motivo: str). 'motivo' = nome do .bin (quando importa)
    ou a razao da rejeicao.
    """
    try:
        caminho, nome = IMP._localizar_config(modelo or "")
    except Exception as ex:
        return False, f"erro ao localizar .bin: {type(ex).__name__}: {ex}"
    if not caminho:
        return False, f"sem arquivo .bin para o modelo '{modelo or '?'}'"
    if IMP._is_hikvision(modelo or "") and not IMP._firmware_atende_minimo(firmware or ""):
        return False, (f"Hikvision firmware '{firmware or '?'}' inferior a "
                       f"{IMP.FIRMWARE_MINIMO} — ATUALIZE o firmware antes da config")
    return True, nome


def provisionar(ip, porta_http=80, senha_ativacao=None, canais=None,
                importar=True, _auto=False, delay_persist=5, perfil="padrao"):
    """
    Executa o fluxo completo em UM DVR.
    delay_persist: segundos de espera apos usuarios+admin e ANTES de importar a
    config — da tempo do DVR gravar em flash antes do reboot do import (senao os
    usuarios/senha, ainda em memoria volatil, se perdem no reinicio).
    perfil: "padrao" ou "terceirizado" (inclui o usuario 'temp').
    Retorna dict com o resultado de cada etapa.
    """
    ip = str(ip).strip()
    porta = int(porta_http)
    res = {"ip": ip, "porta": porta, "ativado": False, "usuarios_admin": False,
           "config": None, "nova_senha_admin": None}

    _titulo(f"PROVISIONAR (COMPLETO)  |  {ip}:{porta}  |  {_agora()}")

    # 1+2 ativar
    ok_ativ, senha_ativ = ativar_dvr(ip, porta, senha_ativacao, _auto=_auto)
    res["ativado"] = ok_ativ
    if not ok_ativ:
        print(f"\n  [ABORTADO] Ativacao falhou em {ip}. Etapas seguintes puladas.")
        return res

    # 3+4 usuarios + senha admin
    ok_user, nova_senha, modelo, firmware = cadastrar_usuarios_e_admin(
        ip, porta, senha_ativ, canais=canais, _auto=_auto, perfil_usuarios=perfil)
    res["usuarios_admin"] = ok_user
    res["nova_senha_admin"] = nova_senha

    # 5 importar config — JFL: por modelo; Hik: exige >=4.8xx, senao REJEITA
    imp_ok, msg_rej = _avaliar_config(modelo, firmware)
    if importar and nova_senha and not imp_ok:
        print(f"\n  [CONFIG REJEITADA] {msg_rej}")
        res["config"] = "rejeitado (fw<4.8)"
    elif importar and nova_senha:
        if delay_persist and delay_persist > 0:
            print(f"\n  Aguardando {delay_persist}s p/ o DVR gravar usuarios/senha em "
                  f"flash antes do reboot do import...")
            time.sleep(delay_persist)
        print(f"  Importando config (se houver template para o modelo)...")
        try:
            # importar_config imprime seu proprio relatorio; nao levanta em falta de arquivo
            IMP.importar_config(ip, nova_senha, porta_http=porta)
            res["config"] = "tentado"
        except SystemExit:
            res["config"] = "erro"
        except Exception as ex:
            print(f"  AVISO import config: {type(ex).__name__}: {ex}")
            res["config"] = "erro"
    else:
        res["config"] = "pulado"

    return res


def provisionar_lote(ips, porta_http=80, senha_ativacao=None, importar=True,
                     _auto=False, delay_persist=5, perfil="padrao"):
    """Provisiona uma lista de IPs em sequencia e imprime um resumo final."""
    resultados = []
    for ip in ips:
        resultados.append(
            provisionar(ip, porta_http=porta_http, senha_ativacao=senha_ativacao,
                        importar=importar, _auto=_auto, delay_persist=delay_persist,
                        perfil=perfil)
        )

    _titulo(f"RESUMO DO LOTE  |  {_agora()}")
    print(f"  {'IP':<16}{'ATIVOU':<8}{'USR+ADM':<9}{'CONFIG':<9}SENHA ADMIN")
    for r in resultados:
        print(f"  {r['ip']:<16}"
              f"{('sim' if r['ativado'] else 'NAO'):<8}"
              f"{('sim' if r['usuarios_admin'] else 'NAO'):<9}"
              f"{str(r['config']):<9}"
              f"{r['nova_senha_admin'] or '-'}")
    return resultados


# =============================================================================
# CLI
# =============================================================================

def _cli():
    p = argparse.ArgumentParser(
        description="Descoberta, ativacao e provisionamento em lote de DVRs novos "
                    "(Hikvision / JFL via ISAPI).")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("listar", help="Descobre DVRs na rede (SADP) e mostra o status.")
    p_list.add_argument("--timeout", type=int, default=6)

    p_at = sub.add_parser("ativar", help="Apenas ativa (define senha de ativacao).")
    p_at.add_argument("ips", nargs="+")
    p_at.add_argument("--porta", type=int, default=80)
    p_at.add_argument("--senha-ativacao", default=None)

    p_pr = sub.add_parser("provisionar", help="Fluxo completo em um ou mais IPs.")
    p_pr.add_argument("ips", nargs="+")
    p_pr.add_argument("--porta", type=int, default=80)
    p_pr.add_argument("--senha-ativacao", default=None)
    p_pr.add_argument("--sem-config", action="store_true", help="Nao importa config.")
    p_pr.add_argument("--auto", action="store_true", help="Nao pergunta confirmacoes.")
    p_pr.add_argument("--delay", type=int, default=5,
                      help="Segundos antes do import da config (persistir em flash). Padrao 5.")
    p_pr.add_argument("--terceirizado", action="store_true",
                      help="Cadastra a lista de terceirizado (inclui o usuario 'temp').")

    p_all = sub.add_parser("provisionar-todos",
                           help="Descobre e provisiona TODOS os inativos achados.")
    p_all.add_argument("--porta", type=int, default=0,
                       help="Forca porta; 0 = usa a porta reportada pelo SADP.")
    p_all.add_argument("--senha-ativacao", default=None)
    p_all.add_argument("--sem-config", action="store_true")
    p_all.add_argument("--auto", action="store_true")
    p_all.add_argument("--delay", type=int, default=5)
    p_all.add_argument("--terceirizado", action="store_true")
    p_all.add_argument("--timeout", type=int, default=6)

    a = p.parse_args()

    if a.cmd == "listar":
        listar(timeout=a.timeout)

    elif a.cmd == "ativar":
        for ip in a.ips:
            ativar_dvr(ip, a.porta, a.senha_ativacao)

    elif a.cmd == "provisionar":
        provisionar_lote(a.ips, porta_http=a.porta,
                         senha_ativacao=a.senha_ativacao,
                         importar=not a.sem_config, _auto=a.auto,
                         delay_persist=a.delay,
                         perfil="terceirizado" if a.terceirizado else "padrao")

    elif a.cmd == "provisionar-todos":
        dvrs = descobrir_dvrs(timeout=a.timeout)
        inativos = [d for d in dvrs if d["ativado_conhecido"] and not d["ativado"]]
        if not inativos:
            print("\n  Nenhum DVR inativo encontrado.")
            return
        print(f"\n  {len(inativos)} inativo(s) sera(ao) provisionado(s):")
        for d in inativos:
            print(f"    - {d['ip']}:{d['http_port']}  {d['modelo']}")
        if not a.auto:
            resp = input("\n  Confirmar provisionamento em lote? [s/N]: ").strip().lower()
            if resp not in ("s", "sim", "y", "yes"):
                print("  Cancelado.")
                return
        for d in inativos:
            porta = a.porta or d["http_port"]
            provisionar(d["ip"], porta_http=porta,
                        senha_ativacao=a.senha_ativacao,
                        importar=not a.sem_config, _auto=a.auto,
                        delay_persist=a.delay,
                        perfil="terceirizado" if a.terceirizado else "padrao")


if __name__ == "__main__":
    _cli()


# =============================================================================
# NOTAS - O QUE CONFIRMAR ANTES DE INTEGRAR AO HERMES
# =============================================================================
# 1) ATIVACAO — CONFIRMADA e implementada em ativar_crypto.py (firmware 4.8xx):
#    Esquema RSA+AES, decifrado do encryption.js + cryptico.min.js do proprio DVR
#    (10.99.17.207/213) e validado byte-a-byte em Python:
#      a) cliente gera par RSA 1024 (e=65537); envia a chave publica em
#         POST /ISAPI/Security/challenge  <PublicKey><key>base64(hex(n))</key>
#      b) servidor responde <key> = base64( RSA_pkcs1(segredo) + "?" ), cifrado
#         PARA a chave do cliente; cliente decifra -> segredo (hex, chave AES-128)
#      c) password = base64( hexAES(segredo[:16]) + hexAES(senha) ), AES-128-ECB
#         zero-pad, chave = bytes.fromhex(segredo)
#      d) PUT /ISAPI/System/activate <ActivateInfo><password>...</password>
#    Detalhes que custaram caro:
#      - NAO e /ISAPI/Security/IPCActivatePasswd (esse e p/ CAMERA IP) nem /SDK/activate.
#      - Content-Type OBRIGATORIO: application/x-www-form-urlencoded; charset=UTF-8
#        (application/xml -> 403 invalidOperation).
#      - "cryptico" aqui e RSA PURO PKCS#1 (publicKeyString = hex(n)); AES e ECB
#        com ZERO-padding (nao PKCS7); getRSABits()=1024 => chave = segredo.
#
# 2) SADP: se a rede tiver VLAN/segmentacao, o multicast pode nao cruzar. Nesse
#    caso, use 'ativar'/'provisionar' passando o IP direto (DVR novo Hikvision
#    costuma vir em 192.168.1.64, porta 80). Confirme o campo <Activated> real.
#
# 3) IMPORTAR CONFIG X USUARIOS: importar a config REINICIA o DVR e pode
#    sobrescrever usuarios/senha se o .bin do modelo os contiver. Por isso a
#    importacao roda por ULTIMO. Se o seu template inclui usuarios, considere
#    rodar 'provisionar --sem-config' e importar antes de cadastrar usuarios.
#
# 4) JFL: neste parque os DVRs JFL sao OEM Hikvision e falam ISAPI (ver
#    importar_config.py e configurar_dvr.py). O fluxo e o mesmo. Se aparecer um
#    JFL com API propria (nao-ISAPI), sera preciso um ramo separado - ainda nao
#    observado no projeto.
#
# Ativacao (RSA+AES) implementada em ativar_crypto.py; validada byte-a-byte
# contra o DVR JFL (10.99.17.207/213), firmware 4.8xx — 2026-07.
