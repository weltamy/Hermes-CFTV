"""
importar_config.py - Importa arquivo de configuracao em DVR novo/resetado
=========================================================================
Confirmado via HAR + source JS (websdk.js) no DS-7208HGHI-M1/T V4.83.613

Endpoint:  PUT /ISAPI/System/configurationData?secretkey=<senha>
Autenticacao: Session Login (nao Digest)
Body: conteudo binario bruto do arquivo
DVR reinicia automaticamente apos aceitar o arquivo.
Apos reinicio volta na porta HTTP definida no arquivo importado.

-----------------------------------------------------------------
  ESTRUTURA DE ARQUIVOS
-----------------------------------------------------------------

  Os arquivos de configuracao ficam na pasta configs/ dentro do
  mesmo diretorio deste script:

    cftv_app/
      importar_config.py
      credentials.json
      configs/
        DS-7208HGHI-M1-CVBS.bin   ← nome = modelo sanitizado + .bin
        DS-7604NI-K1.bin
        DS-7608NI-K2.bin
        ...

  Regra de nomenclatura:
    • Use o modelo exato retornado pelo DVR (exibido em [3/5])
    • Substitua '/' por '-'  (ex: M1/CVBS → M1-CVBS)
    • Salve como <modelo>.bin na pasta configs/

  O script tenta correspondencia progressiva — se o arquivo
  DS-7208HGHI-M1-CVBS.bin nao existir, tenta DS-7208HGHI-M1.bin,
  depois DS-7208HGHI.bin. Util quando varios submodelos
  compartilham a mesma config.

-----------------------------------------------------------------
  USO NO IDLE
-----------------------------------------------------------------

  importar_config("10.99.18.100", "<senha>")
  importar_config("10.99.19.40",   "<senha>", porta_http=80)
  importar_config("10.99.20.50",   "<senha>", senha_arquivo="<senha_arquivo>")

  # Forcar arquivo especifico (override do modelo automatico):
  importar_config("10.99.18.100", "<senha>", nome_arquivo="DS-7208HGHI-M1-CVBS.bin")

  Parametros:
    ip             : IP do DVR
    senha_admin    : senha atual do admin
    porta_http     : porta HTTP (padrao 80 para DVR novo)
    senha_arquivo  : senha de criptografia do arquivo (padrao definido em credentials.json)
    nome_arquivo   : nome do arquivo em configs/ — se None, detecta pelo modelo do DVR

-----------------------------------------------------------------

Uso no terminal:
  python importar_config.py 10.99.18.100 <senha>
  python importar_config.py 10.99.19.40   <senha> --porta 80
  python importar_config.py 10.99.19.40   <senha> --porta 80 --senha-arq <senha_arquivo>
  python importar_config.py 10.99.19.40   <senha> --arquivo DS-7208HGHI-M1-CVBS.bin

Dependencias:
  pip install requests pycryptodome
"""

import os
import sys
import re
import time
import hashlib
import json as _json_mod


# =============================================================================
# LOADER DE CREDENCIAIS (credentials.json)
# =============================================================================

def _carregar_credenciais():
    try:
        _b = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        _b = os.getcwd()
    caminho = os.path.join(_b, "credentials.json")
    if not os.path.exists(caminho):
        print(f"ERRO: credentials.json nao encontrado em {_b}")
        sys.exit(1)
    with open(caminho, encoding="utf-8") as f:
        return _json_mod.load(f)

_CREDS = _carregar_credenciais()

try:
    import requests
    from requests.auth import HTTPDigestAuth
except ImportError:
    print("ERRO: pip install requests")
    sys.exit(1)


# =============================================================================
# CONFIGURACAO
# =============================================================================

try:
    _BASE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    _BASE = os.getcwd()

HTTP_TIMEOUT     = 15
TIMEOUT_UPLOAD   = 60          # timeout para envio do arquivo (pode ser grande)
SEP62            = "-" * 62
PASTA_CONFIGS    = os.path.join(_BASE, "configs")
SENHA_ARQ_PADRAO = _CREDS["admin"]["senha_arquivo_config"]
# .bin real tem dezenas de KB; abaixo disso e placeholder/truncado (ignorar no lookup)
_MIN_BIN_BYTES   = 1024


