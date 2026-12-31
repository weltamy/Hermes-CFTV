# -*- coding: utf-8 -*-
"""agente_lote: estado, reinicio, freios e piloto com DVR falso. Sem rede: python testar/test_agente_lote.py"""
import os
import sqlite3
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(RAIZ, "ferramentas"), RAIZ]
os.environ.setdefault("HERMES_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes.teste.toml"))
import agente_lote as al  # noqa: E402
from agente_plano import Leitura  # noqa: E402

BOA = Leitura(False, "M", "V4.70.160", "CA - 1", "CA - 1", (), {1: "Camera 01"}, {1: True}, {1: True}, {1: True})
SEM_H265 = replace(BOA, difs=(("c1.principal.h265plus", "true", "false"),), smart={1: False})
NTP = replace(BOA, difs=(("ntp.intervalo_min", "6", "60"),))
REBOOT = ["h265plus_1: false -> true | Reboot Required/rebootRequired"]
NTP_OK = ["ntp: 60 -> 6 | OK"]


SERIAL = ["VELHO"]   # serial que o DVR falso responde


def montar(leituras, saida=(), volta=None):
    """Agente numa pasta nova; ler() devolve as leituras em ordem (a ultima se repete)."""
    pasta = tempfile.mkdtemp(prefix="agente_")
    al.ESTADO, al.BASE, al.CONTROLE, al.PARAR, al.SERIAIS = (
        os.path.join(pasta, n) for n in ("e.json", "b.json", "c.json", "PARAR", "s.json"))
    al.cc.equipamento_ao_vivo = lambda _p: {"serial": SERIAL[0]}
    al._gravar_json(al.BASE, {"checados": [], "combinacoes": ["M|V4.70.160"]})
    al._agora, al.time.sleep = (lambda: "12:00"), (lambda _s: None)
    al._combinacao = lambda _p: "M|V4.70.160"
    al.cc.conferir_cadastro, al.cc.motivo_exclusao = (lambda *_: []), (lambda *_: None)
    fila, chamadas = list(leituras), []

    def ler(_c):
        r = fila.pop(0) if len(fila) > 1 else fila[0]
        return (r, "") if r else (None, "sem rede")
    al.ler = ler

    def corrigir(_c, acoes):
        chamadas.append(acoes)
        if isinstance(saida, BaseException):
            raise saida
        return list(saida)
    al.corrigir = corrigir
    al.reiniciar = lambda _c: (chamadas.append("REINICIO"), volta)[1]
    return al.Agente(False), chamadas


def test_corrige_reinicia_e_acerta_a_media():
    a, ch = montar([SEM_H265, BOA], REBOOT)
    assert a.cuidar("1") == "corrigido"
    assert ch == [("h265plus=1",), "REINICIO", ("media=1",)]


def test_sem_diferenca_nao_grava():
    a, ch = montar([BOA])
    assert a.cuidar("1") == "ok" and ch == []


def test_queda_no_meio_da_correcao_ainda_reinicia():
    a, _ = montar([SEM_H265], TimeoutError("processo morto"))
    assert a.cuidar("1") == "erro"
    a.estado.anotar("1", status="em_andamento")
    ch: list = []
    al.ler, al.corrigir = (lambda _c: (BOA, "")), (lambda _c, x: ch.append(x) or [])
    al.reiniciar = lambda _c: ch.append("REINICIO")
    assert al.Agente(False).cuidar("1") == "corrigido" and ch == ["REINICIO", ("media=1",)]


def test_um_reinicio_por_dvr():
    a, ch = montar([SEM_H265], REBOOT)
    assert a.cuidar("1") == "incompleto"
    assert a.cuidar("1") == "pendente" and ch.count("REINICIO") == 1
    assert any("voltou depois" in p or "nao corrigiu" in p for p in a.estado.dvrs["1"]["pendencias"])


def test_reinicio_recusado_nao_repete_no_dia():
    a, _ = montar([SEM_H265], REBOOT, volta="recusado: 403")
    assert a.cuidar("1") == "falta_reiniciar"
    assert a.estado.dvrs["1"]["tentou_reiniciar_em"] == al._hoje() and a.estado.dvrs["1"]["falta_reiniciar"]


