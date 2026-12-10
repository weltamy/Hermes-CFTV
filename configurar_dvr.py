"""
configurar_dvr.py — Configuração e gestão de usuários em DVRs CFTV
===================================================================
Script independente. Lê a lista de DVRs do saida_bot.json.
Suporta: Hikvision DS-72xx / DS-76xx / JFL (ISAPI)

─────────────────────────────────────────────────────────────────
  FUNÇÕES DISPONÍVEIS NO IDLE
─────────────────────────────────────────────────────────────────

  ► DVR NOVO (fábrica / resetado) — cadastra usuários padrão:
      novo_dvr("10.99.18.100", "<senha>")
      novo_dvr("10.99.19.40",   "<senha>", porta_http=80)
      novo_dvr("10.99.20.50",   "<senha>", canais=8)

  ► DVR TERCEIRIZADO — verifica/cadastra usuários padrão + temp:
      novo_dvr_terceirizado("10.99.18.100", "<prefixo_senha_admin>751")
      novo_dvr_terceirizado("10.99.19.40",   "<senha>", porta_http=80)
      novo_dvr_terceirizado("10.99.20.50",   "<senha>",   canais=8)

      Usuários cadastrados pelo terceirizado:
        tecnico  / <senha tecnico>   → Operator  (todas as permissões menos log)
        sistema  / <senha sistema>       → Viewer    (preview ao vivo)
        unidade  / <senha unidade>   → Viewer    (preview ao vivo)
        temp     / <senha temp>      → Operator  (TODAS as permissões — acesso total)

      Comportamento:
        • Se o DVR JÁ TEM os usuários padrão → apenas informa e não altera
        • Se FALTAM usuários → cadastra somente os ausentes
        • O usuário 'temp' é sempre verificado e criado se ausente

  ► ATUALIZAR (DVR já configurado — remove e recria):
      atualizar_usuarios("3050-A")
      atualizar_usuarios("482", porta_http=80)
      atualizar_usuarios_ip("10.99.18.100", "<prefixo_senha_admin>751")

  ► VERIFICAR SERIAL:
      verificar_serial("3050-A")
      verificar_serial("482", porta_http=80)

─────────────────────────────────────────────────────────────────

Uso no terminal:
  python configurar_dvr.py usuarios 3050-A
  python configurar_dvr.py usuarios 482 --porta 80

Dependências:
  pip install requests pycryptodome
"""

import json, os, sys, hashlib, base64, secrets, time, re
import xml.etree.ElementTree as ET
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dvr_core.config import PORTA_HTTP_PADRAO, SERIE_ISAPI
from dvr_core import marcas as _marcas


# =============================================================================
# LOADER DE CREDENCIAIS (credentials.json)
# =============================================================================

def _carregar_credenciais():
    """
    Carrega credentials.json da mesma pasta do script.
    Retorna o dict ou aborta com mensagem clara se o arquivo nao existir.
    """
    try:
        _b = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        _b = os.getcwd()
    caminho = os.path.join(_b, "credentials.json")
    if not os.path.exists(caminho):
        print(f"ERRO: credentials.json nao encontrado em {_b}")
        print("      Crie o arquivo com base no credentials.json de exemplo.")
        sys.exit(1)
    with open(caminho, encoding="utf-8") as f:
        return json.load(f)

_CREDS = _carregar_credenciais()


def senha_admin_para(serial):
    """
    Nova senha do admin conforme dvr.senha_admin.estrategia (hermes.toml):
      "manter"          -> None: a senha do admin nao e trocada (padrao)
      "fixa"            -> admin.senha_admin_fixa do credentials.json
      "prefixo_serial"  -> admin.prefixo_senha_admin + ultimos N digitos do serial
                           (N = dvr.senha_admin.digitos_serial)
    """
    import hermes_config as _hc
    est = str(_hc.cfg("dvr.senha_admin.estrategia", "manter") or "manter").strip().lower()
    if est == "prefixo_serial":
        return senha_admin_por_serial(_extrair_sufixo_serial(serial))
    if est == "fixa":
        s = (_CREDS.get("admin", {}).get("senha_admin_fixa") or "").strip()
        if not s:
            raise RuntimeError("credentials.json: falta admin.senha_admin_fixa (estrategia 'fixa')")
        return s
    if est != "manter":
        raise RuntimeError(f"hermes.toml: dvr.senha_admin.estrategia invalida: {est!r}")
    return None


def senha_admin_por_serial(sufixo):
    """Senha padrao do admin: admin.prefixo_senha_admin (credentials.json) + sufixo do serial."""
    pfx = (_CREDS.get("admin", {}).get("prefixo_senha_admin") or "").strip()
    if not pfx:
        raise RuntimeError("credentials.json: falta admin.prefixo_senha_admin")
    return f"{pfx}{sufixo}"

try:
    import requests
    from requests.auth import HTTPDigestAuth
except ImportError:
    print("ERRO: pip install requests")
    sys.exit(1)

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad as _aes_pad
    _AES_OK = True
except ImportError:
    _AES_OK = False


# =============================================================================
# ALGORITMO DE AUTENTICACAO HIKVISION (confirmado via Chrome DevTools)
# =============================================================================
# Fonte: firmware DS-7204HGHI-M1/T V4.83.614 — utils.js + webAuth.js
#
# Session Login (isIrreversible=true):
#   password = SHA256( SHA256(userName+salt+senha) + challenge )
#              iterado (iIterate-2) vezes adicionais
#
# POST /ISAPI/Security/users (criação):
#   szAESKey      = SHA256_iter100( SHA256(admin+salt+senha_admin) + 'AaBbCcDd1234!@#$' )[:32]
#   userName      = AES_CBC_HEX( base64(nome),        szAESKey, iv )
#   loginPassword = AES_CBC_HEX( base64(senha_admin), szAESKey, iv )  ← confirmação do admin
#   password      = AES_CBC_HEX( base64(senha_nova),  szAESKey, iv )
#   URL: ?security=1&iv=<hex32>
# =============================================================================

def _sha256(s):
    if isinstance(s, str): s = s.encode()
    return hashlib.sha256(s).hexdigest()

def _encode_pwd(username, salt, senha, challenge, iters):
    """utils.js encodePwd — isIrreversible=true."""
    a = _sha256(username + salt + senha)
    a = _sha256(a + challenge)
    for _ in range(2, iters):
        a = _sha256(a)
    return a

def _calc_aes_key(username, salt, senha, iters=100):
    """websdk.js _strToAESKey."""
    irrev = _sha256(username + salt + senha)
    k = _sha256(irrev + 'AaBbCcDd1234!@#$')
    for _ in range(1, iters):
        k = _sha256(k)
    return bytes.fromhex(k[:32])

def _enc_field(valor, aes_key, iv_hex):
    """
    AES_CBC_HEX( base64(valor), key, iv ) — websdk.js encodeAES modo CBC.
    Retorna hex de 64 chars (32 bytes), não base64.
    Requer pycryptodome (pip install pycryptodome).
    """
    if not _AES_OK:
        raise ImportError("pip install pycryptodome")
    iv = bytes.fromhex(iv_hex)
    b64 = base64.b64encode(valor.encode()).decode()
    cipher = AES.new(aes_key, AES.MODE_CBC, iv)
    return cipher.encrypt(_aes_pad(b64.encode(), 16)).hex()

def _get_salt_iters(session, ip, porta, session_tag):
    """GET /ISAPI/Security/capabilities?username=admin via sessão."""
    hdrs = {"SessionTag": session_tag} if session_tag else {}
    r = session.get(
        f"http://{ip}:{porta}/ISAPI/Security/capabilities?username=admin",
        headers=hdrs, timeout=HTTP_TIMEOUT)
    salt_m  = re.search(r'<salt>([0-9a-f]+)</salt>', r.text) if r.status_code == 200 else None
    iters_m = re.search(r'<keyIterateNum>(\d+)</keyIterateNum>', r.text) if r.status_code == 200 else None
    irrev   = r.status_code == 200 and '<isIrreversible>true</isIrreversible>' in r.text
    return (salt_m.group(1) if salt_m else None,
            int(iters_m.group(1)) if iters_m else 100,
            irrev)

def _session_login(ip, porta, senha_admin):
    """
    Faz Session Login e retorna (session, session_tag, salt, iters, aes_key).
    Retorna (None,...) se falhar.
    """
    session = requests.Session()
    try:
        r1 = session.get(
            f"http://{ip}:{porta}/ISAPI/Security/sessionLogin/capabilities?username=admin",
            timeout=HTTP_TIMEOUT)
        if r1.status_code != 200:
            return None, '', '', 100, None
        sid   = re.search(r'<sessionID>([^<]+)</sessionID>', r1.text)
        chal  = re.search(r'<challenge>([^<]+)</challenge>', r1.text)
        salt  = re.search(r'<salt>([0-9a-f]+)</salt>', r1.text)
        iters = re.search(r'<iterations>(\d+)</iterations>', r1.text)
        if not (sid and chal and salt):
            return None, '', '', 100, None
        S, C, SA = sid.group(1), chal.group(1), salt.group(1)
        IT = int(iters.group(1)) if iters else 100

        lp = _encode_pwd("admin", SA, senha_admin, C, IT)
        xml_l = (f'<SessionLogin><userName>admin</userName>'
                 f'<password>{lp}</password>'
                 f'<sessionID>{S}</sessionID>'
                 f'<isSessionIDValidLongTerm>false</isSessionIDValidLongTerm>'
                 f'<sessionIDVersion>2</sessionIDVersion>'
                 f'<isNeedSessionTag>true</isNeedSessionTag></SessionLogin>')
        r2 = session.post(
            f"http://{ip}:{porta}/ISAPI/Security/sessionLogin?timeStamp={int(time.time()*1000)}",
            data=xml_l.encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            timeout=HTTP_TIMEOUT)
        if r2.status_code != 200:
            return None, '', SA, IT, None
        st = re.search(r'<sessionTag>([^<]+)</sessionTag>', r2.text)
        session_tag = st.group(1) if st else ''
        aes_key = _calc_aes_key("admin", SA, senha_admin, IT)
        return session, session_tag, SA, IT, aes_key
    except Exception:
        return None, '', '', 100, None


# =============================================================================
# CONFIGURACAO
# =============================================================================

try:
    _base = os.path.dirname(os.path.abspath(__file__))
except NameError:
    _base = os.getcwd()

JSON_PATH    = os.path.join(_base, "saida_bot.json")
HTTP_TIMEOUT = 10
SEP62        = "─" * 62