# =============================================================================
# MAPEAMENTO MODELO → ARQUIVO (pasta configs/)
# =============================================================================

def _sanitizar_modelo(modelo: str) -> str:
    """
    Converte o modelo retornado pelo DVR em nome de arquivo seguro.
    Estilo com hífen: 'DS-7208HGHI-M1/CVBS' → 'DS-7208HGHI-M1-CVBS'
    Usado para exibição e como primeira tentativa de lookup.
    """
    return re.sub(r'[/\\]', '-', modelo).replace(' ', '_').strip('-').strip()


def _sanitizar_modelo_sem_barra(modelo: str) -> str:
    """
    Remove a barra sem substituicao: 'DS-7204HGHI-M1/T' → 'DS-7204HGHI-M1T'
    Estilo usado nos arquivos .bin desta instalacao.
    """
    return re.sub(r'[/\\]', '', modelo).replace(' ', '_').strip('-').strip()


def _candidatos_lookup(modelo: str) -> list:
    """
    Gera lista ordenada de nomes candidatos (sem extensao) para o modelo,
    do mais especifico ao mais generico, tentando os dois estilos de
    sanitizacao (com e sem hifen no lugar da barra).

    Ex para 'DS-7208HGHI-M1/CVBS':
      DS-7208HGHI-M1-CVBS   ← estilo hifen, exato
      DS-7208HGHI-M1CVBS    ← estilo sem-barra, exato
      DS-7208HGHI-M1        ← progressivo
      DS-7208HGHI           ← progressivo
      DS                    ← progressivo (raramente chega aqui)
    """
    vistos     = []
    candidatos = []

    def _add(nome):
        if nome and nome not in vistos:
            vistos.append(nome)
            candidatos.append(nome)

    base_hif = _sanitizar_modelo(modelo)          # com hifen
    base_sem = _sanitizar_modelo_sem_barra(modelo) # sem substituicao

    # Exatos primeiro
    _add(base_hif)
    _add(base_sem)

    # Progressivo pelo estilo com-hifen (mais previsivel para novos arquivos)
    partes = base_hif.split("-")
    for i in range(len(partes) - 1, 0, -1):
        _add("-".join(partes[:i]))

    # Progressivo pelo estilo sem-barra
    partes2 = base_sem.split("-")
    for i in range(len(partes2) - 1, 0, -1):
        _add("-".join(partes2[:i]))

    return candidatos


def _localizar_config(modelo: str, nome_arquivo: str = None) -> tuple:
    """
    Localiza o arquivo de configuracao para o modelo do DVR.

    Retorna (caminho_absoluto, nome_usado) ou (None, None) se nao encontrado.

    Estrategia de busca (em ordem):
      1. Se nome_arquivo fornecido → busca exato em configs/ ou como caminho absoluto
      2. Candidatos do modelo, mais especifico ao mais generico,
         tentando estilo com-hifen (DS-7208HGHI-M1-CVBS.bin) e
         sem-barra (DS-7208HGHI-M1CVBS.bin → DS-7208HGHI-M1T.bin)
    """
    # ── Override explícito ────────────────────────────────────────────────────
    if nome_arquivo:
        if os.path.isabs(nome_arquivo) and os.path.isfile(nome_arquivo):
            return nome_arquivo, os.path.basename(nome_arquivo)
        em_configs = os.path.join(PASTA_CONFIGS, nome_arquivo)
        if os.path.isfile(em_configs):
            return em_configs, nome_arquivo
        junto = os.path.join(_BASE, nome_arquivo)
        if os.path.isfile(junto):
            return junto, nome_arquivo
        return None, None

    # ── Detecção automática pelo modelo ───────────────────────────────────────
    if not modelo:
        return None, None

    if not os.path.isdir(PASTA_CONFIGS):
        return None, None

    for candidato in _candidatos_lookup(modelo):
        caminho = os.path.join(PASTA_CONFIGS, candidato + ".bin")
        # Ignora ausentes E placeholders vazios/minusculos (< _MIN_BIN_BYTES):
        # um .bin real tem dezenas de KB; enviar um stub de poucos bytes causa
        # HTTP 400 "Invalid Operation" no DVR.
        if os.path.isfile(caminho) and os.path.getsize(caminho) >= _MIN_BIN_BYTES:
            return caminho, candidato + ".bin"

    return None, None


