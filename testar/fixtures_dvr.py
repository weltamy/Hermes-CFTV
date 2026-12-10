# -*- coding: utf-8 -*-
"""
Fixtures REAIS de DVR para provar que um recorte do dvr_tools nao muda nada.

1) GRAVAR (no Windows, com acesso aos DVRs) -- consulta o DVR de verdade e
   salva em testar/fixtures/ cada requisicao/resposta HTTP, o ping, a saida
   do terminal e o retorno da funcao. NAO grava senhas: as do cadastro viram
   "senha1", "senha2"... e o corpo das requisicoes (hash RPC2) nao e salvo.
       python testar/fixtures_dvr.py gravar hd,cameras,datetime 482 "1024 - A" ...

2) REPRODUZIR (sem rede) -- roda a mesma funcao servindo as respostas gravadas,
   com o relogio congelado no instante da gravacao, no dvr_tools atual e num
   arquivo de referencia; exige saida + retorno + sequencia de requisicoes iguais.
       python testar/fixtures_dvr.py reproduzir dvr_tools.py.bak-AAAAMMDD-xxx
"""
import base64, contextlib, datetime as _dtmod, glob, importlib.machinery as _m
import importlib.util as _u, io, json, os, re, socket, sys, time
from urllib.parse import urlsplit

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DIR  = os.path.join(RAIZ, "testar", "fixtures")
sys.path.insert(0, RAIZ)
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))

FUNCOES = {"hd": "verificar_hd", "cameras": "verificar_cameras_inoperantes",
           "datetime": "verificar_datetime", "hoje": "verificar_gravacao_hoje",
           "3dias": "gravacao_ultimos_3dias", "serial": "verificar_serial",
           "gateway": "verificar_gateway", "retencao": "retencao_gravacao",
           "monitorar": "monitorar", "exibir": "monitorar_exibir", "testar": "testar",
           "reiniciar": "reiniciar", "ntp": "ajustar_datahora"}   # estes 2 ALTERAM o DVR

import requests
from requests.structures import CaseInsensitiveDict

# DVRs fora das fixtures (nao grava e nao reproduz), com o motivo.
EXCLUIR_CODIGOS = {
    "7100": "usuario do DVR nao tem acesso a todas as configuracoes",
}


def _excluido(codigo):
    return str(codigo or "").strip().upper() in {c.upper() for c in EXCLUIR_CODIGOS}

_REQ_ORIG  = requests.sessions.Session.request
_SOCK_ORIG = socket.create_connection


def _assinatura(metodo, url, kw):
    p = urlsplit(url)
    s = [metodo.upper(), p.path + ("?" + p.query if p.query else "")]
    js = kw.get("json")
    if isinstance(js, dict) and "method" in js:          # RPC2: o metodo, nao o corpo
        s.append(str(js.get("method")))
    return " ".join(s)


def _hash_corpo(kw):
    """Impressao do corpo da requisicao (ex.: janela de busca de gravacao), sem
    guardar o corpo. Login RPC2 fica de fora: o corpo leva o hash da senha."""
    import hashlib
    js = kw.get("json")
    if isinstance(js, dict) and str(js.get("method", "")).startswith("global.login"):
        return None
    if js is not None:
        bruto = json.dumps(js, sort_keys=True, ensure_ascii=False, default=str)
    else:
        d = kw.get("data")
        if d is None:
            return None
        bruto = d.decode("utf-8", "replace") if isinstance(d, bytes) else str(d)
    # partes aleatorias/derivadas da senha nao entram: searchID (uuid4) da busca
    # ISAPI e o WS-UsernameToken do ONVIF (digest, nonce, created)
    bruto = re.sub(r"<searchID>[^<]*</searchID>", "<searchID/>", bruto)
    bruto = re.sub(r"<(Password|Nonce|Created)\b[^>]*>[^<]*</\1>", r"<\1/>", bruto)
    return hashlib.sha1(bruto.encode("utf-8")).hexdigest()[:12]


def _slug(c):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(c)).strip("_")


def _limpar_retorno(v):
    return re.sub(r" at 0x[0-9a-fA-F]+", " at 0x?", repr(v))