# Credenciais carregadas do credentials.json
USUARIO_MASTER  = _CREDS["admin"]["usuario_master"]
SENHA_POS_RESET = _CREDS["admin"]["senha_pos_reset"]


# Usuarios a CADASTRAR — lidos do credentials.json
# nivel: "Administrator" | "Operator" | "Viewer"
# perfil: "tecnico" | "viewer_preview"
USUARIOS_NOVOS = _CREDS["usuarios_padrao"]



# =============================================================================
# FIRMWARES COMPATÍVEIS COM GESTÃO DE USUÁRIOS VIA ISAPI
# =============================================================================
# Firmwares testados e confirmados compatíveis com POST /ISAPI/Security/users
# e PUT /ISAPI/Security/UserPermission via Digest Auth programático.
# Formato: "versao build AAAAMMDD" — comparação exata ou por prefixo de versão.

FIRMWARES_COMPATIVEIS = {
    # versao_str : (build_str, notas)
    # Verificados via HAR — POST /ISAPI/Security/users + PUT /ISAPI/Security/UserPermission
    "V4.30.201": ("200815", "DS-7204/7208/7216 K1 — HAR confirmado, algoritmo base"),
    "V4.70.160": ("220709", "iDS-7208HGHI-M1/CVBS — HAR confirmado; DoubleVerification presente; viewer: logOrStateCheck=true, playBack(local)=true"),
    "V4.71.410": ("230918", "DS-7608/7616 I/Q2 — endpoints identicos ao V4.70"),
    "V4.83.614": ("251210", "DS-7604/7608 NI — HAR confirmado, DoubleVerification"),
}

# Firmwares que usam playBackDoubleVerification / backupDoubleVerification por canal.
# Confirmado via HAR:
#   V4.70.160 (iDS-7208HGHI-M1/CVBS, 10.99.17.225) — presente em operator E viewer
#   V4.83.614 (DS-7604/7608 NI) — idem
# Retrocompatível: firmwares sem suporte ignoram os campos extras.
VERSOES_DOUBLE_VERIF = {"V4.70.", "V4.71.", "V4.83.", "V4.84.", "V4.85.", "V4.86."}

# Prefixos de versão cujo suporte é conhecido (qualquer build)
VERSOES_SUPORTADAS_PREFIXO = {"V4.30.", "V4.70.", "V4.71.", "V4.83."}

def _checar_firmware(firmware: str, build: str) -> tuple:
    """
    Verifica se o firmware é compatível com gestão de usuários via ISAPI.
    Retorna (compativel: bool|None, mensagem: str).

    True  → compatível confirmado — prossegue sem perguntar
    None  → desconhecido — pergunta ao usuário antes de continuar
    False → incompatível confirmado — bloqueia (reservado para futuro)

    Análise dos HARs:
      V4.30.201 (10.99.21.10) — algoritmo base: POST /users com userName/password/loginPassword,
        PUT /UserPermission com campos locais e remotos por canal. Sem DoubleVerification.
      V4.70.160 (10.99.17.225, iDS-7208HGHI-M1/CVBS) — HAR confirmado.
        Endpoints idênticos ao V4.30. Diferenças:
          • playBackDoubleVerification + backupDoubleVerification presentes em TODOS os canais
            (operator e viewer), não apenas em V4.83+.
          • viewer: logOrStateCheck=true (local e remoto) — diferente do V4.30.
          • viewer: playBack(local)=true — permite playback local.
      V4.83.614 (10.99.22.242) — idêntico ao V4.70 nos DoubleVerification.
      V4.71.x — sem HAR próprio; mesma linha de firmware V4.70, assume comportamento igual.
    """
    fw  = (firmware or "").strip()
    bld = (build or "").strip().replace("build ", "").strip()

    if not fw:
        return True, "firmware nao detectado — operacao sera tentada assim mesmo"

    # Correspondência exata na tabela
    if fw in FIRMWARES_COMPATIVEIS:
        bld_esperado, notas = FIRMWARES_COMPATIVEIS[fw]
        if bld == bld_esperado:
            return True, f"firmware {fw} build {bld} confirmado via HAR ({notas})"
        else:
            return True, f"firmware {fw} build {bld} — versao confirmada, build diferente ({notas})"

    # Prefixo de versão conhecido
    for prefixo in VERSOES_SUPORTADAS_PREFIXO:
        if fw.startswith(prefixo):
            return True, f"firmware {fw} build {bld} — prefixo {prefixo!r} suportado"

    # Versão desconhecida
    return None, (f"firmware {fw} build {bld} nao esta na lista de firmwares testados. "
                  f"A operacao sera tentada, mas pode haver incompatibilidades.")


def _firmware_usa_double_verif(firmware: str) -> bool:
    """
    Retorna True se o firmware usa os campos DoubleVerification por canal.
    Confirmado via HAR:
      V4.70.160 (iDS-7208HGHI-M1) — presente em operator e viewer
      V4.83.614 (DS-7604/7608 NI)  — idem
    V4.30.x e anteriores: sem esses campos (retrocompatível — firmware ignora se enviado).
    """
    fw = (firmware or "").strip()
    return any(fw.startswith(p) for p in VERSOES_DOUBLE_VERIF)


# =============================================================================
# OBTER INFO DO EQUIPAMENTO (versão silenciosa para uso interno)
# =============================================================================

def _obter_info_equipamento(ip: str, porta: int, auth) -> dict:
    """
    Lê deviceInfo via ISAPI e retorna dict com serial, modelo, firmware, build, mac, nome.
    """
    try:
        r = requests.get(f"http://{ip}:{porta}/ISAPI/System/deviceInfo",
                         auth=auth, timeout=HTTP_TIMEOUT)
        if r.status_code != 200:
            return {}
        root = ET.fromstring(r.text)
        # analogChannelNum = canais analógicos (DVR)
        # digitalChannelNum = canais IP (NVR)
        # capacity = total de canais
        analog  = _xml_val(root, "analogChannelNum")
        digital = _xml_val(root, "digitalChannelNum")
        cap     = _xml_val(root, "capacity")
        # Determina número de canais: analog se DVR, capacity como fallback
        canais_info = 0
        if analog and int(analog) > 0:
            canais_info = int(analog)
        elif digital and int(digital) > 0:
            canais_info = int(digital)
        elif cap:
            canais_info = int(cap)
        return {
            "serial":   _xml_val(root, "serialNumber"),
            "modelo":   _xml_val(root, "model"),
            "nome":     _xml_val(root, "deviceName"),
            "mac":      _xml_val(root, "macAddress"),
            "firmware": _xml_val(root, "firmwareVersion"),
            "build":    _xml_val(root, "firmwareReleasedDate"),
            "canais":   canais_info,
        }
    except Exception:
        return {}


# =============================================================================
# HELPERS
# =============================================================================

def _carregar_config():
    # 2.3b: DVRs do banco (ou saida_bot.json 1.7 com senhas decifradas)
    import dvr_tools as _dt
    return _dt._carregar_config()


def carregar_dvr(codigo_req):
    config = _carregar_config()
    if not config:
        return None
    dvrs             = config.get("dvrs", {})
    global_user      = str(config.get("global_user", "admin")).strip()
    global_passwords = config.get("global_passwords", [])
    codigo_req = str(codigo_req).strip().upper()
    chave = next((k for k in dvrs if str(k).strip().upper() == codigo_req), None)
    if not chave:
        print(f"ERRO: codigo '{codigo_req}' nao encontrado no JSON.")
        return None
    d = dvrs[chave]
    usuario   = str(d.get("usuario_login") or global_user).strip()
    senha_pri = str(d.get("senha_principal") or "").strip()
    senha_val = str(d.get("ultima_senha_valida") or "").strip()
    extras    = list(d.get("senhas_fallback") or [])
    fila = []
    for s in [senha_val, senha_pri] + extras + list(global_passwords):
        s = str(s).strip()
        if s and s not in fila:
            fila.append(s)
    return {
        "codigo":     str(d.get("codigo_original") or chave).strip(),
        "ip":         str(d.get("ip", "")).strip(),
        "tipo":       str(d.get("tipo_stream") or _marcas.PADRAO).strip().lower(),
        "modelo":     str(d.get("modelo", "")).strip(),
        "canais":     int(d.get("canais", 4)),
        "usuario":    usuario,
        "fila_senhas":fila,
    }


def _ping_http(ip, porta, timeout=4):
    import socket as _s
    try:
        with _s.create_connection((ip, int(porta)), timeout=timeout):
            return True
    except OSError:
        return False


def _mascara(s):
    # Senha nunca em claro na saida (terminal e log SSE do painel). 3 primeiros
    # caracteres + asteriscos em quantidade FIXA (nao revela o tamanho).
    if not s: return ""
    return s[:3] + "*****"


def _titulo(texto):
    print(f"\n{SEP62}\n  {texto}\n{SEP62}")


def _xml_iter(root, tag):
    for e in root.iter():
        local = e.tag.split('}')[-1] if '}' in e.tag else e.tag
        if local.lower() == tag.lower():
            yield e


def _xml_val(elem, tag):
    for c in elem:
        local = c.tag.split('}')[-1] if '}' in c.tag else c.tag
        if local.lower() == tag.lower():
            return (c.text or '').strip()
    return ''


def _autenticar(ip, porta, usuario, senhas, verbose=True):
    url = f"http://{ip}:{porta}/ISAPI/System/deviceInfo"
    for senha in senhas:
        auth = HTTPDigestAuth(usuario, senha)
        try:
            r = requests.get(url, auth=auth, timeout=HTTP_TIMEOUT)
            if r.status_code == 200:
                if verbose:
                    print(f"  OK  usuario='{usuario}' senha='{_mascara(senha)}'")
                return auth, senha
        except Exception as ex:
            if verbose:
                print(f"  ERRO: {type(ex).__name__}: {ex}")
    return None, None


# =============================================================================
# OPERACOES DE USUARIOS
# =============================================================================

def _extrair_sufixo_serial(serial: str) -> str:
    """
    Extrai os últimos N dígitos numéricos do serial do DVR
    (N = dvr.senha_admin.digitos_serial, padrão 3).
    Ex (N=3): "DS-7204HGHI-K1/CVBS0420210505CCWRF95407601WCVU" → "601"
    """
    import hermes_config as _hc
    n = max(1, int(_hc.cfg("dvr.senha_admin.digitos_serial", 3) or 3))
    digitos = [c for c in (serial or "") if c.isdigit()]
    if len(digitos) < n:
        return "".join(digitos).zfill(n)
    return "".join(digitos[-n:])