def _listar_configs_disponiveis() -> list:
    """Retorna lista de arquivos .bin disponíveis em configs/."""
    if not os.path.isdir(PASTA_CONFIGS):
        return []
    return sorted(
        f for f in os.listdir(PASTA_CONFIGS)
        if f.lower().endswith(".bin")
    )


# =============================================================================
# ALGORITMO SESSION LOGIN HIKVISION
# Confirmado via websdk.js (V4.83.613)
# =============================================================================

def _sha256(s):
    if isinstance(s, str):
        s = s.encode()
    return hashlib.sha256(s).hexdigest()


def _encode_pwd(username, salt, senha, challenge, iters):
    """utils.js encodePwd com isIrreversible=true."""
    a = _sha256(username + salt + senha)
    a = _sha256(a + challenge)
    for _ in range(2, iters):
        a = _sha256(a)
    return a


def _session_login(ip, porta, senha_admin):
    """
    Realiza Session Login e retorna (session, session_tag).
    Retorna (None, '') em caso de falha.
    """
    session = requests.Session()
    try:
        r1 = session.get(
            f"http://{ip}:{porta}/ISAPI/Security/sessionLogin/capabilities?username=admin",
            timeout=HTTP_TIMEOUT)
        if r1.status_code != 200:
            return None, ''

        sid   = re.search(r'<sessionID>([^<]+)</sessionID>', r1.text)
        chal  = re.search(r'<challenge>([^<]+)</challenge>', r1.text)
        salt  = re.search(r'<salt>([0-9a-f]+)</salt>', r1.text)
        iters = re.search(r'<iterations>(\d+)</iterations>', r1.text)

        if not (sid and chal and salt):
            return None, ''

        S  = sid.group(1)
        C  = chal.group(1)
        SA = salt.group(1)
        IT = int(iters.group(1)) if iters else 100

        lp    = _encode_pwd("admin", SA, senha_admin, C, IT)
        xml_l = (
            f'<SessionLogin><userName>admin</userName>'
            f'<password>{lp}</password>'
            f'<sessionID>{S}</sessionID>'
            f'<isSessionIDValidLongTerm>false</isSessionIDValidLongTerm>'
            f'<sessionIDVersion>2</sessionIDVersion>'
            f'<isNeedSessionTag>true</isNeedSessionTag></SessionLogin>'
        )
        r2 = session.post(
            f"http://{ip}:{porta}/ISAPI/Security/sessionLogin?timeStamp={int(time.time()*1000)}",
            data=xml_l.encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            timeout=HTTP_TIMEOUT)

        if r2.status_code != 200:
            return None, ''

        st = re.search(r'<sessionTag>([^<]+)</sessionTag>', r2.text)
        return session, (st.group(1) if st else '')

    except Exception as ex:
        print(f"  ERRO Session Login: {type(ex).__name__}: {ex}")
        return None, ''


# =============================================================================
# HELPERS
# =============================================================================

def _ping_http(ip, porta, timeout=4):
    import socket as _s
    try:
        with _s.create_connection((ip, int(porta)), timeout=timeout):
            return True
    except OSError:
        return False


def _mascara(s):
    if not s:
        return ""
    return s[:3] + "*" * max(0, len(s) - 3)


# =============================================================================
# VERIFICACAO DE FIRMWARE MINIMO
# =============================================================================

FIRMWARE_MINIMO = "V4.80"