def test_freio_vale_na_proxima_execucao():
    a, _ = montar([SEM_H265], REBOOT, volta="sem retorno: x")
    assert [a.cuidar("1"), a.cuidar("2"), a.cuidar("3")] == ["sem_retorno", "sem_retorno", "adiado"]
    novo = al.Agente(False)
    assert "sem retorno" in novo.freio.parado()
    novo.freio.liberar()
    assert al.Agente(False).freio.parado() is None


def test_sem_retorno_so_termina_sem_reiniciar_de_novo():
    a, ch = montar([SEM_H265, BOA], REBOOT, volta="sem retorno: x")
    assert a.cuidar("1") == "sem_retorno"
    assert a.cuidar("1") == "corrigido" and ch.count("REINICIO") == 1 and ch[-1] == ("media=1",)


def test_camera_perdida_usa_o_video_de_antes():
    a, _ = montar([NTP, replace(BOA, com_video={1: False})], NTP_OK)
    assert a.cuidar("1") == "video_perdido" and a.freio.conta["camera perdida"] == 1


def test_sem_leitura_depois_conta_no_freio():
    a, _ = montar([NTP, None], NTP_OK)
    assert a.cuidar("1") == "nao_conferido" and a.freio.conta["sem leitura depois da correcao"] == 1


def test_put_sem_resposta_que_gravou_reinicia():
    a, ch = montar([SEM_H265, BOA], ["h265plus=1: FALHOU canal 1: PUT sem resposta (ReadTimeout): PODE TER MUDADO, confira"])
    assert a.cuidar("1") == "corrigido" and "REINICIO" in ch
    a, ch = montar([SEM_H265], ["h265plus=1: FALHOU canal 1: PUT 403"])          # recusado de verdade: nao reinicia
    assert a.cuidar("1") == "incompleto" and "REINICIO" not in ch and a.freio.conta["nenhuma correcao aceita"] == 1


def test_modelo_nao_validado_nao_grava():
    a, ch = montar([NTP])
    a.combinacoes = set()
    assert a.cuidar("1") == "pendente" and ch == []


def test_exclusao_e_horario():
    a, ch = montar([NTP])
    al.cc.motivo_exclusao = lambda *_: "sede"
    assert a.cuidar("1") == "excluido"
    al._agora = lambda: "16:30"
    assert a.cuidar("2") == "adiado" and ch == []


def test_piloto():
    a, _ = montar([NTP, BOA], NTP_OK)
    a.lote([str(n) for n in range(5)])              # so 1 gravou: piloto continua
    assert not a.freio.piloto_ok
    a, _ = montar([NTP, BOA] * 5, NTP_OK)
    al.SIMULTANEOS = 1
    a.lote([str(n) for n in range(5)])
    assert a.freio.piloto_ok
    a, _ = montar([NTP, None], NTP_OK)
    assert a.lote([str(n) for n in range(20)])["nao_conferido"] >= 1 and "piloto" in a.freio.parado()
    assert len(a.estado.dvrs) <= 5


def test_fila_da_tarde_repete_so_quem_nao_foi_lido():
    def ha(horas, status):
        return {"status": status, "hora": (datetime.now() - timedelta(hours=horas)).isoformat(timespec="seconds")}
    assert al.entra_na_fila({}) and al.entra_na_fila(ha(4, "sem_leitura")) and not al.entra_na_fila(ha(1, "sem_leitura"))
    assert not al.entra_na_fila(ha(0, "erro")) and al.entra_na_fila(ha(30, "erro"))
    assert not al.entra_na_fila(ha(99, "corrigido")) and not al.entra_na_fila(ha(99, "pendente"))
    assert not al.entra_na_fila({"status": "falta_reiniciar", "tentou_reiniciar_em": al._hoje()})