def _alterar_senha_admin(ip: str, porta: int, auth, uid_admin: str, nova_senha: str) -> bool:
    """
    Altera a senha do admin via PUT /ISAPI/Security/users/{id}.
    Retorna True se alterada com sucesso.
    """
    xml_user = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<User>"
        f"<id>{uid_admin}</id>"
        f"<userName>admin</userName>"
        f"<password>{nova_senha}</password>"
        f"<userLevel>Administrator</userLevel>"
        f"<attribute><inherent>true</inherent></attribute>"
        f"</User>"
    )
    try:
        r = requests.put(
            f"http://{ip}:{porta}/ISAPI/Security/users/{uid_admin}",
            data=xml_user.encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            auth=auth, timeout=HTTP_TIMEOUT,
        )
        if r.status_code == 200:
            print(f"  SENHA ADMIN ALTERADA  nova senha='{_mascara(nova_senha)}'")
            return True
        else:
            print(f"  FALHA ao alterar senha admin: HTTP {r.status_code}")
            try:
                root = ET.fromstring(r.text)
                print(f"  statusCode={_xml_val(root,'statusCode')} msg={_xml_val(root,'statusString')}")
            except Exception:
                print(f"  Resp: {r.text[:150]}")
            return False
    except Exception as ex:
        print(f"  ERRO ao alterar senha admin: {type(ex).__name__}: {ex}")
        return False


def _eh_admin(u_elem):
    """
    True se o <User> for o admin nativo. <inherent> vem aninhado em <attribute>,
    entao busca em profundidade. Fallbacks: id=1 ou userLevel=Administrator.
    """
    inh = next(_xml_iter(u_elem, "inherent"), None)
    if inh is not None and (inh.text or "").strip().lower() == "true":
        return True
    if _xml_val(u_elem, "id") == "1":
        return True
    return _xml_val(u_elem, "userLevel").lower() == "administrator"


def _listar_usuarios(ip, porta, auth):
    """Retorna lista de dicts {id, userName, userLevel, inherent}."""
    try:
        r = requests.get(f"http://{ip}:{porta}/ISAPI/Security/users",
                         auth=auth, timeout=HTTP_TIMEOUT)
        if r.status_code != 200:
            print(f"  FALHA ao listar: HTTP {r.status_code}")
            return []
        root = ET.fromstring(r.text)
        resultado = []
        for u in _xml_iter(root, "User"):
            resultado.append({
                "id":        _xml_val(u, "id"),
                "userName":  _xml_val(u, "userName"),
                "userLevel": _xml_val(u, "userLevel"),
                "inherent":  _eh_admin(u),
            })
        return resultado
    except Exception as ex:
        print(f"  ERRO ao listar: {type(ex).__name__}: {ex}")
        return []


def _resolver_nomes(ip, porta, auth, usuarios):
    """
    Tenta obter o nome real de cada usuario via GET /ISAPI/Security/users/{id}.
    A interface web envia MD5(nome) no campo userName, mas via Digest direto
    retorna texto plano. Se ainda vier hash, mantém o hash como identificador.
    """
    nomes = {}
    for u in usuarios:
        uid = u["id"]
        try:
            r = requests.get(f"http://{ip}:{porta}/ISAPI/Security/users/{uid}",
                             auth=auth, timeout=HTTP_TIMEOUT)
            if r.status_code == 200:
                root = ET.fromstring(r.text)
                nomes[uid] = _xml_val(root, "userName") or u["userName"]
            else:
                nomes[uid] = u["userName"]
        except Exception:
            nomes[uid] = u["userName"]
    return nomes


# --- Seguranca ISAPI (security=1): firmwares novos exigem loginPassword cifrado ---
_SEC_CACHE = {}


def _sha256_hex(txt):
    return hashlib.sha256(txt.encode("utf-8")).hexdigest()


def _sec_caps(ip, porta, auth):
    """
    GET /ISAPI/Security/capabilities -> {user_check, iter, irreversible, salt}.
    Cacheado por ip:porta. Falha -> user_check=False (usa DELETE simples).
    """
    chave = f"{ip}:{porta}"
    if chave in _SEC_CACHE:
        return _SEC_CACHE[chave]
    caps = {"user_check": False, "iter": 0, "irreversible": False, "salt": ""}
    try:
        r = requests.get(f"http://{ip}:{porta}/ISAPI/Security/capabilities",
                         params={"username": auth.username},
                         auth=auth, timeout=HTTP_TIMEOUT)
        if r.status_code == 200:
            root = ET.fromstring(r.text)
            def _v(tag):
                e = next(_xml_iter(root, tag), None)
                return (e.text or "").strip() if e is not None else ""
            caps["user_check"]   = _v("isSupportUserCheck").lower() == "true"
            caps["iter"]         = int(_v("keyIterateNum") or 0)
            caps["irreversible"] = _v("isIrreversible").lower() == "true"
            caps["salt"]         = _v("salt")
    except Exception:
        pass
    _SEC_CACHE[chave] = caps
    return caps


def _aes_key(usuario, senha, caps):
    """Replica webAuth._strToAESKey do firmware Hikvision (V4.x)."""
    if caps["iter"] <= 0:
        return ""
    base = senha
    if caps["irreversible"]:
        base = _sha256_hex(usuario + caps["salt"] + senha)
    k = _sha256_hex(base + "AaBbCcDd1234!@#$")
    for _ in range(1, caps["iter"]):
        k = _sha256_hex(k)
    return k[:32]


