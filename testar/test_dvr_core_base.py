# -*- coding: utf-8 -*-
"""
Testes sem rede da base do dvr_core (Fase 3): config, saida por thread e
cliente HTTP por thread. Rodar da raiz:  python testar/test_dvr_core_base.py
"""
import io, os, sys, threading
RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))

from dvr_core import config as C, saida as S, http as H
import dvr_tools as T

falhas = []
def ok(cond, nome, info=""):
    print(f"  {'OK  ' if cond else 'FALHA'}  {nome:52s} {info}")
    if not cond:
        falhas.append(nome)

print("\n== config: porta HTTP (CLAUDE.md regra 1) ==")
ok(C.porta_http_dvr({"tipo": "hikvision"}) == 8080, "padrao 8080")
ok(C.porta_http_dvr({"tipo": "inpex", "http_port": 8080}) == 8080, "inpex na 8080 (sem mapa por marca)")
ok(C.porta_http_dvr({"tipo": "jfl", "http_port": 81}) == 81, "cadastro != 8080 manda")
ok(C.porta_http_dvr({"tipo": "jfl", "http_port": "abc"}) == 8080, "porta invalida -> padrao")
ok(C.porta_http_dvr({"tipo": "jfl", "http_port": 70000}) == 8080, "porta fora de faixa -> padrao")
ok(C.porta_http_dvr(None, 8080) == 8080, "dvr None -> padrao")
ok(C.PORTA_HTTP_POR_TIPO == {}, "nenhuma marca com porta propria")
ok(C.e_speed_dome("DS-2DE4225IW-DE"), "speed dome pelo modelo")
ok(not C.e_speed_dome("DS-7216HGHI-M1"), "DVR nao e speed dome")
ok(not C.e_speed_dome("DS-2DE4225IW-DE", "dvr"), "tipo_equipamento explicito manda")

print("\n== saida por thread ==")
buf_a, buf_b, saidas = io.StringIO(), io.StringIO(), {}
def falar(buf, txt):
    S._set_thread_stdout(buf); print(txt); S._set_thread_stdout(None)
ta = threading.Thread(target=falar, args=(buf_a, "AAA")); tb = threading.Thread(target=falar, args=(buf_b, "BBB"))
ta.start(); tb.start(); ta.join(); tb.join()
ok(buf_a.getvalue().strip() == "AAA" and buf_b.getvalue().strip() == "BBB", "cada thread escreve no proprio buffer")
ok(T._set_thread_stdout is S._set_thread_stdout, "dvr_tools reexporta o mesmo _set_thread_stdout")

print("\n== cliente HTTP por thread ==")
s1 = H._http._cliente(); s2 = H._http._cliente()
ok(s1 is s2, "mesma Session na mesma thread")
outra = {}
th = threading.Thread(target=lambda: outra.setdefault("s", H._http._cliente())); th.start(); th.join()
ok(outra["s"] is not s1, "Session diferente em outra thread")
H._fechar_http_thread()
ok(getattr(H._tls_http, "sessao", None) is None, "_fechar_http_thread descarta a Session")
ok(H._http._cliente() is not s1, "nova Session apos fechar")
ok(T._http is H._http and T._tls_http is H._tls_http, "dvr_tools usa o MESMO cliente do dvr_core")
H._fechar_http_thread()

print("\n== logout RPC2 nas funcoes publicas (decorador no dvr_core) ==")
import importlib
PUBLICAS = {"monitorar": ["monitorar", "monitorar_exibir"], "testar": ["testar"], "hd": ["verificar_hd"],
            "cameras": ["verificar_cameras_inoperantes"], "datahora": ["verificar_datetime"],
            "gravacao": ["verificar_gravacao_hoje", "gravacao_ultimos_3dias"], "serial": ["verificar_serial"],
            "gateway": ["verificar_gateway"], "comandos": ["reiniciar", "ajustar_datahora"],
            "retencao": ["retencao_gravacao"]}
for m, fns in PUBLICAS.items():
    mod = importlib.import_module("dvr_core." + m)
    for fn in fns:
        f = getattr(mod, fn)
        ok(hasattr(f, "__wrapped__") and not hasattr(f.__wrapped__, "__wrapped__"),
           f"dvr_core.{m}.{fn} com @_com_logout (1x)")
        ok(getattr(T, fn) is f, f"dvr_tools.{fn} e o mesmo objeto")

print("\n" + "=" * 62)
print("  TODOS OS TESTES PASSARAM" if not falhas else f"  {len(falhas)} FALHA(S): {falhas}")
print("=" * 62)
sys.exit(1 if falhas else 0)