def com_banco(a, dvrs, excluidos=()):
    """Banco falso: (codigo, familia, ativo, status do monitor, serial)."""
    al._RAIZ = tempfile.mkdtemp(prefix="agente_")
    os.makedirs(os.path.join(al._RAIZ, "instance"))
    con = sqlite3.connect(os.path.join(al._RAIZ, "instance", "dvrs.db"))
    con.execute("CREATE TABLE dvrs(id, codigo, nome_local, ativo, tipo_equipamento, tipo_stream, numero_serie)")
    con.execute("CREATE TABLE dvr_monitor(dvr_id, status)")
    for n, (codigo, familia, ativo, situacao, serial) in enumerate(dvrs):
        con.execute("INSERT INTO dvrs VALUES (?,?,'x',?,'dvr',?,?)", (n, codigo, ativo, familia, serial))
        con.execute("INSERT INTO dvr_monitor VALUES (?,?)", (n, situacao))
    con.commit()
    con.close()
    al.cc.excluido = lambda c, _n: c in excluidos


def test_faltam_separa_offline_e_a_fila_so_leva_online():
    a, _ = montar([BOA])
    com_banco(a, [("1", "hikvision", 1, "offline", "VELHO"), ("2", "jfl", 1, "online", "VELHO"), ("3", "intelbras", 1, "online", "VELHO"),
                  ("4", "jfl", 0, "online", "VELHO"), ("5", "jfl", 1, "online", "VELHO"), ("6", "jfl", 1, "online", "VELHO")], "6")
    a.estado.anotar("5", status="corrigido")
    assert a.faltam() == [("1", False), ("2", True)] and a.fila() == ["2"] and a.trocados() == []


def test_dvr_trocado_volta_para_a_fila_com_ficha_nova():
    a, ch = montar([SEM_H265, BOA], REBOOT)
    a.estado.anotar("1", status="corrigido", reiniciado=True, tentativas_reinicio=2, tentativas=2)
    al._gravar_json(al.BASE, {"checados": ["2"], "combinacoes": ["M|V4.70.160"]})
    com_banco(a, [("1", "jfl", 1, "online", "VEL HO"), ("2", "jfl", 1, "online", "VELHO"), ("3", "intelbras", 1, "online", "VELHO")])
    assert a.fila() == []   # congela os seriais; espaco no serial nao e troca
    com_banco(a, [("1", "jfl", 1, "online", "NOVO"), ("2", "jfl", 1, "online", "NOVO"), ("3", "intelbras", 1, "online", "NOVO")])
    assert sorted(a.fila()) == ["1", "2"] and a.trocados() == [("1", "jfl"), ("2", "jfl"), ("3", "intelbras")]
    SERIAL[0] = "NOVO"
    try:
        assert a.cuidar("1") == "corrigido" and "REINICIO" in ch   # o reinicio do aparelho antigo nao conta
        assert a.estado.dvrs["1"]["trocado"] == "NOVO" and a.estado.dvrs["1"]["aparelho_anterior"]["status"] == "corrigido"
        assert a.fila() == ["2"] and al.Agente(False).seriais.vistos["1"] == {"dvr": "NOVO", "cadastro": "NOVO"}
    finally:
        SERIAL[0] = "VELHO"


def test_agente_ve_a_troca_antes_do_cadastro_e_nao_repete():
    a, ch = montar([BOA])
    a.estado.anotar("1", status="sem_leitura", hora="2026-01-01T00:00:00")
    com_banco(a, [("1", "jfl", 1, "online", "VELHO")])
    a.fila()
    SERIAL[0] = "NOVO"
    try:
        assert a.cuidar("1") == "ok" and a.estado.dvrs["1"]["trocado"] == "NOVO"
        com_banco(a, [("1", "jfl", 1, "online", "NOVO")])   # o cadastro alcanca no dia seguinte
        assert a.fila() == [] and ch == []
    finally:
        SERIAL[0] = "VELHO"


def test_cadastro_diferente_mas_mesmo_aparelho_nao_zera_a_ficha():
    a, ch = montar([SEM_H265], REBOOT)
    a.estado.anotar("1", status="corrigido", reiniciado=True)
    com_banco(a, [("1", "jfl", 1, "online", "OUTRO")])   # cadastro velho; a coleta guardou VELHO, que e o real
    assert a.fila() == ["1"]
    a.cuidar("1")
    assert "REINICIO" not in ch and a.fila() == [] and "trocado" not in a.estado.dvrs["1"]


def test_trocado_que_nao_responde_continua_faltando():
    a, _ = montar([None])
    a.estado.anotar("1", status="corrigido")
    com_banco(a, [("1", "jfl", 1, "online", "VELHO")])
    a.fila()
    com_banco(a, [("1", "jfl", 1, "online", "NOVO")])
    assert a.cuidar("1") == "sem_leitura" and a.faltam() == [("1", True)] and a.fila() == []   # so depois de 3 h


