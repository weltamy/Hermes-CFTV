# -*- coding: utf-8 -*-
"""RPC2 (Intelbras / Dahua): login em 2 passos, logout, chamada generica
(com memo de ChannelTitle por operacao) e workDirectory.getInfo."""
import copy
import hashlib

from .config import REQ_TIMEOUT
from .http import _http
from .sessao import _registrar_sessao, _memo_operacao
from .saida import stdout_de_servico


def _dahua_hash(usuario, senha, realm, random_val):
    def md5u(s): return hashlib.md5(s.encode("utf-8")).hexdigest().upper()
    pwd_md5 = md5u(f"{usuario}:{realm}:{senha}")
    return md5u(f"{usuario}:{random_val}:{pwd_md5}")


def _rpc2_login(ip, porta, usuario, senha, verbose=True):
    """
    Login Dahua/Intelbras em dois passos no /RPC2_Login.
    verbose=False silencia o passo-a-passo (inclui o hash da senha) — usar
    sempre que o login for meio para um relatorio, nao o assunto dele.
    Retorna (session_id, None) em caso de sucesso; (None, None) se falhar.
    """
    # Como servico (monitor do worker) o passo-a-passo so enchia o *_stdout.log
    # (5 linhas por login, ~3 MB/mes); terminal e modal Testar seguem vendo.
    if verbose and stdout_de_servico():
        verbose = False

    def _log(msg):
        if verbose:
            print(msg)

    url_login = f"http://{ip}:{porta}/RPC2_Login"
    hdrs      = {"Content-Type": "application/json"}
    try:
        r1 = _http.post(url_login,
                           json={"method": "global.login",
                                 "params": {"userName": usuario, "password": "",
                                            "clientType": "Web3.0"}, "id": 1},
                           headers=hdrs, timeout=REQ_TIMEOUT)
        _log(f"  [RPC2_Login] Passo 1: HTTP {r1.status_code}")
        if r1.status_code != 200:
            return None, None
        data1      = r1.json()
        params1    = data1.get("params", {})
        random_val = params1.get("random", "")
        realm      = params1.get("realm", "")
        session_id = data1.get("session", "")
        # random/realm/session/hash NAO sao impressos: com os quatro da para
        # atacar a senha por forca bruta offline (MD5), e esta saida aparece no
        # modal "Testar" do dashboard (qualquer nivel) e no stdout do servico.
        _log(f"  encrypt : {params1.get('encryption', 'Default')}")
        if not random_val or not realm:
            return None, None
        pwd_hash = _dahua_hash(usuario, senha, realm, random_val)
        r2 = _http.post(url_login,
                           json={"method": "global.login",
                                 "params": {"userName": usuario, "password": pwd_hash,
                                            "clientType": "Web3.0",
                                            "authorityType": "Default",
                                            "passwordType": "Default"},
                                 "id": 2, "session": session_id},
                           headers=hdrs, timeout=REQ_TIMEOUT)
        _log(f"  [RPC2_Login] Passo 2: HTTP {r2.status_code}")
        data2 = r2.json()
        _log(f"  result  : {data2.get('result')}")
        if data2.get("result") is True:
            _log(f"  OK  Login Dahua/Intelbras bem-sucedido!")
            _registrar_sessao(ip, porta, session_id)
            return session_id, None
        return None, None
    except Exception as e:
        _log(f"  ERRO RPC2: {type(e).__name__}: {e}")
        return None, None


def _rpc2_logout(ip, porta, session_id):
    try:
        _http.post(f"http://{ip}:{porta}/RPC2",
                      json={"method": "global.logout", "params": None,
                            "id": 9999, "session": session_id},
                      headers={"Content-Type": "application/json"}, timeout=3)
    except Exception:
        pass


def _rpc2_call(ip, porta, session_id, method, params=None, req_id=10, obj=None):
    url = f"http://{ip}:{porta}/RPC2"
    payload = {"method": method, "params": params,
               "id": req_id, "session": session_id}
    if obj is not None:
        payload["object"] = obj
    titulo = (method == "configManager.getConfig"
              and isinstance(params, dict) and params.get("name") == "ChannelTitle")
    if titulo:
        memo = _memo_operacao()
        if ("titulo_rpc2", ip, int(porta)) in memo:
            return copy.deepcopy(memo[("titulo_rpc2", ip, int(porta))])
    try:
        r = _http.post(url,
                          json=payload,
                          headers={"Content-Type": "application/json"},
                          timeout=REQ_TIMEOUT)
        resp = r.json() if r.status_code == 200 else {"result": False}
        if titulo and resp.get("result") is True:
            _memo_operacao()[("titulo_rpc2", ip, int(porta))] = copy.deepcopy(resp)
        return resp
    except Exception as e:
        return {"result": False, "error": str(e)}


def _workdir_getinfo(ip, porta, session_id, obj_id):
    """
    workDirectory.getInfo e metodo de instancia: leva o object devolvido pelo
    workDirectory.factory.instance. Sem ele, firmwares que exigem o objeto
    falhavam e o espaco livre ficava 0 (HD "100% cheio" falso). Se o firmware
    recusar com object, repete sem (comportamento anterior).
    """
    r = _rpc2_call(ip, porta, session_id, "workDirectory.getInfo", req_id=20, obj=obj_id)
    if r.get("result") is not True:
        r = _rpc2_call(ip, porta, session_id, "workDirectory.getInfo", req_id=20)
    return r