# Prefixos de modelo que identificam DVRs Hikvision
_PREFIXOS_HIKVISION = ("DS-", "IDS-", "iDS-")


def _is_hikvision(modelo: str) -> bool:
    """Retorna True se o modelo e da marca Hikvision (DS-*, iDS-*, IDS-*)."""
    m = (modelo or "").strip().upper()
    return m.startswith("DS-") or m.startswith("IDS-")


def _firmware_atende_minimo(firmware: str) -> bool:
    """
    Retorna True se firmware >= V4.80.xxx.
    V4.30, V4.70, V4.71 → False
    V4.80, V4.83, V4.85 → True
    """
    fw = (firmware or "").strip()
    if not fw:
        return False
    m = re.match(r"V(\d+)\.(\d+)", fw, re.IGNORECASE)
    if not m:
        return False
    major, minor = int(m.group(1)), int(m.group(2))
    if major > 4:
        return True
    return major == 4 and minor >= 80


def _ler_info_dvr(ip, porta, session=None, session_tag=''):
    """
    Consulta /ISAPI/System/deviceInfo e retorna (firmware, modelo, serial).
    """
    url     = f"http://{ip}:{porta}/ISAPI/System/deviceInfo"
    headers = {"SessionTag": session_tag} if session_tag else {}
    try:
        r = (session.get(url, headers=headers, timeout=HTTP_TIMEOUT)
             if session else requests.get(url, timeout=HTTP_TIMEOUT))
        if r.status_code == 200:
            fw  = re.search(r"<firmwareVersion>([^<]+)</firmwareVersion>", r.text)
            mod = re.search(r"<model>([^<]+)</model>", r.text)
            ser = re.search(r"<serialNumber>([^<]+)</serialNumber>", r.text)
            return (
                fw.group(1).strip()  if fw  else "",
                mod.group(1).strip() if mod else "",
                ser.group(1).strip() if ser else "",
            )
    except Exception as ex:
        print(f"  AVISO  Nao foi possivel ler deviceInfo: {type(ex).__name__}: {ex}")
    return "", "", ""


# =============================================================================
# FUNCAO PRINCIPAL
# =============================================================================