def test_simular_nao_grava_a_troca():
    montar([BOA])
    a = al.Agente(True)
    com_banco(a, [("1", "jfl", 1, "online", "VELHO")])
    a.fila()
    SERIAL[0] = "NOVO"
    try:
        assert a.cuidar("1") == "simulado" and not a.estado.dvrs and a.seriais.vistos == {"1": {"dvr": "VELHO", "cadastro": "VELHO"}}
    finally:
        SERIAL[0] = "VELHO"


def _com_serial(a, serial):
    SERIAL[0] = serial
    try:
        return a.cuidar("1")
    finally:
        SERIAL[0] = "VELHO"


def test_aparelho_que_volta_do_conserto_nao_herda_a_ficha_do_substituto():
    a, ch = montar([SEM_H265, BOA], REBOOT)
    com_banco(a, [("1", "jfl", 1, "online", "VELHO")])
    a.fila()
    assert _com_serial(a, "VELHO") == "corrigido" and ch.count("REINICIO") == 1
    al.ler, al.reiniciar = (lambda _c: (SEM_H265, "")), (lambda _c: ch.append("TENTOU") or "nao enviado: x")
    assert _com_serial(a, "SUBST") == "falta_reiniciar"
    al.ler, al.reiniciar = (lambda _c: (BOA, "")), (lambda _c: ch.append("REINICIO"))
    com_banco(a, [("1", "jfl", 1, "online", "SUBST")])
    a.fila()
    com_banco(a, [("1", "jfl", 1, "online", "VELHO")])
    a.estado.anotar("1", tentou_reiniciar_em="2026-01-01")   # outro dia
    assert a.fila() == ["1"] and _com_serial(a, "VELHO") == "ok" and ch.count("REINICIO") == 1
    assert a.estado.dvrs["1"]["reiniciado"] is True   # continua sem direito a outro reinicio


def test_exclusao_pelo_nome_do_aparelho_sobrevive_a_troca():
    a, ch = montar([SEM_H265], REBOOT)
    com_banco(a, [("1", "jfl", 1, "online", "VELHO")])
    a.fila()
    al.cc.motivo_exclusao = lambda *_: "SEDE"
    assert _com_serial(a, "VELHO") == "excluido" and a.fila() == []
    al.cc.motivo_exclusao, ler = (lambda *_: None), al.ler
    com_banco(a, [("1", "jfl", 1, "online", "NOVO")])
    assert a.fila() == ["1"]
    al.ler = lambda _c: (None, "sem rede")
    assert _com_serial(a, "NOVO") == "sem_leitura"
    al.ler = ler
    assert _com_serial(a, "NOVO") == "excluido" and ch == [] and a.fila() == []


def test_gabarito_trocado_nunca_entra_na_fila():
    a, _ = montar([BOA])
    com_banco(a, [(al.GABARITO, "hikvision", 1, "online", "VELHO")])
    a.fila()
    com_banco(a, [(al.GABARITO, "hikvision", 1, "online", "NOVO")])
    assert a.fila() == [] and a.trocados() == [(al.GABARITO, "hikvision")]


def test_intelbras_novo_e_acompanhado_e_sai_da_lista_com_conferido():
    a, _ = montar([BOA])
    com_banco(a, [("1", "jfl", 1, "online", "VELHO")])
    a.fila()
    for serial in ("X", "Y"):
        com_banco(a, [("9", "intelbras", 1, "online", serial), ("8", "jfl", 1, "online", "Z")])
        trocados = a.trocados()
    assert trocados == [("9", "intelbras")] and "8" not in a.seriais.vistos
    guardado = sys.argv, al.PASTA
    al.PASTA = tempfile.mkdtemp(prefix="agente_")
    try:
        sys.argv = ["x", "--conferido", "9"]
        assert al.main() == 0
        sys.argv = ["x", "--conferido", "nao-existe"]
        assert al.main() == 1
    finally:
        sys.argv, al.PASTA = guardado
    assert al.Agente(False).trocados() == []