# ---------------------------------------------------------------- gravar ----
def gravar(funcs, codigos):
    import dvr_tools as D
    os.makedirs(DIR, exist_ok=True)
    for codigo in codigos:
        if _excluido(codigo):
            print(f"  --  {codigo:12s} pulado: {EXCLUIR_CODIGOS.get(str(codigo).strip(), 'excluido')}")
            continue
        cfg = D._carregar_config() or {}
        raw = next((d for k, d in cfg.get("dvrs", {}).items()
                    if (d.get("codigo_original") or k).upper() == codigo.upper()
                    or k.upper() == codigo.upper()), None)
        if raw is None:
            print(f"  ! {codigo}: nao encontrado"); continue
        # senhas -> marcadores (mesma senha, mesmo marcador)
        mapa = {}
        def mk(s):
            s = str(s or "").strip()
            if not s: return s
            return mapa.setdefault(s, f"senha{len(mapa) + 1}")
        raw_f = dict(raw)
        for c in ("ultima_senha_valida", "senha_principal"):
            raw_f[c] = mk(raw_f.get(c))
        raw_f["senhas_fallback"] = [mk(x) for x in raw_f.get("senhas_fallback", [])]
        glob_f = [mk(x) for x in cfg.get("global_passwords", [])]

        for apelido in funcs:
            nome = FUNCOES.get(apelido, apelido)
            fn = getattr(D, nome)
            trocas, pings = [], []

            def req(self, method, url, **kw):
                t0 = time.monotonic()
                base = {"req": _assinatura(method, url, kw), "corpo_n": _hash_corpo(kw)}
                try:
                    r = _REQ_ORIG(self, method, url, **kw)
                except Exception as e:
                    trocas.append(dict(base, dur=round(time.monotonic() - t0, 3),
                                       erro=type(e).__module__ + "." + type(e).__name__, msg=str(e)[:200]))
                    raise
                trocas.append(dict(base, dur=round(time.monotonic() - t0, 3), status=r.status_code,
                                   headers=dict(r.headers),
                                   corpo_b64=base64.b64encode(r.content).decode(),
                                   encoding=r.encoding))
                return r

            class _SockGravador:
                """Repassa ao socket real e grava o que chega por recv (RTSP DESCRIBE)."""
                def __init__(self, real, reg): self._r, self._reg = real, reg
                def __enter__(self): return self
                def __exit__(self, *a): self._r.close(); return False
                def __getattr__(self, n): return getattr(self._r, n)
                def recv(self, n, *a):
                    t0 = time.monotonic()
                    try:
                        d = self._r.recv(n, *a)
                    except socket.timeout:
                        self._reg.append({"erro": "timeout", "dur": round(time.monotonic() - t0, 3)}); raise
                    self._reg.append({"b64": base64.b64encode(d).decode(), "dur": round(time.monotonic() - t0, 3)})
                    return d

            def sock(addr, *a, **k):
                t0 = time.monotonic()
                try:
                    c = _SOCK_ORIG(addr, *a, **k)
                    p = {"addr": list(addr), "ok": True, "dur": round(time.monotonic() - t0, 3), "recv": []}
                    pings.append(p)
                    return _SockGravador(c, p["recv"])
                except Exception as e:
                    pings.append({"addr": list(addr), "ok": False, "erro": type(e).__name__,
                                  "msg": str(e)[:120], "dur": round(time.monotonic() - t0, 3)})
                    raise

            D._AUTH_ESQUEMA.clear()           # cada funcao grava a sondagem de auth
            buf = io.StringIO()
            agora = _dtmod.datetime.now()
            requests.sessions.Session.request = req
            socket.create_connection = sock
            D._set_thread_stdout(buf)
            try:
                ret = fn(codigo)
            finally:
                D._set_thread_stdout(None)
                requests.sessions.Session.request = _REQ_ORIG
                socket.create_connection = _SOCK_ORIG
                D._encerrar_sessoes_thread()
            arq = os.path.join(DIR, f"{_slug(codigo)}__{apelido}.json")
            with open(arq, "w", encoding="utf-8") as f:
                json.dump({"codigo": codigo, "funcao": nome, "agora": agora.isoformat(),
                           "tz_seg": int(time.localtime().tm_gmtoff or 0),
                           "dvr_raw": raw_f, "global_user": cfg.get("global_user", "admin"),
                           "global_passwords": glob_f, "trocas": trocas, "pings": pings,
                           "saida_gravada": buf.getvalue(), "retorno": _limpar_retorno(ret)},
                          f, ensure_ascii=False, indent=1)
            print(f"  ok  {codigo:12s} {apelido:9s} {len(trocas):3d} req  -> {os.path.relpath(arq, RAIZ)}")