def _aes_encode(texto, key_hex, iv_hex):
    """Replica utils.encodeAES (AES-128-CBC, PKCS7, saida hex)."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding
    pad = padding.PKCS7(128).padder()
    dados = pad.update(texto.encode("utf-8")) + pad.finalize()
    enc = Cipher(algorithms.AES(bytes.fromhex(key_hex)),
                 modes.CBC(bytes.fromhex(iv_hex))).encryptor()
    return (enc.update(dados) + enc.finalize()).hex()


def _login_password_param(usuario, senha, caps, iv_hex):
    """loginPassword = AES(base64(xmlEscape(senha)))."""
    esc = senha.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    b64 = base64.b64encode(esc.encode("utf-8")).decode("ascii")
    return _aes_encode(b64, _aes_key(usuario, senha, caps), iv_hex)


def _apagar_usuario(ip, porta, auth, uid, nome):
    url = f"http://{ip}:{porta}/ISAPI/Security/users/{uid}"
    try:
        caps = _sec_caps(ip, porta, auth)
        if caps["user_check"] and caps["iter"] > 0:
            iv = secrets.token_hex(16)
            url += ("?security=1&iv=" + iv + "&loginPassword="
                    + _login_password_param(auth.username, auth.password, caps, iv))
        r = requests.delete(url, auth=auth, timeout=HTTP_TIMEOUT)
        if r.status_code == 200:
            print(f"  REMOVIDO  id={uid} '{nome}'")
            return True
        sub = ""
        try:
            sub = _xml_val(ET.fromstring(r.text), "subStatusCode")
        except Exception:
            pass
        if r.status_code == 403:
            print(f"  NEGADO    id={uid} '{nome}' (protegido ou permissao insuficiente) {sub}")
        else:
            print(f"  FALHA     id={uid} '{nome}' HTTP {r.status_code} {sub}")
        return False
    except Exception as ex:
        print(f"  ERRO      id={uid} '{nome}': {type(ex).__name__}: {ex}")
        return False


def _xml_permissoes(uid, canais, perfil, firmware=""):
    """
    Gera XML de UserPermission para o perfil solicitado.

    Comportamento confirmado via HAR por versão de firmware:

    V4.30.201 (base):
      • Sem DoubleVerification
      • viewer: logOrStateCheck=false, playBack(local)=false

    V4.70.160 (iDS-7208HGHI-M1, HAR 10.99.17.225) — CORRIGIDO:
      • playBackDoubleVerification + backupDoubleVerification em TODOS os canais
        (operator e viewer), não apenas em V4.83+
      • viewer local:  logOrStateCheck=true, playBack=true
      • viewer remote: logOrStateCheck=true, playBack=false
      • operator: idêntico ao V4.30 nos campos globais

    V4.83.614 — DoubleVerification idêntico ao V4.70.
    """
    dv = _firmware_usa_double_verif(firmware)  # V4.70+: DoubleVerification por canal

    # Viewer no V4.70+ tem logOrStateCheck=true (confirmado no HAR)
    # V4.30 não tem esse campo mapeado, mas enviar true é seguro (ignorado se não suportado)
    viewer_log = "true"   # logOrStateCheck para viewer — HAR V4.70 confirma true

    def _vid_local(ch, p):
        # V4.70 HAR: viewer local tem playBack=true (pode reproduzir gravações localmente)
        back = "true"
        bkp  = "true" if p == "tecnico" else "false"
        rec  = "true" if p == "tecnico" else "false"
        extra = ""
        if dv:
            # DoubleVerification: true para tecnico, false para viewer (HAR confirmado)
            pbdv = "true" if p == "tecnico" else "false"
            bkdv = "true" if p == "tecnico" else "false"
            extra = (f"<playBackDoubleVerification>{pbdv}</playBackDoubleVerification>"
                     f"<backupDoubleVerification>{bkdv}</backupDoubleVerification>")
        return (f"<videoChannelPermission><id>{ch}</id>"
                f"<preview>true</preview><playBack>{back}</playBack>"
                f"<record>{rec}</record><backup>{bkp}</backup>"
                f"{extra}</videoChannelPermission>")

    def _vid_remote(ch, p):
        # V4.70 HAR: viewer remoto tem playBack=false
        rec  = "true" if p == "tecnico" else "false"
        back = "true" if p == "tecnico" else "false"
        extra = ""
        if dv:
            pbdv = "true" if p == "tecnico" else "false"
            extra = f"<playBackDoubleVerification>{pbdv}</playBackDoubleVerification>"
        return (f"<videoChannelPermission><id>{ch}</id>"
                f"<preview>true</preview><record>{rec}</record>"
                f"<playBack>{back}</playBack>{extra}</videoChannelPermission>")

    def _ptz(ch, p):
        v = "true" if p == "tecnico" else "false"
        return f"<ptzChannelPermission><id>{ch}</id><ptzControl>{v}</ptzControl></ptzChannelPermission>"

    vl = "".join(_vid_local(ch, perfil)  for ch in range(1, canais + 1))
    vr = "".join(_vid_remote(ch, perfil) for ch in range(1, canais + 1))
    pl = "".join(_ptz(ch, perfil)        for ch in range(1, canais + 1))
    pr = "".join(_ptz(ch, perfil)        for ch in range(1, canais + 1))

    # userType reflete o nível real do usuário (operator ou viewer)
    user_type = "operator" if perfil == "tecnico" else "viewer"

    if perfil == "tecnico":
        loc = ("<upgrade>true</upgrade><parameterConfig>true</parameterConfig>"
               "<restartOrShutdown>true</restartOrShutdown>"
               "<logOrStateCheck>false</logOrStateCheck>"
               "<manageChannel>true</manageChannel><preview>true</preview>"
               "<playBack>true</playBack><record>true</record>"
               "<ptzControl>true</ptzControl><backup>true</backup>")
        rem = ("<parameterConfig>true</parameterConfig>"
               "<logOrStateCheck>false</logOrStateCheck>"
               "<upgrade>true</upgrade><voiceTalk>true</voiceTalk>"
               "<restartOrShutdown>true</restartOrShutdown>"
               "<alarmOutOrUpload>true</alarmOutOrUpload>"
               "<contorlLocalOut>true</contorlLocalOut>"
               "<transParentChannel>true</transParentChannel>"
               "<manageChannel>true</manageChannel><preview>true</preview>"
               "<record>true</record><ptzControl>true</ptzControl>"
               "<playBack>true</playBack>")
    else:  # viewer_preview
        # HAR V4.70 confirmado: logOrStateCheck=true, local playBack=true, remote playBack=false
        loc = ("<upgrade>false</upgrade><parameterConfig>false</parameterConfig>"
               "<restartOrShutdown>false</restartOrShutdown>"
               f"<logOrStateCheck>{viewer_log}</logOrStateCheck>"
               "<manageChannel>false</manageChannel><preview>true</preview>"
               "<playBack>true</playBack><record>false</record>"
               "<ptzControl>false</ptzControl><backup>false</backup>")
        rem = ("<parameterConfig>false</parameterConfig>"
               f"<logOrStateCheck>{viewer_log}</logOrStateCheck>"
               "<upgrade>false</upgrade><voiceTalk>false</voiceTalk>"
               "<restartOrShutdown>false</restartOrShutdown>"
               "<alarmOutOrUpload>false</alarmOutOrUpload>"
               "<contorlLocalOut>false</contorlLocalOut>"
               "<transParentChannel>false</transParentChannel>"
               "<manageChannel>false</manageChannel><preview>true</preview>"
               "<record>false</record><ptzControl>false</ptzControl>"
               "<playBack>false</playBack>")

    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f"<UserPermission><id>{uid}</id><userID>{uid}</userID>"
        f"<userType>{user_type}</userType>"
        f"<localPermission>{loc}"
        f"<videoChannelPermissionList>{vl}</videoChannelPermissionList>"
        f"<ptzChannelPermissionList>{pl}</ptzChannelPermissionList>"
        "</localPermission>"
        f"<remotePermission>{rem}"
        f"<videoChannelPermissionList>{vr}</videoChannelPermissionList>"
        f"<ptzChannelPermissionList>{pr}</ptzChannelPermissionList>"
        "</remotePermission>"
        "</UserPermission>"
    )


def _criar_usuario(ip, porta, auth, nome, senha, nivel, perfil, canais, firmware="",
                   session=None, session_tag="", aes_key=None):
    """
    POST /ISAPI/Security/users  → cria o usuario
    PUT  /ISAPI/Security/UserPermission/{id} → aplica permissoes
    Retorna True se criado com sucesso.

    Algoritmo confirmado via Chrome DevTools intercept — firmware V4.83.614:
      userName      = AES_CBC_HEX( base64(nome),        szAESKey, iv )
      loginPassword = AES_CBC_HEX( base64(senha_admin), szAESKey, iv )
      password      = AES_CBC_HEX( base64(senha_nova),  szAESKey, iv )
      URL: POST /ISAPI/Security/users?security=1&iv=<hex32>
      Header: SessionTag: <session_tag>

    Requer: pycryptodome (pip install pycryptodome) e session autenticada.
    Fallback: se AES nao disponivel ou session ausente, tenta Digest sem AES.
    """
    # Obtém senha do admin a partir do auth (HTTPDigestAuth)
    senha_admin = auth.password if hasattr(auth, 'password') else ""

    # ── Tenta via Session Login com AES (algoritmo correto V4.83) ────────────
    if _AES_OK and aes_key is not None and session is not None:
        iv = secrets.token_hex(16)
        try:
            un_enc = _enc_field(nome,        aes_key, iv)
            lp_enc = _enc_field(senha_admin, aes_key, iv)
            pw_enc = _enc_field(senha,       aes_key, iv)
        except Exception as ex:
            print(f"  AVISO AES encrypt falhou ({ex}), tentando fallback")
            aes_key = None  # cai no fallback abaixo

        if aes_key is not None:
            xml_user = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<User><id>0</id>"
                f"<userName>{un_enc}</userName>"
                f"<loginPassword>{lp_enc}</loginPassword>"
                f"<password>{pw_enc}</password>"
                "<bondIpList><bondIp>"
                "<id>1</id><ipAddress>0.0.0.0</ipAddress><ipv6Address>::</ipv6Address>"
                "</bondIp></bondIpList>"
                "<macAddress>00:00:00:00:00:00</macAddress>"
                f"<userLevel>{nivel}</userLevel>"
                "<attribute><inherent>false</inherent></attribute>"
                "</User>"
            )
            hdrs = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
            if session_tag:
                hdrs["SessionTag"] = session_tag
            try:
                r = session.post(
                    f"http://{ip}:{porta}/ISAPI/Security/users?security=1&iv={iv}",
                    data=xml_user.encode("utf-8"),
                    headers=hdrs, timeout=HTTP_TIMEOUT)
            except Exception as ex:
                print(f"  ERRO (session) ao criar '{nome}': {ex}")
                r = None

            if r is not None and r.status_code == 200:
                return _aplicar_permissoes(ip, porta, r, nome, nivel, perfil, canais, firmware,
                                           session=session, session_tag=session_tag,
                                           aes_key=aes_key, auth=auth, iv_usado=iv)
            elif r is not None:
                sub = re.search(r'<subStatusCode>([^<]+)</subStatusCode>', r.text)
                print(f"  FALHA (session) '{nome}': HTTP {r.status_code} {sub.group(1) if sub else ''}")

    # ── Fallback: Digest Auth sem AES ──────────────────────────────────────────
    xml_user = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<User><id>0</id>"
        f"<userName>{nome}</userName>"
        f"<password>{senha}</password>"
        "<bondIpList><bondIp>"
        "<id>1</id><ipAddress>0.0.0.0</ipAddress><ipv6Address>::</ipv6Address>"
        "</bondIp></bondIpList>"
        "<macAddress>00:00:00:00:00:00</macAddress>"
        f"<userLevel>{nivel}</userLevel>"
        "<attribute><inherent>false</inherent></attribute>"
        "</User>"
    )
    iv_fb = secrets.token_hex(16)
    try:
        r = requests.post(
            f"http://{ip}:{porta}/ISAPI/Security/users?security=1&iv={iv_fb}",
            data=xml_user.encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            auth=auth, timeout=HTTP_TIMEOUT)
    except Exception as ex:
        print(f"  ERRO ao criar '{nome}': {type(ex).__name__}: {ex}")
        return False

    if r.status_code != 200:
        print(f"  FALHA ao criar '{nome}': HTTP {r.status_code}")
        try:
            root = ET.fromstring(r.text)
            print(f"  statusCode={_xml_val(root,'statusCode')} msg={_xml_val(root,'statusString')}")
        except Exception:
            print(f"  Resp: {r.text[:200]}")
        return False

    return _aplicar_permissoes(ip, porta, r, nome, nivel, perfil, canais, firmware, auth=auth)


def _aplicar_permissoes(ip, porta, r_criacao, nome, nivel, perfil, canais, firmware,
                        session=None, session_tag="", aes_key=None, auth=None, iv_usado=None):
    """Extrai o ID do usuário criado e aplica as permissões de canal."""
    novo_id = None
    try:
        root = ET.fromstring(r_criacao.text)
        novo_id = _xml_val(root, "id")
    except Exception:
        pass

    if not novo_id:
        requester = session or requests
        kw = {"headers": {"SessionTag": session_tag}} if session_tag else {}
        if auth and not session:
            kw["auth"] = auth
        try:
            r_list = requester.get(
                f"http://{ip}:{porta}/ISAPI/Security/users", timeout=HTTP_TIMEOUT, **kw)
            for u in _listar_usuarios(ip, porta, auth) if auth else []:
                if u["userName"].lower() == nome.lower():
                    novo_id = u["id"]
                    break
        except Exception:
            pass

    if not novo_id:
        print(f"  CRIADO '{nome}' mas ID nao obtido — permissoes nao aplicadas")
        return True

    print(f"  CRIADO  '{nome}' id={novo_id} nivel={nivel}")

    xml_perm = _xml_permissoes(novo_id, canais, perfil, firmware=firmware)
    iv_perm = secrets.token_hex(16)
    hdrs_perm = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
    if session_tag:
        hdrs_perm["SessionTag"] = session_tag

    requester = session if session else requests
    kw_put = {"auth": auth} if auth and not session else {}
    try:
        rp = requester.put(
            f"http://{ip}:{porta}/ISAPI/Security/UserPermission/{novo_id}?security=1&iv={iv_perm}",
            data=xml_perm.encode("utf-8"),
            headers=hdrs_perm,
            timeout=HTTP_TIMEOUT, **kw_put)
        if rp.status_code == 200:
            print(f"  PERM   '{nome}' aplicadas")
        else:
            print(f"  AVISO  '{nome}' permissoes HTTP {rp.status_code}")
    except Exception as ex:
        print(f"  AVISO  '{nome}' erro nas permissoes: {ex}")

    return True


# =============================================================================
# VERIFICAR SERIAL — verificar_serial
# =============================================================================

def verificar_serial(codigo, porta_http=PORTA_HTTP_PADRAO, senha_forcada=None):
    """
    Exibe informações do equipamento: modelo, serial, firmware, build, MAC.
    Também indica se o firmware é compatível com gestão de usuários via ISAPI.

    Exemplos:
      verificar_serial("3050-A")
      verificar_serial("482")
      verificar_serial("546", porta_http=80)
    """
    dvr = carregar_dvr(codigo)
    if not dvr:
        return

    if dvr["tipo"] not in SERIE_ISAPI:
        print(f"ERRO: verificar_serial suporta apenas a familia ISAPI (Hikvision/JFL). Tipo: {dvr['tipo']}")
        return

    ip    = dvr["ip"]
    porta = porta_http

    _titulo(f"INFORMACOES DO EQUIPAMENTO  |  {dvr['codigo']}  |  {ip}")
    print(f"  Modelo JSON : {dvr['modelo']}")
    print(f"  Tipo        : {dvr['tipo']}")
    print(f"  Porta HTTP  : {porta}")

    if not _ping_http(ip, porta):
        print(f"  FALHA  Porta {porta} inacessivel"); return

    fila = [senha_forcada] if senha_forcada else dvr["fila_senhas"]
    auth, senha_ok = _autenticar(ip, porta, dvr["usuario"], fila, verbose=False)

    if not auth:
        print(f"  Tentando recuperacao: admin / {_mascara(SENHA_POS_RESET)}")
        auth, senha_ok = _autenticar(ip, porta, USUARIO_MASTER, [SENHA_POS_RESET], verbose=False)

    if not auth:
        print(f"  FALHA  Autenticacao falhou"); return

    print(f"  Auth OK ('{_mascara(senha_ok)}')")
    info = _obter_info_equipamento(ip, porta, auth)

    if not info:
        print(f"  FALHA  Nao foi possivel ler deviceInfo"); return

    firmware = info.get("firmware", "")
    build    = info.get("build", "")

    print()
    campos = [
        ("Nome",     info.get("nome",   "") or "N/D"),
        ("Modelo",   info.get("modelo", "") or dvr["modelo"]),
        ("Serial",   info.get("serial", "") or "N/D"),
        ("MAC",      info.get("mac",    "") or "N/D"),
        ("Firmware", firmware                or "N/D"),
        ("Build",    build                   or "N/D"),
    ]
    larg = max(len(k) for k, _ in campos)
    for chave, valor in campos:
        print(f"  {chave:<{larg}} : {valor}")

    # Validação de compatibilidade de firmware
    compat, msg = _checar_firmware(firmware, build)
    print()
    if compat is True:
        print(f"  [OK] Gestao de usuarios compativel: {msg}")
    elif compat is None:
        print(f"  [AVISO] {msg}")
    else:
        print(f"  [BLOQUEADO] {msg}")
    print()



# =============================================================================
# FUNCAO PUBLICA — atualizar_usuarios
# =============================================================================

def atualizar_usuarios(codigo, porta_http=PORTA_HTTP_PADRAO, _auto_confirmar=False):
    """
    Atualiza os usuarios de um DVR Hikvision/JFL buscando dados pelo codigo do JSON.

    Logica (7 passos):
      1. Verifica conectividade HTTP
      2. Autentica SOMENTE com admin / <senha_pos_reset> — se falhar, encerra
      3. Verifica firmware e detecta serial/canais
      4. Lista e remove TODOS os usuarios nao-admin (inherent=false)
      5. Cadastra os 3 novos usuarios padrao
      6. Altera a senha do admin conforme dvr.senha_admin.estrategia (hermes.toml)
         onde <sufixo> = ultimos 3 digitos numericos do serial
         Ex: serial ...601WCVU → nova senha = "<prefixo_senha_admin>601"

    Exemplos:
      atualizar_usuarios("3050-A")
      atualizar_usuarios("482")
      atualizar_usuarios("546", porta_http=80)
    """
    dvr = carregar_dvr(codigo)
    if not dvr:
        return

    if dvr["tipo"] not in SERIE_ISAPI:
        print(f"ERRO: funcao suporta apenas a familia ISAPI (Hikvision/JFL). Tipo: {dvr['tipo']}")
        return

    ip     = dvr["ip"]
    porta  = porta_http
    canais = dvr["canais"]

    _titulo(f"ATUALIZAR USUARIOS  |  {dvr['codigo']}  |  {ip}")
    print(f"  Modelo  : {dvr['modelo']}")
    print(f"  Canais  : {canais}")
    print(f"  Porta   : {porta}")
    print(f"  Hora    : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")

    # ── 1. Conectividade ──────────────────────────────────────────────────
    print(f"\n[1/7] Verificando porta {porta}...")
    if not _ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return
    print(f"  OK  {ip}:{porta} acessivel")

    # ── 2. Autentica APENAS com admin / <senha_pos_reset> ─────────────────
    print(f"\n[2/7] Autenticando como admin / {_mascara(SENHA_POS_RESET)}...")
    auth, senha_ok = _autenticar(ip, porta, USUARIO_MASTER, [SENHA_POS_RESET], verbose=True)
    if not auth:
        print(f"  FALHA  Acesso negado. Encerrando — verifique se o DVR")
        print(f"         ja foi preparado com a senha {_mascara(SENHA_POS_RESET)}")
        return

    # ── 3. Firmware, serial e canais ─────────────────────────────────────
    print(f"\n[3/7] Verificando firmware e serial...")
    info_eq      = _obter_info_equipamento(ip, porta, auth)
    firmware_dvr = info_eq.get("firmware", "")
    build_dvr    = info_eq.get("build", "")
    serial_dvr   = info_eq.get("serial", "")
    sufixo       = _extrair_sufixo_serial(serial_dvr)
    nova_senha_admin = senha_admin_para(serial_dvr)   # None = manter (hermes.toml)

    if info_eq:
        print(f"  Modelo  : {info_eq.get('modelo','') or dvr['modelo']}")
        print(f"  Serial  : {serial_dvr or 'N/D'}")
        print(f"  Sufixo  : '{sufixo}' (ultimos digitos do serial)")
        print(f"  Firmware: {firmware_dvr or 'N/D'}")
        print(f"  Build   : {build_dvr or 'N/D'}")
    print(f"  Nova senha admin: '{_mascara(nova_senha_admin)}'" if nova_senha_admin
          else "  Senha admin: mantida (dvr.senha_admin.estrategia = manter)")

    compat, msg_fw = _checar_firmware(firmware_dvr, build_dvr)
    if compat is True:
        print(f"  [OK] {msg_fw}")
        if _firmware_usa_double_verif(firmware_dvr):
            print(f"  [INFO] V4.83+: permissoes incluirao DoubleVerification por canal")
    elif compat is None:
        print(f"  [AVISO] {msg_fw}")
        if not _auto_confirmar:
            resp = input("  Continuar mesmo assim? [s/N]: ").strip().lower()
            if resp not in ("s", "sim", "y", "yes"):
                print(f"  Operacao cancelada.")
                return
        else:
            print(f"  [INFO] Firmware desconhecido — continuando (confirmado pela interface web).")
    else:
        print(f"  [BLOQUEADO] {msg_fw}")
        return

    # ── 4. Lista e remove TODOS os usuarios nao-admin ─────────────────────
    print(f"\n[4/7] Listando e removendo todos os usuarios (exceto admin)...")
    usuarios = _listar_usuarios(ip, porta, auth)
    if not usuarios:
        print("  AVISO  Lista vazia — permissao insuficiente")
        return

    nomes    = _resolver_nomes(ip, porta, auth, usuarios)
    uid_admin = next((u["id"] for u in usuarios if u["inherent"]), "1")

    print(f"  Encontrados: {len(usuarios)}")
    removidos = 0
    for u in usuarios:
        nome = nomes.get(u["id"], u["userName"])
        if u["inherent"]:
            print(f"    id={u['id']:>3}  {nome:<22} MANTIDO (admin protegido)")
            continue
        print(f"    id={u['id']:>3}  {nome:<22} removendo...")
        if _apagar_usuario(ip, porta, auth, u["id"], nome):
            removidos += 1

    print(f"  Removidos: {removidos}")

    # ── 5. Cria novos usuarios ────────────────────────────────────────────
    print(f"\n[5/7] Criando {len(USUARIOS_NOVOS)} novos usuarios...")
    criados = 0
    for cfg in USUARIOS_NOVOS:
        print(f"\n  → '{cfg['nome']}' nivel={cfg['nivel']} perfil={cfg['perfil']}")
        if _criar_usuario(ip, porta, auth,
                          nome     = cfg["nome"],
                          senha    = cfg["senha"],
                          nivel    = cfg["nivel"],
                          perfil   = cfg["perfil"],
                          canais   = canais,
                          firmware = firmware_dvr):
            criados += 1

    # ── 6. Altera senha do admin ──────────────────────────────────────────
    print(f"\n[6/7] Alterando senha do admin...")
    print(f"  Serial       : {serial_dvr or 'N/D'}")
    print(f"  Sufixo serial: '{sufixo}'")
    if nova_senha_admin:
        print(f"  Nova senha   : '{_mascara(nova_senha_admin)}'")
        senha_alterada = _alterar_senha_admin(ip, porta, auth, uid_admin, nova_senha_admin)
    else:
        print("  Mantida (dvr.senha_admin.estrategia = manter)")
        senha_alterada = True

    # ── 7. Verifica nova autenticacao com senha alterada ──────────────────
    print(f"\n[7/7] Verificando nova senha do admin...")
    if not nova_senha_admin:
        print("  (senha mantida, nada a verificar)")
    else:
        auth_nova, _ = _autenticar(ip, porta, USUARIO_MASTER, [nova_senha_admin], verbose=False)
        if auth_nova:
            print(f"  OK  Nova senha '{_mascara(nova_senha_admin)}' autenticou com sucesso")
        else:
            print(f"  AVISO  Nova senha nao autenticou — verifique manualmente")

    # ── Resumo ─────────────────────────────────────────────────────────────
    print(f"\n{SEP62}")
    status = "OK" if (criados == len(USUARIOS_NOVOS) and senha_alterada) else "PARCIAL"
    print(f"  [{status}] {dvr['codigo']} | {ip}:{porta}")
    print(f"  Removidos      : {removidos}")
    print(f"  Criados        : {criados}/{len(USUARIOS_NOVOS)}")
    print(f"  Senha admin    : {('alterada → ' + _mascara(nova_senha_admin)) if (senha_alterada and nova_senha_admin) else ('mantida' if senha_alterada else 'NAO alterada')}")
    print(f"  Concluido      : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"{SEP62}\n")



def atualizar_usuarios_ip(ip, porta_http=PORTA_HTTP_PADRAO, canais=None, _auto_confirmar=False):
    """
    Atualiza usuarios diretamente pelo IP, sem precisar do codigo no JSON.

    Logica identica a atualizar_usuarios (7 passos):
      1. Verifica conectividade
      2. Autentica SOMENTE com admin / <senha_pos_reset> — se falhar, encerra
      3. Verifica firmware, detecta serial e canais automaticamente
      4. Remove TODOS os usuarios nao-admin
      5. Cadastra os 3 novos usuarios padrao
      6. Altera senha do admin conforme dvr.senha_admin.estrategia (hermes.toml)
      7. Verifica nova autenticacao

    Parametros:
      ip         : endereco IP do DVR
      porta_http : porta HTTP (padrao: dvr.porta_http_padrao; use a de fabrica se o DVR perdeu configuracao)
      canais     : numero de canais; se None, detecta automaticamente

    Exemplos:
      atualizar_usuarios_ip("10.99.17.88")
      atualizar_usuarios_ip("10.99.17.88", porta_http=80)
      atualizar_usuarios_ip("10.99.23.4", canais=4)
    """
    ip    = str(ip).strip()
    porta = int(porta_http)

    _titulo(f"ATUALIZAR USUARIOS (IP DIRETO)  |  {ip}:{porta}")
    print(f"  Canais  : {canais if canais else 'auto-detectar'}")
    print(f"  Hora    : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")

    # ── 1. Conectividade ──────────────────────────────────────────────────
    print(f"\n[1/7] Verificando porta {porta}...")
    if not _ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return
    print(f"  OK  {ip}:{porta} acessivel")

    # ── 2. Autentica APENAS com admin / <senha_pos_reset> ─────────────────
    print(f"\n[2/7] Autenticando como admin / {_mascara(SENHA_POS_RESET)}...")
    auth, senha_ok = _autenticar(ip, porta, USUARIO_MASTER, [SENHA_POS_RESET], verbose=True)
    if not auth:
        print(f"  FALHA  Acesso negado. Encerrando.")
        return

    # ── 3. Firmware, serial e canais ─────────────────────────────────────
    print(f"\n[3/7] Verificando firmware e serial...")
    info_eq      = _obter_info_equipamento(ip, porta, auth)
    firmware_dvr = info_eq.get("firmware", "")
    build_dvr    = info_eq.get("build", "")
    serial_dvr   = info_eq.get("serial", "")
    sufixo       = _extrair_sufixo_serial(serial_dvr)
    nova_senha_admin = senha_admin_para(serial_dvr)   # None = manter (hermes.toml)

    if info_eq:
        print(f"  Modelo  : {info_eq.get('modelo','') or 'N/D'}")
        print(f"  Serial  : {serial_dvr or 'N/D'}")
        print(f"  Sufixo  : '{sufixo}' (ultimos digitos do serial)")
        print(f"  Firmware: {firmware_dvr or 'N/D'}")
        print(f"  Build   : {build_dvr or 'N/D'}")
    print(f"  Nova senha admin: '{_mascara(nova_senha_admin)}'" if nova_senha_admin
          else "  Senha admin: mantida (dvr.senha_admin.estrategia = manter)")

    # Auto-detecta canais: deviceInfo > VideoInput > InputProxy > fallback 16
    if not canais and info_eq.get("canais"):
        canais = info_eq["canais"]
        print(f"  Canais  : {canais} (lido do deviceInfo)")
    if not canais:
        try:
            r_vi = requests.get(
                f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels",
                auth=auth, timeout=HTTP_TIMEOUT)
            if r_vi.status_code == 200:
                root_vi = ET.fromstring(r_vi.text)
                n = sum(1 for _ in _xml_iter(root_vi, "VideoInputChannel"))
                if n > 0:
                    canais = n
                    print(f"  Canais  : {canais} (detectado via VideoInput)")
            elif r_vi.status_code == 403:
                r_ip2 = requests.get(
                    f"http://{ip}:{porta}/ISAPI/ContentMgmt/InputProxy/channels",
                    auth=auth, timeout=HTTP_TIMEOUT)
                if r_ip2.status_code == 200:
                    root_ip2 = ET.fromstring(r_ip2.text)
                    n = sum(1 for _ in _xml_iter(root_ip2, "InputProxyChannel"))
                    if n > 0:
                        canais = n
                        print(f"  Canais  : {canais} (detectado via InputProxy/NVR)")
        except Exception:
            pass

    if not canais:
        canais = 16
        print(f"  Canais  : {canais} (fallback padrao)")

    compat, msg_fw = _checar_firmware(firmware_dvr, build_dvr)
    if compat is True:
        print(f"  [OK] {msg_fw}")
        if _firmware_usa_double_verif(firmware_dvr):
            print(f"  [INFO] V4.83+: permissoes incluirao DoubleVerification por canal")
    elif compat is None:
        print(f"  [AVISO] {msg_fw}")
        if not _auto_confirmar:
            resp = input("  Continuar mesmo assim? [s/N]: ").strip().lower()
            if resp not in ("s", "sim", "y", "yes"):
                print(f"  Operacao cancelada.")
                return
        else:
            print(f"  [INFO] Firmware desconhecido — continuando (confirmado pela interface web).")
    else:
        print(f"  [BLOQUEADO] {msg_fw}")
        return

    # ── 4. Lista e remove TODOS os usuarios nao-admin ─────────────────────
    print(f"\n[4/7] Listando e removendo todos os usuarios (exceto admin)...")
    usuarios = _listar_usuarios(ip, porta, auth)
    if not usuarios:
        print("  AVISO  Lista vazia — permissao insuficiente")
        return

    nomes     = _resolver_nomes(ip, porta, auth, usuarios)
    uid_admin = next((u["id"] for u in usuarios if u["inherent"]), "1")

    print(f"  Encontrados: {len(usuarios)}")
    removidos = 0
    for u in usuarios:
        nome = nomes.get(u["id"], u["userName"])
        if u["inherent"]:
            print(f"    id={u['id']:>3}  {nome:<22} MANTIDO (admin protegido)")
            continue
        print(f"    id={u['id']:>3}  {nome:<22} removendo...")
        if _apagar_usuario(ip, porta, auth, u["id"], nome):
            removidos += 1

    print(f"  Removidos: {removidos}")

    # ── 5. Cria novos usuarios ────────────────────────────────────────────
    print(f"\n[5/7] Criando {len(USUARIOS_NOVOS)} novos usuarios...")

    sess5b, sess5b_tag, _, _, aes5b = _session_login(ip, porta, senha_ok)
    if sess5b:
        print(f"  [INFO] Session Login OK — usando autenticação AES")

    criados = 0
    for cfg in USUARIOS_NOVOS:
        print(f"\n  → '{cfg['nome']}' nivel={cfg['nivel']} perfil={cfg['perfil']}")
        if _criar_usuario(ip, porta, auth,
                          nome        = cfg["nome"],
                          senha       = cfg["senha"],
                          nivel       = cfg["nivel"],
                          perfil      = cfg["perfil"],
                          canais      = canais,
                          firmware    = firmware_dvr,
                          session     = sess5b,
                          session_tag = sess5b_tag,
                          aes_key     = aes5b):
            criados += 1

    # ── 6. Altera senha do admin ──────────────────────────────────────────
    print(f"\n[6/7] Alterando senha do admin...")
    print(f"  Serial       : {serial_dvr or 'N/D'}")
    print(f"  Sufixo serial: '{sufixo}'")
    if nova_senha_admin:
        print(f"  Nova senha   : '{_mascara(nova_senha_admin)}'")
        senha_alterada = _alterar_senha_admin(ip, porta, auth, uid_admin, nova_senha_admin)
    else:
        print("  Mantida (dvr.senha_admin.estrategia = manter)")
        senha_alterada = True

    # ── 7. Verifica nova autenticacao ─────────────────────────────────────
    print(f"\n[7/7] Verificando nova senha do admin...")
    if not nova_senha_admin:
        print("  (senha mantida, nada a verificar)")
    else:
        auth_nova, _ = _autenticar(ip, porta, USUARIO_MASTER, [nova_senha_admin], verbose=False)
        if auth_nova:
            print(f"  OK  Nova senha '{_mascara(nova_senha_admin)}' autenticou com sucesso")
        else:
            print(f"  AVISO  Nova senha nao autenticou — verifique manualmente")

    # ── Resumo ─────────────────────────────────────────────────────────────
    print(f"\n{SEP62}")
    status = "OK" if (criados == len(USUARIOS_NOVOS) and senha_alterada) else "PARCIAL"
    print(f"  [{status}] {ip}:{porta}")
    print(f"  Removidos      : {removidos}")
    print(f"  Criados        : {criados}/{len(USUARIOS_NOVOS)}")
    print(f"  Senha admin    : {('alterada → ' + _mascara(nova_senha_admin)) if (senha_alterada and nova_senha_admin) else ('mantida' if senha_alterada else 'NAO alterada')}")
    print(f"  Concluido      : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"{SEP62}\n")


# =============================================================================
# NOVO DVR — novo_dvr
# =============================================================================

def novo_dvr(ip, senha, porta_http=PORTA_HTTP_PADRAO, canais=None, _auto_confirmar=False):
    """
    Configura um DVR novo ou recém-resetado que ainda não tem a senha padrão.
    Autentica com a senha fornecida e cadastra os 3 usuários padrao.
    NAO remove usuarios existentes, NAO altera a senha do admin.

    Ideal para DVRs que chegam de fábrica ou foram resetados com senha conhecida.

    Passos:
      1. Verifica conectividade
      2. Autentica com: admin / <senha fornecida>
      3. Verifica firmware (avisa se desconhecido)
      4. Cadastra os usuarios padrao:
           tecnico  / <senha tecnico>  → Operator, todas as permissoes menos log
           sistema  / <senha sistema>      → Viewer, minimo + visualizacao ao vivo
           unidade  / <senha unidade>  → Viewer, minimo + visualizacao ao vivo

    Parametros:
      ip         : endereco IP do DVR
      senha      : senha atual do admin (ex: "<senha>", "<senha>", senha de fabrica)
      porta_http : porta HTTP (padrao: dvr.porta_http_padrao)
      canais     : numero de canais; se None, detecta automaticamente

    Exemplos:
      novo_dvr("10.99.18.100", "<senha>")
      novo_dvr("10.99.19.40",   "<senha>", porta_http=80)
      novo_dvr("10.99.20.50",   "<senha>", canais=8)
    """
    ip    = str(ip).strip()
    porta = int(porta_http)
    senha = str(senha).strip()

    _titulo(f"NOVO DVR — CADASTRAR USUARIOS  |  {ip}:{porta}")
    print(f"  Canais  : {canais if canais else 'auto-detectar'}")
    print(f"  Hora    : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")

    # ── 1. Conectividade ──────────────────────────────────────────────────
    print(f"\n[1/4] Verificando porta {porta}...")
    if not _ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return
    print(f"  OK  {ip}:{porta} acessivel")

    # ── 2. Autentica com a senha fornecida ────────────────────────────────
    print(f"\n[2/4] Autenticando como admin / {_mascara(senha)}...")
    auth, senha_ok = _autenticar(ip, porta, USUARIO_MASTER, [senha], verbose=True)
    if not auth:
        print(f"  FALHA  Senha '{_mascara(senha)}' nao autenticou. Encerrando.")
        return

    # ── 3. Firmware e detecção de canais ─────────────────────────────────
    print(f"\n[3/4] Verificando firmware...")
    info_eq      = _obter_info_equipamento(ip, porta, auth)
    firmware_dvr = info_eq.get("firmware", "")
    build_dvr    = info_eq.get("build", "")

    if info_eq:
        print(f"  Modelo  : {info_eq.get('modelo','') or 'N/D'}")
        print(f"  Serial  : {info_eq.get('serial','') or 'N/D'}")
        print(f"  Firmware: {firmware_dvr or 'N/D'}")
        print(f"  Build   : {build_dvr or 'N/D'}")

        # Prioridade: canais do argumento > deviceInfo > ISAPI > fallback
        if not canais and info_eq.get("canais"):
            canais = info_eq["canais"]
            print(f"  Canais  : {canais} (lido do deviceInfo)")

        if not canais:
            try:
                r_vi = requests.get(
                    f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels",
                    auth=auth, timeout=HTTP_TIMEOUT)
                if r_vi.status_code == 200:
                    root_vi = ET.fromstring(r_vi.text)
                    n = sum(1 for _ in _xml_iter(root_vi, "VideoInputChannel"))
                    if n > 0:
                        canais = n
                        print(f"  Canais  : {canais} (detectado via VideoInput)")
                elif r_vi.status_code == 403:
                    r_ip2 = requests.get(
                        f"http://{ip}:{porta}/ISAPI/ContentMgmt/InputProxy/channels",
                        auth=auth, timeout=HTTP_TIMEOUT)
                    if r_ip2.status_code == 200:
                        root_ip2 = ET.fromstring(r_ip2.text)
                        n = sum(1 for _ in _xml_iter(root_ip2, "InputProxyChannel"))
                        if n > 0:
                            canais = n
                            print(f"  Canais  : {canais} (detectado via InputProxy/NVR)")
            except Exception:
                pass

    if not canais:
        canais = 16
        print(f"  Canais  : {canais} (fallback padrao)")

    compat, msg_fw = _checar_firmware(firmware_dvr, build_dvr)
    if compat is True:
        print(f"  [OK] {msg_fw}")
        if _firmware_usa_double_verif(firmware_dvr):
            print(f"  [INFO] V4.83+: permissoes incluirao DoubleVerification por canal")
    elif compat is None:
        print(f"  [AVISO] {msg_fw}")
        if not _auto_confirmar:
            resp = input("  Continuar mesmo assim? [s/N]: ").strip().lower()
            if resp not in ("s", "sim", "y", "yes"):
                print(f"  Operacao cancelada.")
                return
        else:
            print(f"  [INFO] Firmware desconhecido — continuando (confirmado pela interface web).")
    else:
        print(f"  [BLOQUEADO] {msg_fw}")
        return

    # ── 4. Cadastra usuarios ──────────────────────────────────────────────
    print(f"\n[4/4] Criando {len(USUARIOS_NOVOS)} usuarios padrao...")

    # Tenta Session Login para usar o algoritmo AES correto (V4.83+)
    sess, sess_tag, _, _, aes_k = _session_login(ip, porta, senha)
    if sess:
        print(f"  [INFO] Session Login OK — usando autenticação AES")
    else:
        print(f"  [AVISO] Session Login falhou — usando Digest Auth (pode falhar em V4.83)")

    criados = 0
    for cfg in USUARIOS_NOVOS:
        print(f"\n  → '{cfg['nome']}' nivel={cfg['nivel']} perfil={cfg['perfil']}")
        if _criar_usuario(ip, porta, auth,
                          nome         = cfg["nome"],
                          senha        = cfg["senha"],
                          nivel        = cfg["nivel"],
                          perfil       = cfg["perfil"],
                          canais       = canais,
                          firmware     = firmware_dvr,
                          session      = sess,
                          session_tag  = sess_tag,
                          aes_key      = aes_k):
            criados += 1

    # ── Resumo ─────────────────────────────────────────────────────────────
    print(f"\n{SEP62}")
    status = "OK" if criados == len(USUARIOS_NOVOS) else "PARCIAL"
    print(f"  [{status}] {ip}:{porta}")
    print(f"  Criados   : {criados}/{len(USUARIOS_NOVOS)}")
    print(f"  Concluido : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"  Obs: senha admin NAO alterada — use atualizar_usuarios_ip para workflow completo")
    print(f"{SEP62}\n")


# =============================================================================
# NOVO DVR TERCEIRIZADO — novo_dvr_terceirizado
# =============================================================================

# Usuarios esperados num DVR terceirizado (base + temp) — lidos do credentials.json
_USUARIOS_TERCEIRIZADO = _CREDS.get("usuarios_terceirizado") or _CREDS["usuarios_padrao"]


def novo_dvr_terceirizado(ip, senha, porta_http=PORTA_HTTP_PADRAO, canais=None, _auto_confirmar=False):
    """
    Verifica e completa o cadastro de usuários num DVR entregue por terceiro.

    Diferente de novo_dvr (que cadastra sem verificar), esta função:
      1. Lista os usuários já existentes no DVR
      2. Compara com o conjunto esperado (tecnico, sistema, unidade, temp)
      3. Cria SOMENTE os que estiverem AUSENTES
      4. Não remove nem altera usuários existentes
      5. Não altera a senha do admin

    Usuários gerenciados:
      tecnico  / <senha tecnico>   → Operator  (todas as permissões menos log)
      sistema  / <senha sistema>       → Viewer    (preview ao vivo)
      unidade  / <senha unidade>   → Viewer    (preview ao vivo)
      temp     / <senha temp>      → Operator  (TODAS as permissões — acesso total)

    Parâmetros:
      ip         : endereço IP do DVR
      senha      : senha atual do admin
      porta_http : porta HTTP (padrão: dvr.porta_http_padrao)
      canais     : número de canais; None = detecta automaticamente

    Exemplos:
      novo_dvr_terceirizado("10.99.18.100", "<prefixo_senha_admin>751")
      novo_dvr_terceirizado("10.99.19.40",   "<senha>", porta_http=80)
      novo_dvr_terceirizado("10.99.20.50",   "<senha>",   canais=8)
    """
    ip    = str(ip).strip()
    porta = int(porta_http)
    senha = str(senha).strip()

    _titulo(f"DVR TERCEIRIZADO — VERIFICAR/COMPLETAR USUARIOS  |  {ip}:{porta}")
    print(f"  Canais  : {canais if canais else 'auto-detectar'}")
    print(f"  Hora    : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")

    # ── 1. Conectividade ──────────────────────────────────────────────────
    print(f"\n[1/5] Verificando porta {porta}...")
    if not _ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return
    print(f"  OK  {ip}:{porta} acessivel")

    # ── 2. Autentica ──────────────────────────────────────────────────────
    print(f"\n[2/5] Autenticando como admin / {_mascara(senha)}...")
    auth, senha_ok = _autenticar(ip, porta, USUARIO_MASTER, [senha], verbose=True)
    if not auth:
        print(f"  FALHA  Senha '{_mascara(senha)}' nao autenticou. Encerrando.")
        return

    # ── 3. Firmware e canais ──────────────────────────────────────────────
    print(f"\n[3/5] Verificando firmware e canais...")
    info_eq      = _obter_info_equipamento(ip, porta, auth)
    firmware_dvr = info_eq.get("firmware", "")
    build_dvr    = info_eq.get("build", "")

    if info_eq:
        print(f"  Modelo  : {info_eq.get('modelo','') or 'N/D'}")
        print(f"  Serial  : {info_eq.get('serial','') or 'N/D'}")
        print(f"  Firmware: {firmware_dvr or 'N/D'}")
        print(f"  Build   : {build_dvr or 'N/D'}")

        if not canais and info_eq.get("canais"):
            canais = info_eq["canais"]
            print(f"  Canais  : {canais} (lido do deviceInfo)")

    if not canais:
        try:
            r_vi = requests.get(
                f"http://{ip}:{porta}/ISAPI/System/Video/inputs/channels",
                auth=auth, timeout=HTTP_TIMEOUT)
            if r_vi.status_code == 200:
                root_vi = ET.fromstring(r_vi.text)
                n = sum(1 for _ in _xml_iter(root_vi, "VideoInputChannel"))
                if n > 0:
                    canais = n
                    print(f"  Canais  : {canais} (detectado via VideoInput)")
            elif r_vi.status_code == 403:
                r_ip2 = requests.get(
                    f"http://{ip}:{porta}/ISAPI/ContentMgmt/InputProxy/channels",
                    auth=auth, timeout=HTTP_TIMEOUT)
                if r_ip2.status_code == 200:
                    root_ip2 = ET.fromstring(r_ip2.text)
                    n = sum(1 for _ in _xml_iter(root_ip2, "InputProxyChannel"))
                    if n > 0:
                        canais = n
                        print(f"  Canais  : {canais} (detectado via InputProxy/NVR)")
        except Exception:
            pass

    if not canais:
        canais = 16
        print(f"  Canais  : {canais} (fallback padrao)")

    compat, msg_fw = _checar_firmware(firmware_dvr, build_dvr)
    if compat is True:
        print(f"  [OK] {msg_fw}")
    elif compat is None:
        print(f"  [AVISO] {msg_fw}")
        if not _auto_confirmar:
            resp = input("  Continuar mesmo assim? [s/N]: ").strip().lower()
            if resp not in ("s", "sim", "y", "yes"):
                print(f"  Operacao cancelada.")
                return
        else:
            print(f"  [INFO] Firmware desconhecido — continuando (confirmado pela interface web).")
    else:
        print(f"  [BLOQUEADO] {msg_fw}")
        return

    # ── 4. Verifica usuários existentes ───────────────────────────────────
    print(f"\n[4/5] Verificando usuarios existentes...")
    usuarios_atuais = _listar_usuarios(ip, porta, auth)
    if usuarios_atuais is None:
        print("  AVISO  Nao foi possivel listar usuarios — permissao insuficiente")
        return

    nomes_atuais = set()
    try:
        nomes_resolvidos = _resolver_nomes(ip, porta, auth, usuarios_atuais)
        nomes_atuais = {n.lower() for n in nomes_resolvidos.values()}
    except Exception:
        nomes_atuais = {u.get("userName", "").lower() for u in usuarios_atuais}

    print(f"  Usuarios encontrados ({len(usuarios_atuais)}):")
    for u in usuarios_atuais:
        try:
            nome_exib = nomes_resolvidos.get(u["id"], u["userName"])
        except Exception:
            nome_exib = u.get("userName", u["id"])
        marcador = "✓" if any(
            nome_exib.lower() == cfg["nome"].lower()
            for cfg in _USUARIOS_TERCEIRIZADO
        ) else " "
        print(f"    [{marcador}] id={u['id']:>3}  {nome_exib:<22}  {u.get('userLevel','?')}")

    ausentes = [
        cfg for cfg in _USUARIOS_TERCEIRIZADO
        if cfg["nome"].lower() not in nomes_atuais
    ]
    ja_presentes = [
        cfg["nome"] for cfg in _USUARIOS_TERCEIRIZADO
        if cfg["nome"].lower() in nomes_atuais
    ]

    if ja_presentes:
        print(f"\n  Ja presentes: {', '.join(ja_presentes)}")
    if not ausentes:
        print(f"\n  [OK] Todos os usuarios esperados ja estao cadastrados.")
        print(f"  Nenhuma alteracao necessaria.")
        print(f"\n{SEP62}")
        print(f"  [OK] {ip}:{porta} — sem alteracoes")
        print(f"  Concluido : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
        print(f"{SEP62}\n")
        return

    print(f"\n  Ausentes ({len(ausentes)}): {', '.join(c['nome'] for c in ausentes)}")

    # ── 5. Cadastra os ausentes ───────────────────────────────────────────
    print(f"\n[5/5] Cadastrando {len(ausentes)} usuario(s) ausente(s)...")

    # Session Login para algoritmo AES (V4.83+)
    sess, sess_tag, _, _, aes_k = _session_login(ip, porta, senha_ok)
    if sess:
        print(f"  [INFO] Session Login OK — usando autenticação AES")
    else:
        print(f"  [AVISO] Session Login falhou — usando Digest Auth")

    criados = 0
    for cfg in ausentes:
        print(f"\n  → '{cfg['nome']}' nivel={cfg['nivel']} perfil={cfg['perfil']}"
              + (" ← ACESSO TOTAL" if cfg["nome"] == "temp" else ""))
        if _criar_usuario(ip, porta, auth,
                          nome        = cfg["nome"],
                          senha       = cfg["senha"],
                          nivel       = cfg["nivel"],
                          perfil      = cfg["perfil"],
                          canais      = canais,
                          firmware    = firmware_dvr,
                          session     = sess,
                          session_tag = sess_tag,
                          aes_key     = aes_k):
            criados += 1

    # ── Resumo ─────────────────────────────────────────────────────────────
    print(f"\n{SEP62}")
    status = "OK" if criados == len(ausentes) else "PARCIAL"
    print(f"  [{status}] {ip}:{porta}")
    print(f"  Ja existiam  : {len(ja_presentes)}/{len(_USUARIOS_TERCEIRIZADO)} usuarios")
    print(f"  Criados agora: {criados}/{len(ausentes)} ausentes")
    print(f"  Concluido    : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"  Obs: senha admin NAO alterada")
    print(f"{SEP62}\n")

# =============================================================================
# DELETAR USUARIO TEMP
# =============================================================================

def deletar_usuario_temp(ip, senha, porta_http=PORTA_HTTP_PADRAO, _auto_confirmar=False):
    """
    Remove o usuario 'temp' do DVR (criado por novo_dvr_terceirizado).
    Autentica com admin / <senha informada>.

    Passos:
      1. Verifica conectividade
      2. Autentica como admin com a senha fornecida
      3. Lista usuarios e localiza 'temp'
      4. Remove 'temp'
    """
    ip    = str(ip).strip()
    porta = int(porta_http)
    senha = str(senha).strip()

    _titulo(f"DELETAR USUARIO TEMP  |  {ip}:{porta}")
    print(f"  Hora    : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")

    # 1. Conectividade
    print(f"\n[1/4] Verificando porta {porta}...")
    if not _ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return
    print(f"  OK  {ip}:{porta} acessivel")

    # 2. Autentica
    print(f"\n[2/4] Autenticando como admin / {_mascara(senha)}...")
    auth, _ = _autenticar(ip, porta, USUARIO_MASTER, [senha], verbose=True)
    if not auth:
        print(f"  FALHA  Senha nao autenticou. Encerrando.")
        return

    # 3. Lista usuarios
    print(f"\n[3/4] Listando usuarios...")
    usuarios = _listar_usuarios(ip, porta, auth)
    if not usuarios:
        print("  AVISO  Lista vazia ou permissao insuficiente")
        return

    nomes    = _resolver_nomes(ip, porta, auth, usuarios)
    temp_uid  = None
    temp_nome = "temp"
    for u in usuarios:
        nome = nomes.get(u["id"], u["userName"])
        marcador = ">" if nome.lower() == "temp" and not u["inherent"] else " "
        print(f"    [{marcador}] id={u['id']:>3}  {nome}")
        if nome.lower() == "temp" and not u["inherent"]:
            temp_uid  = u["id"]
            temp_nome = nome

    if not temp_uid:
        print(f"\n  Resultado: usuario 'temp' nao encontrado no DVR.")
        print(f"  Nenhuma alteracao realizada.")
        print(f"\n{SEP62}")
        print(f"  [OK] {ip}:{porta} — sem alteracoes")
        print(f"  Concluido : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
        print(f"{SEP62}\n")
        return

    # 4. Remove temp
    print(f"\n[4/4] Removendo usuario 'temp' (id={temp_uid})...")
    ok = _apagar_usuario(ip, porta, auth, temp_uid, temp_nome)

    # Confirma relendo a lista (alguns firmwares respondem 200 sem remover)
    if ok:
        restantes = _listar_usuarios(ip, porta, auth)
        if any(str(u["id"]) == str(temp_uid) for u in restantes):
            print(f"  AVISO  id={temp_uid} ainda aparece na lista apos o DELETE")
            ok = False

    print(f"\n{SEP62}")
    print(f"  [{'OK' if ok else 'FALHA'}] {ip}:{porta}")
    print(f"  Usuario removido : {'temp' if ok else 'nao removido — verifique permissoes'}")
    print(f"  Concluido : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"{SEP62}\n")


# =============================================================================
# DELETAR TODOS OS USUARIOS (exceto admin)
# =============================================================================

def deletar_usuarios(ip, senha, porta_http=PORTA_HTTP_PADRAO, _auto_confirmar=False):
    """
    Remove TODOS os usuarios nao-admin do DVR.
    O admin (inherent=true) e sempre mantido e nunca pode ser removido.
    Autentica com admin / <senha informada>.

    Passos:
      1. Verifica conectividade
      2. Autentica como admin
      3. Lista e remove todos os usuarios nao-admin
    """
    ip    = str(ip).strip()
    porta = int(porta_http)
    senha = str(senha).strip()

    _titulo(f"DELETAR TODOS OS USUARIOS (exceto admin)  |  {ip}:{porta}")
    print(f"  Hora    : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")

    # 1. Conectividade
    print(f"\n[1/3] Verificando porta {porta}...")
    if not _ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return
    print(f"  OK  {ip}:{porta} acessivel")

    # 2. Autentica
    print(f"\n[2/3] Autenticando como admin / {_mascara(senha)}...")
    auth, _ = _autenticar(ip, porta, USUARIO_MASTER, [senha], verbose=True)
    if not auth:
        print(f"  FALHA  Senha nao autenticou. Encerrando.")
        return

    # 3. Lista e remove
    print(f"\n[3/3] Listando e removendo todos os usuarios (exceto admin)...")
    usuarios = _listar_usuarios(ip, porta, auth)
    if not usuarios:
        print("  AVISO  Lista vazia ou permissao insuficiente")
        return

    nomes = _resolver_nomes(ip, porta, auth, usuarios)
    print(f"  Encontrados: {len(usuarios)}")

    removidos = 0
    for u in usuarios:
        nome = nomes.get(u["id"], u["userName"])
        if u["inherent"]:
            print(f"    id={u['id']:>3}  {nome:<22} MANTIDO (admin protegido)")
            continue
        print(f"    id={u['id']:>3}  {nome:<22} removendo...")
        if _apagar_usuario(ip, porta, auth, u["id"], nome):
            removidos += 1

    nao_admin = sum(1 for u in usuarios if not u["inherent"])
    print(f"\n{SEP62}")
    status = "OK" if removidos == nao_admin else "PARCIAL"
    print(f"  [{status}] {ip}:{porta}")
    print(f"  Removidos : {removidos}/{nao_admin}")
    print(f"  Concluido : {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"{SEP62}\n")


_COMANDOS = {
    "serial":   ("verificar_serial",   "Exibir serial, firmware e compatibilidade"),
    "usuarios": ("atualizar_usuarios", "Atualizar usuarios padrao do DVR (Hikvision/JFL)"),
    "usuarios-ip": ("atualizar_usuarios_ip", "Atualizar usuarios por IP direto (sem JSON)"),
    "novo":        ("novo_dvr",              "Cadastrar usuarios em DVR novo (sem reset)"),
}

if __name__ == "__main__":
    args = sys.argv[1:]

    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        print("Comandos:")
        for cmd, (_, desc) in _COMANDOS.items():
            print(f"  {cmd:<12} {desc}")
        sys.exit(0)

    cmd    = args[0].lower()
    codigo = args[1] if len(args) > 1 else None

    porta_http = PORTA_HTTP_PADRAO
    for i, a in enumerate(args):
        if a in ("--porta", "-p") and i + 1 < len(args):
            try:
                porta_http = int(args[i + 1])
            except ValueError:
                pass

    if not codigo:
        print(f"Uso: python configurar_dvr.py {cmd} <codigo> [--porta N] (padrao {PORTA_HTTP_PADRAO})")
        sys.exit(1)

    funcoes = {
        "serial":   lambda: verificar_serial(codigo, porta_http),
        "usuarios":    lambda: atualizar_usuarios(codigo, porta_http),
        "usuarios-ip": lambda: atualizar_usuarios_ip(codigo, porta_http),
        "novo":        lambda: novo_dvr(codigo, porta_http),
    }

    if cmd not in funcoes:
        print(f"Comando desconhecido: '{cmd}'. Disponíveis: {', '.join(_COMANDOS)}")
        sys.exit(1)

    funcoes[cmd]()