def test_coleta_isapi_apaga_a_sobra_do_intelbras():
    import dvr_core.http
    import dvr_core.isapi
    import dvr_core.repo
    import dvr_tools
    pasta = tempfile.mkdtemp(prefix="agente_")
    open(os.path.join(pasta, "Encode.json"), "w").close()
    trocas = [(dvr_core.repo, "carregar_dvr", lambda _c: {"ip": "x", "tipo": "hikvision", "usuario": "u", "fila_senhas": [], "canais": 1}),
              (dvr_core.isapi, "_autenticar_url", lambda *_a, **_k: ("auth", None)), (dvr_tools, "porta_http_dvr", lambda *_: 8080),
              (al.cc, "_pasta_dvr", lambda _c: pasta), (al.cc, "_baixar", lambda *_: ("<x/>", False))]
    antes = [(m, n, getattr(m, n)) for m, n, _ in trocas]
    try:
        for m, n, f in trocas:
            setattr(m, n, f)
        assert al.cc.coletar("1") is None and not al.cc.rpc2.eh_rpc2(pasta)
    finally:
        for m, n, f in antes:
            setattr(m, n, f)


def test_desligado_sem_gabarito_ou_sem_exclusoes_nao_roda():
    guardado = al._cfg, al.GABARITO, al.ARQUIVO_EXCLUSOES
    ligado = {"agente.ativo": True}
    try:
        al.ARQUIVO_EXCLUSOES = __file__
        assert "desligado" in al.falta_para_rodar(False)           # padrao de fabrica
        assert al.falta_para_rodar(True) is None                   # simular nao grava
        al._cfg = lambda k: ligado.get(k)
        assert al.falta_para_rodar(False) is None
        al.ARQUIVO_EXCLUSOES = __file__ + ".nao-existe"
        assert "agente_exclusoes" in al.falta_para_rodar(False)
        al.GABARITO = ""
        assert "gabarito" in al.falta_para_rodar(False) and "gabarito" in al.falta_para_rodar(True)
    finally:
        al._cfg, al.GABARITO, al.ARQUIVO_EXCLUSOES = guardado


def test_main_desligado_sai_sem_criar_agente():
    guardado = sys.argv, al.Agente, al.PASTA
    al.PASTA = tempfile.mkdtemp(prefix="agente_")
    try:
        sys.argv, al.Agente = ["x"], None    # criar o agente daria TypeError
        assert al.main() == 2 and os.listdir(al.PASTA) == []
    finally:
        sys.argv, al.Agente, al.PASTA = guardado


def test_freio_avisa_os_admins_e_erro_no_envio_nao_derruba():
    import app.telegram
    import app.troca_dvr
    guardado, enviados = (app.telegram.enviar_mensagem_telegram, app.troca_dvr._admins), []
    try:
        app.troca_dvr._admins = lambda: [1, 2]
        app.telegram.enviar_mensagem_telegram = lambda chat, texto: enviados.append((chat, texto))
        al.avisar_parada("camera perdida: 3", 7)
        assert [c for c, _ in enviados] == [1, 2] and "camera perdida: 3" in enviados[0][1] and "Faltam 7" in enviados[0][1]
        app.telegram.enviar_mensagem_telegram = lambda *_: 1 / 0
        al.avisar_parada("x", 1)
    finally:
        app.telegram.enviar_mensagem_telegram, app.troca_dvr._admins = guardado


def test_agendado_registra_erro_no_log_e_usa_a_fila_toda():
    import agente_agendado as ag
    ag.LOG = os.path.join(tempfile.mkdtemp(prefix="agente_"), "x", "agendado.log")
    guardado, visto = (sys.stdout, sys.stderr, sys.argv, al.main), []

    def falha():
        visto.append(sys.argv[1:])
        raise RuntimeError("quebrou")
    try:
        sys.argv, al.main = ["agente_agendado.py"], falha
        codigo = ag.main()
        sys.stdout.close()
    finally:
        sys.stdout, sys.stderr, sys.argv, al.main = guardado
    with open(ag.LOG, encoding="utf-8") as f:
        assert codigo == 1 and visto == [["--lotes", "0"]] and "quebrou" in f.read()


if __name__ == "__main__":
    for nome, f in list(globals().items()):
        if nome.startswith("test_"):
            f()
            print("ok", nome)
