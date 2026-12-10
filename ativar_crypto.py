"""
ativar_crypto.py - Ativacao de DVR Hikvision/JFL (firmware 4.8xx, esquema RSA)
=============================================================================
Handshake CONFIRMADO e validado byte-a-byte contra o proprio DVR
(10.99.17.207/213, websdk V4.0.51, encryption.js + cryptico.min.js):

  1. Cliente gera par RSA (1024 bits, expoente 65537).
  2. POST /ISAPI/Security/challenge
        <PublicKey><key>base64( hex(modulo_RSA) )</key></PublicKey>
     -> servidor responde <Challenge><key>base64( RSA_pkcs1(segredo) + "?" )</key>
        cifrado PARA a chave publica do cliente.
  3. Cliente decifra (RSA PKCS#1 v1.5) -> 'plaintext' = segredo (string hex, 16 bytes).
  4. chaveAES = bytes.fromhex(plaintext)            (AES-128)
     bloco1   = AES-128-ECB( plaintext[:16], chaveAES )        (zero-pad 16)
     payload  = AES-128-ECB( senha,          chaveAES )        (ECB por blocos de 16)
     password = base64( hex(bloco1) + hex(payload) )
  5. PUT /ISAPI/System/activate
        <ActivateInfo><password>password</password></ActivateInfo>
     Content-Type: application/x-www-form-urlencoded; charset=UTF-8   (obrigatorio!)

Detalhes confirmados:
  - cryptico aqui e RSA PURO PKCS#1 (sem envelope AES); publicKeyString = hex(n).
  - aes_encrypt/encodeAES(ecb): chave = bytes.fromhex(hexkey), ZERO-padding a 16,
    saida em hex. Sem PKCS7 (nao adiciona bloco extra em multiplo de 16).
  - getRSABits()=1024 => d = plaintext (nao toHex).

Dependencias: pip install requests pycryptodome
"""

import re
import base64

try:
    import requests
except ImportError:
    requests = None

from Crypto.PublicKey import RSA
from Crypto.Cipher import PKCS1_v1_5, AES


_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def _headers(base_url):
    return {
        "User-Agent": _UA,
        "Accept": "*/*",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        "If-Modified-Since": "0",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": f"{base_url}/doc/page/login.asp",
        "Origin": base_url,
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }


def _aes_ecb_hex(texto: str, aeskey: bytes) -> str:
    """
    Reproduz encodeAES(...,'ecb') / aes_encrypt: AES-ECB por blocos de 16 chars,
    ZERO-padding do ultimo bloco parcial, saida hex concatenada.
    """
    dados = texto.encode("utf-8")
    if not dados:
        dados = b"\x00" * 16
    out = b""
    cipher = AES.new(aeskey, AES.MODE_ECB)
    for i in range(0, len(dados), 16):
        bloco = dados[i:i + 16]
        if len(bloco) < 16:
            bloco = bloco + b"\x00" * (16 - len(bloco))
        out += cipher.encrypt(bloco)
    return out.hex()


def montar_senha_ativacao(senha: str, plaintext_segredo: str) -> str:
    """
    Dado o segredo decifrado (string hex vinda do /challenge), monta o valor do
    campo <password> do /ISAPI/System/activate. Exposto para testes.
    """
    aeskey = bytes.fromhex(plaintext_segredo)          # AES-128 (16 bytes)
    bloco1 = _aes_ecb_hex(plaintext_segredo[:16], aeskey)
    payload = _aes_ecb_hex(senha, aeskey)
    return base64.b64encode((bloco1 + payload).encode()).decode()