# ------------------------------------------------------------ reproduzir ----
class _Resp(requests.Response):
    pass


def _fazer_resp(t, url):
    r = _Resp()
    r.status_code = t["status"]
    r.headers = CaseInsensitiveDict(t["headers"])
    r._content = base64.b64decode(t["corpo_b64"])
    r.encoding = t.get("encoding")
    r.url = url
    return r


def _erro(t):
    modulo, _, nome = t["erro"].rpartition(".")
    try:
        cls = getattr(sys.modules.get(modulo) or __import__(modulo, fromlist=[nome]), nome)
    except Exception:
        cls = requests.exceptions.ConnectionError
    return cls(t.get("msg", ""))


def _carregar_alvo(arquivo):
    if not arquivo:
        import dvr_tools as D
        return D
    nome = "alvo_" + _slug(arquivo)
    l = _m.SourceFileLoader(nome, os.path.join(RAIZ, arquivo))
    s = _u.spec_from_loader(nome, l); mod = _u.module_from_spec(s); l.exec_module(mod)
    return mod


def _rodar(mod, fx):
    trocas = list(fx["trocas"]); pings = list(fx["pings"]); vistas = []; corpo_dif = []; corpos = []
    congelado = _dtmod.datetime.fromisoformat(fx["agora"])
    # Relogio VIRTUAL: anda so pela duracao gravada de cada requisicao/ping (e pelos
    # sleep). Orcamentos de tempo (retencao) tomam as mesmas decisoes da gravacao.
    vc = {"t": 0.0}
    # fuso da maquina que GRAVOU (fixtures antigas: Manaus, UTC-4). Sem isso, "agora"
    # (hora local ingenua) vira outro instante e o ONVIF/LAPI desloca as horas.
    tz_seg = int(fx.get("tz_seg", -4 * 3600))
    tz_ant = os.environ.get("TZ")
    if hasattr(time, "tzset"):
        # POSIX TZ tem sinal invertido: UTC-4 -> "REC4"
        os.environ["TZ"] = "REC%d" % (-tz_seg // 3600) if tz_seg % 3600 == 0 else "UTC"
        time.tzset()
    mono0, unix0 = 1000.0, congelado.timestamp()
    relogio = {"monotonic": lambda: mono0 + vc["t"], "perf_counter": lambda: mono0 + vc["t"],
               "time": lambda: unix0 + vc["t"],
               "sleep": lambda x: vc.__setitem__("t", vc["t"] + max(0.0, float(x)))}
    orig_time = {k: getattr(time, k) for k in relogio}

    class _DT(_dtmod.datetime):
        @classmethod
        def now(cls, tz=None):
            agora = congelado + _dtmod.timedelta(seconds=vc["t"])
            return agora if tz is None else agora.astimezone(tz)

    def req(self, method, url, **kw):
        vistas.append(_assinatura(method, url, kw))
        corpos.append(_hash_corpo(kw))
        if not trocas:
            raise AssertionError(f"requisicao a mais: {vistas[-1]}")
        t = trocas.pop(0)
        vc["t"] += float(t.get("dur") or 0)
        h = t.get("corpo_n")          # fixtures antigas ("corpo_req") nao normalizavam: ignoradas
        if h and h != corpos[-1]:
            corpo_dif.append(vistas[-1])
        if "erro" in t:
            raise _erro(t)
        return _fazer_resp(t, url)

    class _Sock:
        def __init__(self, recv=None): self._fila = list(recv or [])
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def close(self): pass
        def settimeout(self, *a): pass
        def setsockopt(self, *a): pass
        def sendall(self, *a): pass
        def send(self, d, *a): return len(d)
        def recv(self, n, *a):
            if not self._fila:
                return b""
            c = self._fila.pop(0)
            vc["t"] += float(c.get("dur") or 0)
            if c.get("erro"):
                raise socket.timeout("timed out")
            return base64.b64decode(c["b64"])

    def sock(addr, *a, **k):
        p = pings.pop(0) if pings else {"ok": True}
        vc["t"] += float(p.get("dur") or 0)
        if not p["ok"]:
            raise {"timeout": socket.timeout, "TimeoutError": TimeoutError,
             "ConnectionRefusedError": ConnectionRefusedError}.get(
                p.get("erro"), OSError)(p.get("msg", ""))
        return _Sock(p.get("recv"))

    config = {"dvrs": {fx["codigo"]: fx["dvr_raw"]}, "global_user": fx["global_user"],
              "global_passwords": fx["global_passwords"]}
    # relogio congelado em todo modulo do dvr_tools/dvr_core que usa datetime
    trocados = []
    cands = [mod] + [m for nome_m, m in list(sys.modules.items()) if nome_m.startswith("dvr_core")]
    for m in cands:
        if getattr(m, "datetime", None) is _dtmod.datetime:
            trocados.append(m); m.datetime = _DT
    fonte_ant = (mod.obter_fonte_config() if hasattr(mod, "obter_fonte_config")
                 else getattr(mod, "_fonte_config", None))
    mod.definir_fonte_config(lambda: (("fixture", fx["codigo"], id(fx)), config))
    if hasattr(mod, "_AUTH_ESQUEMA"):
        mod._AUTH_ESQUEMA.clear()
    buf = io.StringIO()
    requests.sessions.Session.request = req
    socket.create_connection = sock
    for k, f in relogio.items():
        setattr(time, k, f)
    mod._set_thread_stdout(buf)
    try:
        ret = getattr(mod, fx["funcao"])(fx["codigo"], **fx.get("kwargs", {}))
    finally:
        for k, f in orig_time.items():
            setattr(time, k, f)
        if hasattr(time, "tzset"):
            if tz_ant is None: os.environ.pop("TZ", None)
            else: os.environ["TZ"] = tz_ant
            time.tzset()
        mod._set_thread_stdout(None)
        requests.sessions.Session.request = _REQ_ORIG
        socket.create_connection = _SOCK_ORIG
        mod._encerrar_sessoes_thread()
        mod.definir_fonte_config(fonte_ant)
        for m in trocados:
            m.datetime = _dtmod.datetime
    return {"saida": buf.getvalue(), "retorno": _limpar_retorno(ret), "reqs": vistas,
            "sobrou": [t["req"] for t in trocas], "corpo_dif": corpo_dif, "corpos": corpos}


def reproduzir(referencia=None):
    arqs = sorted(glob.glob(os.path.join(DIR, "*.json")))
    if not arqs:
        print("  nenhuma fixture em testar/fixtures/ (rode o modo gravar no Windows)"); return 1
    atual = _carregar_alvo(None)
    ref = _carregar_alvo(referencia) if referencia else None
    falhas = 0
    for a in arqs:
        fx = json.load(open(a, encoding="utf-8"))
        if _excluido(fx.get("codigo")):
            print(f"  --    {os.path.basename(a):40s} pulado (EXCLUIR_CODIGOS)")
            continue
        gravadas = [t["req"] for t in fx["trocas"]]
        r1 = _rodar(atual, fx)
        prob = []
        if r1["reqs"] != gravadas[:len(r1["reqs"])] or r1["sobrou"]:
            prob.append(f"sequencia de requisicoes difere da gravada (sobrou {len(r1['sobrou'])})")
        if r1["corpo_dif"]:
            prob.append(f"corpo de {len(r1['corpo_dif'])} requisicao(oes) difere do gravado")
        if ref is not None:
            r0 = _rodar(ref, fx)
            if r0["saida"] != r1["saida"]: prob.append("SAIDA difere da referencia")
            if r0["retorno"] != r1["retorno"]: prob.append("RETORNO difere da referencia")
            if r0["reqs"] != r1["reqs"]: prob.append("REQUISICOES diferem da referencia")
            if r0["corpos"] != r1["corpos"]: prob.append("CORPO das requisicoes difere da referencia")
            if prob and r0["saida"] != r1["saida"]:
                import difflib
                print("".join(list(difflib.unified_diff(r0["saida"].splitlines(True), r1["saida"].splitlines(True),
                                                        "referencia", "atual", n=1))[:40]))
        nome = os.path.basename(a)
        print(f"  {'OK  ' if not prob else 'FALHA'}  {nome:40s} {len(r1['reqs']):3d} req  {'; '.join(prob)}")
        falhas += bool(prob)
    print("\n" + "=" * 62)
    print("  TODAS AS FIXTURES CONFEREM" if not falhas else f"  {falhas} FIXTURE(S) COM DIFERENCA")
    print("=" * 62)
    return 1 if falhas else 0


def resultados(saida, extras=None):
    """Roda todas as fixtures (e as variacoes `extras`: [(nome, fx)]) no codigo
    DESTA arvore e salva {nome: resultado} em `saida`. Serve para comparar com
    uma copia antiga da arvore inteira (dvr_core mudou, nao so o dvr_tools):
        (copia antiga) python testar/fixtures_dvr.py resultados /tmp/ref.json
        (atual)        python testar/fixtures_dvr.py resultados /tmp/atual.json
                       python testar/fixtures_dvr.py comparar /tmp/ref.json /tmp/atual.json"""
    mod = _carregar_alvo(None)
    out = {}
    casos = []
    for a in sorted(glob.glob(os.path.join(DIR, "*.json"))):
        fx = json.load(open(a, encoding="utf-8"))
        if not _excluido(fx.get("codigo")):
            casos.append((os.path.basename(a), fx))
    casos += list(extras or [])
    for nome, fx in casos:
        try:
            r = _rodar(mod, fx)
        except Exception as e:                      # o caso quebrar tambem e resultado
            r = {"excecao": f"{type(e).__name__}: {e}"}
        r.pop("corpo_dif", None)
        out[nome] = r
    with open(saida, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=0)
    print(f"  {len(out)} casos -> {saida}")


def comparar(a, b):
    ra, rb = json.load(open(a, encoding="utf-8")), json.load(open(b, encoding="utf-8"))
    falhas = 0
    for nome in sorted(set(ra) | set(rb)):
        x, y = ra.get(nome), rb.get(nome)
        prob = [] if x is not None and y is not None else ["caso ausente em um dos lados"]
        if not prob:
            for k in ("excecao", "saida", "retorno", "reqs", "corpos", "sobrou"):
                if x.get(k) != y.get(k):
                    prob.append(k.upper())
        print(f"  {'OK  ' if not prob else 'FALHA'}  {nome:44s} {', '.join(prob)}")
        if prob and x and y and x.get("saida") != y.get("saida"):
            import difflib
            print("".join(list(difflib.unified_diff((x.get("saida") or "").splitlines(True),
                                                    (y.get("saida") or "").splitlines(True), "ref", "atual", n=1))[:30]))
        falhas += bool(prob)
    print("\n" + "=" * 62)
    print("  TODOS OS CASOS IGUAIS" if not falhas else f"  {falhas} CASO(S) DIFERENTE(S)")
    print("=" * 62)
    return 1 if falhas else 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "resultados":
        extras = []
        if len(sys.argv) > 3:                       # arquivo .py com def variacoes(DIR) -> [(nome, fx)]
            ns = {}
            exec(open(sys.argv[3], encoding="utf-8").read(), ns)
            extras = ns["variacoes"](DIR)
        resultados(sys.argv[2], extras); sys.exit(0)
    if len(sys.argv) >= 4 and sys.argv[1] == "comparar":
        sys.exit(comparar(sys.argv[2], sys.argv[3]))
    elif len(sys.argv) >= 4 and sys.argv[1] == "gravar":
        gravar([f.strip() for f in sys.argv[2].split(",") if f.strip()], sys.argv[3:])
    elif len(sys.argv) >= 2 and sys.argv[1] == "reproduzir":
        sys.exit(reproduzir(sys.argv[2] if len(sys.argv) > 2 else None))
    else:
        print(__doc__)
