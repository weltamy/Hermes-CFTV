# -*- coding: utf-8 -*-
"""
testar_serial_intelbras.py

Testa a coleta de numero de serie de DVRs Intelbras via HTTP CGI
(GET /cgi-bin/magicBox.cgi?action=getSystemInfo)
sem modificar nada no sistema principal.

Uso:
  python testar_serial_intelbras.py <codigo>
  python testar_serial_intelbras.py <codigo> [porta]
  python testar_serial_intelbras.py <ip_direto> <porta> <senha>

Exemplos:
  python testar_serial_intelbras.py 123
  python testar_serial_intelbras.py 123 8080
  python testar_serial_intelbras.py 10.99.18.50 8080 admin123
"""
import sys
import os
import requests
from requests.auth import HTTPDigestAuth, HTTPBasicAuth

HTTP_TIMEOUT = 8

# ---------------------------------------------------------------------------
# Endpoints a testar (em ordem de prioridade)
# ---------------------------------------------------------------------------
ENDPOINTS = [
    ("getSystemInfo",  "/cgi-bin/magicBox.cgi?action=getSystemInfo"),
    ("getDeviceType",  "/cgi-bin/magicBox.cgi?action=getDeviceType"),
    ("getSoftwareVer", "/cgi-bin/magicBox.cgi?action=getSoftwareVersion"),
    ("getMachineName", "/cgi-bin/magicBox.cgi?action=getMachineName"),
]

def _porta_padrao():
    """dvr.porta_http_padrao do hermes.toml."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from dvr_core.config import PORTA_HTTP_PADRAO
    return PORTA_HTTP_PADRAO


# ---------------------------------------------------------------------------
# Carregar DVR do saida_bot.json via dvr_tools
# ---------------------------------------------------------------------------
def _carregar_dvr_do_json(codigo):
    _base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # raiz da cftv_app (script em ferramentas/)
    sys.path.insert(0, _base)
    try:
        import dvr_tools as dt
        dvr = dt.carregar_dvr(codigo)
        return dvr
    except Exception as e:
        print(f"  [AVISO] Nao foi possivel carregar dvr_tools: {e}")
        return None


# ---------------------------------------------------------------------------
# Parser da resposta key=value do CGI
# ---------------------------------------------------------------------------
def _parse_kv(text):
    d = {}
    for linha in text.splitlines():
        k, sep, v = linha.partition("=")
        if sep:
            d[k.strip()] = v.strip()
    return d


# ---------------------------------------------------------------------------
# Autenticar e chamar endpoint
# ---------------------------------------------------------------------------
def _testar_endpoint(ip, porta, endpoint_path, usuario, senhas):
    url = f"http://{ip}:{porta}{endpoint_path}"
    print(f"\n  URL: {url}")

    for senha in senhas:
        for nome_metodo, auth_obj in [
            ("Digest", HTTPDigestAuth(usuario, senha)),
            ("Basic",  HTTPBasicAuth(usuario, senha)),
        ]:
            try:
                resp = requests.get(url, auth=auth_obj, timeout=HTTP_TIMEOUT)
                status = resp.status_code
                print(f"    [{nome_metodo:<6}] senha='{senha[:3]}...'  HTTP {status}", end="")

                if status == 200:
                    dados = _parse_kv(resp.text)
                    print(f"  OK")
                    return auth_obj, senha, dados, resp.text
                elif status == 401:
                    print(f"  → 401 rejeitado")
                elif status == 404:
                    print(f"  → 404 endpoint nao existe")
                    return None, None, None, None
                else:
                    print(f"  → HTTP {status}")
            except requests.exceptions.Timeout:
                print(f"    [{nome_metodo:<6}] TIMEOUT")
                return None, None, None, None
            except requests.exceptions.ConnectionError as e:
                print(f"    [{nome_metodo:<6}] CONEXAO RECUSADA: {e}")
                return None, None, None, None

    return None, None, None, None


# ---------------------------------------------------------------------------
# Exibir resultado
# ---------------------------------------------------------------------------
def _exibir(nome_endpoint, dados, texto_raw):
    print(f"\n  --- Resposta raw ---")
    for linha in texto_raw.strip().splitlines()[:20]:
        print(f"    {linha}")

    print(f"\n  --- Campos relevantes ({nome_endpoint}) ---")
    campos_interesse = [
        "serialNumber", "deviceType", "hardwareVersion",
        "processor", "updateSerial", "type", "version",
        "name", "table.General.MachineName",
    ]
    for c in campos_interesse:
        if c in dados:
            print(f"    {c:<30} = {dados[c]}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    args = sys.argv[1:]

    if not args:
        print(__doc__)
        sys.exit(1)

    # Modo 1: codigo (busca no saida_bot.json)
    # Modo 2: ip porta senha (acesso direto)
    if len(args) == 3 and args[1].isdigit() and not args[0].isdigit():
        # ip porta senha
        ip, porta, senha_direta = args[0], int(args[1]), args[2]
        usuario = "admin"
        senhas  = [senha_direta]
        codigo  = ip
        tipo    = "intelbras (direto)"
    else:
        codigo = args[0]
        porta  = int(args[1]) if len(args) > 1 else _porta_padrao()

        dvr = _carregar_dvr_do_json(codigo)
        if not dvr:
            # Tentar como IP direto
            ip     = codigo
            usuario = "admin"
            senhas  = ["admin", "admin123", "12345", ""]
            tipo    = "ip_direto (sem saida_bot.json)"
        else:
            ip      = dvr["ip"]
            usuario = dvr["usuario"]
            senhas  = dvr["fila_senhas"]
            tipo    = dvr.get("tipo", "?")

    print("=" * 60)
    print(f"  DVR       : {codigo}")
    print(f"  IP        : {ip}:{porta}")
    print(f"  Usuario   : {usuario}")
    print(f"  Tipo      : {tipo}")
    print(f"  Senhas    : {len(senhas)} na fila")
    print("=" * 60)

    # Testar ping HTTP basico primeiro
    print(f"\n[1] Verificando conectividade ({ip}:{porta})...")
    try:
        r = requests.get(f"http://{ip}:{porta}", timeout=4)
        print(f"    HTTP {r.status_code} — porta acessivel")
    except requests.exceptions.ConnectionError:
        print(f"    FALHA — porta {porta} nao responde")
        sys.exit(1)
    except requests.exceptions.Timeout:
        print(f"    TIMEOUT — porta {porta} lenta ou filtrada")
    except Exception as e:
        print(f"    {e}")

    # Testar cada endpoint
    serial_encontrado = False
    for nome, path in ENDPOINTS:
        print(f"\n[*] Testando endpoint: {nome}")
        auth_obj, senha_ok, dados, texto = _testar_endpoint(ip, porta, path, usuario, senhas)

        if dados is None:
            continue

        _exibir(nome, dados, texto)

        if "serialNumber" in dados and dados["serialNumber"]:
            print(f"\n  *** SERIAL ENCONTRADO: {dados['serialNumber']} ***")
            serial_encontrado = True
            # Nao precisa testar mais endpoints
            break

    print("\n" + "=" * 60)
    if serial_encontrado:
        print("  RESULTADO: Serial obtido via HTTP CGI — implementacao viavel")
    else:
        print("  RESULTADO: Serial NAO obtido — verifique tipo do DVR ou credenciais")
    print("=" * 60)


if __name__ == "__main__":
    main()