def ativar_dvr_challenge(ip, porta_http=80, senha=None, sess=None,
                         timeout=10, verbose=True):
    """
    Executa o handshake RSA e o PUT /ISAPI/System/activate.
    Retorna (ok: bool, detalhe: str).
    """
    if requests is None:
        return False, "pip install requests"
    if not senha:
        import credenciais
        senha = credenciais.valor("admin", "senha_ativacao", obrigatorio=True)
    ip = str(ip).strip()
    porta = int(porta_http)
    base = f"http://{ip}:{porta}"
    s = sess or requests.Session()
    hdrs = _headers(base)

    def log(m):
        if verbose:
            print(m)

    # 1. par RSA do cliente
    rsa = RSA.generate(1024, e=65537)
    n_hex = format(rsa.n, "x")
    if len(n_hex) % 2:
        n_hex = "0" + n_hex
    pub_b64 = base64.b64encode(n_hex.encode()).decode()

    # 2. POST /ISAPI/Security/challenge com a chave publica do cliente
    body_pub = ("<?xml version='1.0' encoding='UTF-8'?>"
                f"<PublicKey><key>{pub_b64}</key></PublicKey>")
    try:
        r = s.post(f"{base}/ISAPI/Security/challenge",
                   data=body_pub.encode(), headers=hdrs, timeout=timeout)
    except Exception as ex:
        return False, f"erro POST /challenge: {type(ex).__name__}: {ex}"
    if r.status_code != 200:
        return False, f"/challenge HTTP {r.status_code}"
    m = re.search(r"<key>([^<]*)</key>", r.text)
    if not m:
        return False, f"/challenge sem <key>: {r.text[:150]}"

    # 3. decifra o segredo (RSA PKCS#1 v1.5) com a chave privada do cliente
    try:
        blob = base64.b64decode(m.group(1)).decode("latin1")
    except Exception as ex:
        return False, f"base64 <key> invalido: {ex}"
    hexc = blob.split("?")[0].strip()
    if len(hexc) % 2:
        hexc = "0" + hexc
    try:
        cbytes = bytes.fromhex(hexc)
    except ValueError:
        return False, f"cipher nao-hex: {hexc[:40]}"
    cbytes = cbytes.rjust(rsa.size_in_bytes(), b"\x00")   # padroniza p/ tamanho do modulo
    segredo = PKCS1_v1_5.new(rsa).decrypt(cbytes, None)
    if not segredo:
        return False, "falha ao decifrar segredo (PKCS1)"
    try:
        plaintext = segredo.decode("latin1")
    except Exception as ex:
        return False, f"segredo nao-texto: {ex}"

    # valida que o segredo e um hex utilizavel como chave AES (16/24/32 bytes)
    try:
        _ = bytes.fromhex(plaintext)
    except ValueError:
        return False, f"segredo nao-hex (len={len(plaintext)}): {plaintext[:32]}"
    if len(bytes.fromhex(plaintext)) not in (16, 24, 32):
        return False, f"segredo com tamanho inesperado: {len(bytes.fromhex(plaintext))} bytes"

    log(f"  challenge OK (segredo {len(bytes.fromhex(plaintext))} bytes)")

    # 4. monta a senha cifrada
    pw_field = montar_senha_ativacao(senha, plaintext)

    # 5. PUT /ISAPI/System/activate
    body_act = ("<?xml version='1.0' encoding='UTF-8'?>"
                f"<ActivateInfo><password>{pw_field}</password></ActivateInfo>")
    try:
        r2 = s.put(f"{base}/ISAPI/System/activate",
                   data=body_act.encode(), headers=hdrs, timeout=timeout)
    except Exception as ex:
        return False, f"erro PUT /activate: {type(ex).__name__}: {ex}"
    if r2.status_code in (200, 201, 204):
        return True, "ativado via /ISAPI/System/activate"
    sub = re.search(r"<subStatusCode>([^<]*)</subStatusCode>", r2.text)
    return False, f"/activate HTTP {r2.status_code} sub={sub.group(1) if sub else '?'}"


if __name__ == "__main__":
    import sys
    ip = sys.argv[1] if len(sys.argv) > 1 else "10.99.17.213"
    porta = int(sys.argv[2]) if len(sys.argv) > 2 else 80
    ok, det = ativar_dvr_challenge(ip, porta)
    print(("OK  " if ok else "FALHA  ") + det)