def importar_config(ip, senha_admin, porta_http=80,
                    senha_arquivo=SENHA_ARQ_PADRAO,
                    nome_arquivo=None):
    """
    Importa arquivo de configuracao em DVR via Session Login.

    O arquivo e selecionado automaticamente pelo modelo do DVR a partir
    da pasta configs/. Use nome_arquivo para forcar um arquivo especifico.

    Endpoint confirmado via websdk.js (DS-7208HGHI-M1/T V4.83.613):
      PUT /ISAPI/System/configurationData?secretkey=<senha_arquivo>
      Content-Type: application/octet-stream

    DVR reinicia automaticamente e volta na porta HTTP definida no arquivo importado.

    Parametros
    ----------
    ip             : IP do DVR (porta 80 para DVR novo de fabrica)
    senha_admin    : senha atual do admin
    porta_http     : porta HTTP (padrao 80)
    senha_arquivo  : senha de criptografia do arquivo (padrao em credentials.json)
    nome_arquivo   : nome do arquivo em configs/ — None = detecta pelo modelo

    Exemplos
    --------
    importar_config("10.99.18.100", "<senha>")
    importar_config("10.99.19.40",   "<senha>", porta_http=80)
    importar_config("10.99.19.40",   "<senha>", senha_arquivo="<senha_arquivo>")
    importar_config("10.99.19.40",   "<senha>", nome_arquivo="DS-7208HGHI-M1-CVBS.bin")
    """
    ip    = str(ip).strip()
    porta = int(porta_http)

    print(f"\n{SEP62}")
    print(f"  IMPORTAR CONFIG DVR  |  {ip}:{porta}")
    print(f"  Hora    : {__import__('datetime').datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(SEP62)

    # ── 1. Conectividade ──────────────────────────────────────────────────────
    print(f"\n[1/5] Verificando porta {porta}...")
    if not _ping_http(ip, porta):
        print(f"  FALHA  {ip}:{porta} inacessivel")
        return
    print(f"  OK    {ip}:{porta} acessivel")

    # ── 2. Session Login ──────────────────────────────────────────────────────
    print(f"\n[2/5] Autenticando via Session Login...")
    session, session_tag = _session_login(ip, porta, senha_admin)
    if not session:
        print(f"  Session Login falhou - tentando Digest Auth para diagnostico...")
        auth_test = HTTPDigestAuth("admin", senha_admin)
        try:
            r_test = requests.get(
                f"http://{ip}:{porta}/ISAPI/System/deviceInfo",
                auth=auth_test, timeout=HTTP_TIMEOUT)
            if r_test.status_code == 200:
                print(f"  Digest Auth OK mas Session Login falhou.")
                print(f"  Continuando com Session Tag vazia...")
                session     = requests.Session()
                session_tag = ''
            else:
                print(f"  FALHA  Autenticacao negada (HTTP {r_test.status_code})")
                print(f"  Verifique a senha admin: '{_mascara(senha_admin)}'")
                return
        except Exception as ex:
            print(f"  ERRO: {type(ex).__name__}: {ex}")
            return
    else:
        tag_exib = session_tag[:16] + '...' if len(session_tag) > 16 else session_tag
        print(f"  OK    Session Tag: {tag_exib}")

    # ── 3. Firmware e modelo ──────────────────────────────────────────────────
    print(f"\n[3/5] Lendo firmware e modelo do DVR...")
    fw_str, fw_modelo, fw_serial = _ler_info_dvr(ip, porta, session, session_tag)

    if fw_str or fw_modelo:
        print(f"  Modelo  : {fw_modelo or 'N/D'}")
        print(f"  Serial  : {fw_serial or 'N/D'}")
        print(f"  Firmware: {fw_str    or 'N/D'}")
    else:
        print(f"  AVISO  Nao foi possivel ler deviceInfo.")

    # ── 4. Verificar firmware minimo (>= V4.80) — apenas Hikvision ───────────
    print(f"\n[4/5] Verificando firmware...")
    if _is_hikvision(fw_modelo):
        if not _firmware_atende_minimo(fw_str):
            print()
            print(f"  BLOQUEADO  Firmware '{fw_str or 'nao detectado'}' e anterior a {FIRMWARE_MINIMO}.xxx")
            print(f"             A importacao de config requer firmware {FIRMWARE_MINIMO} ou superior.")
            print(f"             Atualize o firmware do DVR antes de prosseguir.")
            print(f"\n{SEP62}\n")
            return
        print(f"  OK    Firmware {fw_str} atende ao minimo ({FIRMWARE_MINIMO})")
    else:
        print(f"  OK    Fabricante nao-Hikvision — verificacao de firmware nao aplicavel.")
        if fw_str:
            print(f"        Firmware detectado: {fw_str} (apenas informativo)")

    # ── 5. Localizar arquivo de configuracao ──────────────────────────────────
    print(f"\n[5/6] Localizando arquivo de configuracao...")

    caminho, nome_usado = _localizar_config(fw_modelo, nome_arquivo)

    if not caminho:
        modelo_san = _sanitizar_modelo(fw_modelo) if fw_modelo else "MODELO-DESCONHECIDO"
        print()
        print(f"  BLOQUEADO  Nenhum arquivo de config encontrado para este modelo.")
        print(f"  Modelo detectado : {fw_modelo or 'nao detectado'}")
        print(f"  Nome esperado    : {modelo_san}.bin  (em configs/)")
        print()
        disponiveis = _listar_configs_disponiveis()
        if disponiveis:
            print(f"  Arquivos disponíveis em configs/ ({len(disponiveis)}):")
            for arq in disponiveis:
                print(f"    • {arq}")
        else:
            print(f"  A pasta configs/ esta vazia.")
        print(f"\n  Para adicionar: salve o arquivo como configs/{modelo_san}.bin")
        print(f"\n{SEP62}\n")
        return

    tamanho_kb = round(os.path.getsize(caminho) / 1024, 1)
    if nome_arquivo:
        print(f"  Arquivo  : {nome_usado}  (override manual)")
    else:
        print(f"  Modelo   : {fw_modelo}")
        print(f"  Arquivo  : {nome_usado}  (detectado automaticamente)")
    print(f"  Tamanho  : {tamanho_kb} KB")
    print(f"  Caminho  : {caminho}")

    # ── 6. Enviar arquivo de configuracao ─────────────────────────────────────
    print(f"\n[6/6] Enviando configuracao...")
    print(f"  Endpoint : PUT /ISAPI/System/configurationData?secretkey=***")

    url     = f"http://{ip}:{porta}/ISAPI/System/configurationData?secretkey={senha_arquivo}"
    headers = {
        "Content-Type":      "application/octet-stream",
        "If-Modified-Since": "0",
        "X-Requested-With":  "XMLHttpRequest",
    }
    if session_tag:
        headers["SessionTag"] = session_tag

    try:
        with open(caminho, "rb") as f:
            dados = f.read()

        r = session.put(url, data=dados, headers=headers, timeout=TIMEOUT_UPLOAD)
        print(f"  HTTP {r.status_code}")

        if r.status_code in (200, 201, 204):
            print(f"\n  OK  Configuracao aceita pelo DVR.")
            print(f"  O DVR esta reiniciando — aguarde ~2 minutos.")
            print("  Apos reinicio ele voltara na porta HTTP definida no arquivo importado.")
        elif r.status_code == 401:
            print(f"  FALHA  Nao autorizado — Session Tag invalida ou expirada.")
        elif r.status_code == 403:
            print(f"  FALHA  Permissao negada.")
            try:
                import xml.etree.ElementTree as ET
                root = ET.fromstring(r.text)
                for tag in ['statusString', 'subStatusCode']:
                    for c in root.iter():
                        if c.tag.split('}')[-1].lower() == tag.lower():
                            val = (c.text or '').strip()
                            if val:
                                print(f"  DVR   {tag}: {val}")
            except Exception:
                print(f"  Resp  {r.text[:200]}")
        else:
            print(f"  FALHA  HTTP {r.status_code}")
            print(f"  Resp  {r.text[:300]}")

    except requests.Timeout:
        print(f"  TIMEOUT  O DVR demorou mais de {TIMEOUT_UPLOAD}s para responder.")
        print(f"  Isso pode ser normal — verifique se o DVR reiniciou.")
    except Exception as ex:
        print(f"  ERRO: {type(ex).__name__}: {ex}")

    print(f"\n{SEP62}\n")


# =============================================================================
# INTERFACE DE TERMINAL
# =============================================================================

if __name__ == "__main__":
    args = sys.argv[1:]

    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        sys.exit(0)

    if len(args) < 2:
        print("Uso: python importar_config.py <ip> <senha_admin> [opcoes]")
        print("     --porta     <porta>   porta HTTP (padrao 80)")
        print("     --senha-arq <senha>   senha do arquivo (padrao credentials.json)")
        print("     --arquivo   <nome>    forcra arquivo especifico em configs/")
        sys.exit(1)

    _ip           = args[0]
    _senha        = args[1]
    _porta        = 80
    _senha_arq    = SENHA_ARQ_PADRAO
    _nome_arquivo = None

    i = 2
    while i < len(args):
        a = args[i]
        if a in ("--porta", "-p") and i + 1 < len(args):
            try:
                _porta = int(args[i + 1])
            except ValueError:
                pass
            i += 2
        elif a in ("--senha-arq", "--senha_arq") and i + 1 < len(args):
            _senha_arq = args[i + 1]
            i += 2
        elif a in ("--arquivo", "-a") and i + 1 < len(args):
            _nome_arquivo = args[i + 1]
            i += 2
        else:
            i += 1

    importar_config(_ip, _senha,
                    porta_http    = _porta,
                    senha_arquivo = _senha_arq,
                    nome_arquivo  = _nome_arquivo)
