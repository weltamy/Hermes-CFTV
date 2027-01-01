# -*- coding: utf-8 -*-
"""
agente_lote.py -- agente autonomo: checa, corrige e reinicia os DVRs online ainda nao checados, em lotes.
ESCREVE NOS DVRs. Desligado de fabrica: so grava com agente.ativo = true no hermes.toml,
agente.gabarito preenchido e agente_exclusoes.json criado; --simular so pede o gabarito. O que corrige e o que so informa: agente_plano.py.

Uso (checkout principal):
  python ferramentas/agente_lote.py --simular [--lote 50]          le e mostra o plano, nao grava nada
  python ferramentas/agente_lote.py [--lote 50] [--lotes 1]        roda N lotes (0 = ate acabar a fila)
  python ferramentas/agente_lote.py --relatorio
  python ferramentas/agente_lote.py --conferido <codigo>           DVR trocado que voce checou a mao
  python ferramentas/agente_lote.py --liberar-freio                depois de ver por que parou

Travas:
- lista de exclusao conferida ao montar a fila, pelo corrigir_dvr.py antes de gravar e de novo antes de reiniciar;
- so corrige modelo+firmware ja validado (instance/agente_lote/base.json) e com a coleta completa;
- horario: nao comeca DVR depois de agente.fim_dvr nem reinicia depois de agente.fim_reinicio;
- piloto: grupos de 5 ate 3 DVRs gravados e conferidos; so depois os lotes cheios;
- para sozinho (e so volta com --liberar-freio): 2 DVRs sem voltar do reinicio, 3 com camera perdida, 3 que recusam
  o reinicio, 3 sem leitura depois da correcao, ou metade do lote sem resposta. Conta entre execucoes e avisa os admins do bot;
- no maximo 1 reinicio por DVR; se o ajuste voltar atras depois dele, vira pendencia;
- Intelbras fica fora (OSD exige olhar a imagem): use corrigir_dvr.py;
- criar o arquivo instance/agente_lote/PARAR interrompe entre um DVR e outro.
- agendado as 11h e 15h (agente_agendado.py): pega quem estava offline e voltou e quem
  foi trocado (serial novo no cadastro);
Estado por DVR em instance/agente_lote/estado.json: rodar de novo continua de onde parou.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import checar_config as cc  # mesma pasta (poe a raiz no sys.path, faz chdir e le o .env)
from agente_exclusoes import ARQUIVO as ARQUIVO_EXCLUSOES
from agente_plano import Leitura, Plano, planejar

_RAIZ = cc._RAIZ
PASTA = os.path.join(_RAIZ, "instance", "agente_lote")
ESTADO, BASE, CONTROLE, PARAR, SERIAIS = (os.path.join(PASTA, n) for n in (
    "estado.json", "base.json", "controle.json", "PARAR", "seriais.json"))
_cfg = cc._hc.cfg
GABARITO = str(_cfg("agente.gabarito") or "").strip()
FAMILIAS = ("hikvision", "jfl")
SIMULTANEOS, REINICIOS_SIMULTANEOS, CANARIOS = 6, 4, 5
INICIO, FIM_DVR, FIM_REINICIO = (
    str(_cfg(f"agente.{k}")) for k in ("inicio", "fim_dvr", "fim_reinicio"))
ESPERA_CAIR_S, ESPERA_VOLTAR_S = 120, 420
LIMITES = {"sem retorno do reinicio": 2, "camera perdida": 3, "reinicio recusado": 3, "sem leitura depois da correcao": 3,
           "nenhuma correcao aceita": 5}
PILOTO_MINIMO, MAX_TENTATIVAS, MINIMO_PARA_METADE = 3, 2, 10
PRONTOS = {"ok", "corrigido", "pendente", "excluido", "video_perdido"}   # nao voltam para a fila
RELER_DEPOIS_H = 3   # sem_leitura nao gravou nada: a rodada das 15h tenta de novo quem falhou as 11h
TENTAR_AMANHA = {"erro", "nao_conferido", "incompleto"}   # sem_retorno volta logo: nao reinicia de novo
RUINS = {"erro", "sem_retorno", "video_perdido", "nao_conferido"}


def _agora() -> str:
    return datetime.now().strftime("%H:%M")


def _hoje() -> str:
    return datetime.now().date().isoformat()


def entra_na_fila(d: dict) -> bool:
    """Se o DVR com esta ficha ({} = nunca visto) ainda deve ser tentado agora."""
    status, hora = d.get("status"), d.get("hora", "")
    if status == "sem_leitura":
        return not hora or datetime.now() - datetime.fromisoformat(hora) >= timedelta(hours=RELER_DEPOIS_H)
    if status in TENTAR_AMANHA:
        return not hora.startswith(_hoje())
    if status == "falta_reiniciar":
        return d.get("tentou_reiniciar_em") != _hoje()
    return status not in PRONTOS


def _gravar_json(caminho: str, dados: object) -> None:
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(caminho + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    for tentativa in range(20):   # no Windows falha enquanto outro processo (backup, antivirus) le o arquivo
        try:
            return os.replace(caminho + ".tmp", caminho)
        except PermissionError:
            if tentativa == 19:
                raise
            time.sleep(0.25)


def _ler_json(caminho: str, padrao):
    if not os.path.exists(caminho):
        return padrao
    with open(caminho, encoding="utf-8") as f:   # arquivo corrompido: erro de proposito, nao recomeca do zero
        return json.load(f)


class Estado:
    def __init__(self) -> None:
        self.dvrs: dict[str, dict] = _ler_json(ESTADO, {})
        self.trava = threading.Lock()

    def anotar(self, codigo: str, **campos) -> None:
        with self.trava:
            self.dvrs = {**self.dvrs, codigo: {**self.dvrs.get(codigo, {}), **campos,
                                               "hora": datetime.now().isoformat(timespec="seconds")}}
            _gravar_json(ESTADO, self.dvrs)

    def recomecar(self, codigo: str, serial: str, serial_antigo: str) -> dict:
        """Outro aparelho no mesmo codigo: ficha nova. Guarda quais seriais ja foram reiniciados: se o antigo voltar do
        conserto, a trava de 1 reinicio por aparelho continua valendo para ele."""
        with self.trava:
            antes = self.dvrs.get(codigo, {})
            reiniciados = [*antes.get("reiniciados", []), *([serial_antigo] if antes.get("reiniciado") else [])]
            ficha = {"status": "em_andamento", "trocado": serial, "reiniciado": serial in reiniciados, "reiniciados": reiniciados,
                     "aparelho_anterior": {k: v for k, v in antes.items() if k in ("status", "hora", "modelo", "acoes")},
                     "hora": datetime.now().isoformat(timespec="seconds")}
            self.dvrs = {**self.dvrs, codigo: ficha}
            _gravar_json(ESTADO, self.dvrs)
        return ficha


def _serial(texto: str | None) -> str:
    return re.sub(r"\s+", "", texto or "").upper()   # o mesmo serial ja veio com e sem espacos


class Seriais:
    """Por codigo: `dvr` = serial do aparelho na ultima checagem; `cadastro` = o do cadastro naquela hora. O cadastro so e
    atualizado 1x por dia (serial_auto): sem guardar o atrasado, ele pareceria outra troca."""

    def __init__(self) -> None:
        self.trava = threading.Lock()
        self.vistos: dict[str, dict[str, str]] | None = _ler_json(SERIAIS, None)

    def acompanhar(self, cadastro: dict[str, str], familias: dict[str, str]) -> None:
        """1a vez: parte do serial guardado na coleta de cada DVR ou, sem ele, do cadastro. Depois, so inclui Intelbras/INPEX
        novos (os outros entram quando sao checados) e esquece o serial atrasado quando o cadastro alcanca o do aparelho."""
        novos = dict(self.vistos or {})
        for codigo, texto in cadastro.items():
            no_cadastro, visto = _serial(texto), novos.get(codigo)
            if visto:
                if no_cadastro == visto["dvr"] != visto["cadastro"]:
                    novos[codigo] = {"dvr": no_cadastro, "cadastro": no_cadastro}
                continue
            if self.vistos is not None and familias[codigo] in FAMILIAS:
                continue
            da_coleta = _serial(cc.equipamento_ao_vivo(cc._pasta_dvr(codigo))["serial"]) if self.vistos is None else ""
            if serial := da_coleta or no_cadastro:
                novos[codigo] = {"dvr": serial, "cadastro": serial}
        if novos != self.vistos:
            self.vistos = novos
            _gravar_json(SERIAIS, novos)

    def trocado_no_cadastro(self, codigo: str, no_cadastro: str | None) -> bool:
        visto = (self.vistos or {}).get(codigo)
        return bool(visto and _serial(no_cadastro) and _serial(no_cadastro) not in visto.values())

    def antigo(self, codigo: str, ao_vivo: str | None) -> str | None:
        """Serial que estava la antes, se o aparelho respondendo agora for outro."""
        visto = (self.vistos or {}).get(codigo)
        return visto["dvr"] if visto and _serial(ao_vivo) and _serial(ao_vivo) != visto["dvr"] else None

    def anotar(self, codigo: str, ao_vivo: str | None, no_cadastro: str | None) -> None:
        if not _serial(ao_vivo):
            return
        with self.trava:
            novo = {"dvr": _serial(ao_vivo), "cadastro": _serial(no_cadastro) or _serial(ao_vivo)}
            if (self.vistos or {}).get(codigo) != novo:
                self.vistos = {**(self.vistos or {}), codigo: novo}
                _gravar_json(SERIAIS, self.vistos)


class Freio:
    """Motivo de parar, visto por todas as threads e guardado entre execucoes."""

    def __init__(self) -> None:
        dados = _ler_json(CONTROLE, {})
        self.motivo: str | None = dados.get("motivo")
        self.conta, self.piloto_ok = Counter(dados.get("conta", {})), bool(dados.get("piloto_ok"))
        self.trava = threading.Lock()

    def _guardar(self) -> None:
        _gravar_json(CONTROLE, {"motivo": self.motivo, "conta": self.conta, "piloto_ok": self.piloto_ok})

    def somar(self, tipo: str) -> None:
        with self.trava:
            self.conta[tipo] += 1
            if self.conta[tipo] >= LIMITES[tipo]:
                self.motivo = self.motivo or f"{self.conta[tipo]} DVRs com {tipo}"
            self._guardar()

    def parar(self, motivo: str) -> None:
        with self.trava:
            self.motivo = self.motivo or motivo
            self._guardar()

    def piloto_aprovado(self) -> None:
        with self.trava:
            self.piloto_ok = True
            self._guardar()

    def liberar(self) -> None:
        self.motivo, self.conta = None, Counter()
        self._guardar()

    def parado(self) -> str | None:
        return "arquivo PARAR" if os.path.exists(PARAR) else self.motivo


# ---------- leitura ----------

def _combinacao(pasta: str) -> str:
    v = cc.equipamento_ao_vivo(pasta)
    firmware = (v["firmware"] or "").split()[0] if v["firmware"] else "?"
    return f"{re.sub(r'\s+', '', v['modelo'] or '?')}|{firmware}"


def base() -> dict:
    """Congela, na 1a vez, os DVRs ja checados nas rodadas e as combinacoes modelo|firmware validadas nelas."""
    dados = _ler_json(BASE, None)
    if dados is None:
        pastas = [os.path.join(cc.PASTA, p) for p in os.listdir(cc.PASTA)]
        dados = {"checados": sorted(os.path.basename(p) for p in pastas),
                 "combinacoes": sorted({_combinacao(p) for p in pastas} - {"?|?"})}
        _gravar_json(BASE, dados)
    return dados


def ler(codigo: str) -> tuple[Leitura | None, str]:
    """Coleta e compara. (None, motivo) se a coleta nao veio inteira: leitura parcial vira diferenca falsa."""
    erro = cc.coletar(codigo)
    if erro and erro.startswith("parcial"):
        time.sleep(5)
        erro = cc.coletar(codigo)
    if erro:
        return None, erro
    pasta = cc._pasta_dvr(codigo)
    if cc.rpc2.eh_rpc2(pasta):
        return None, "Intelbras (ou coleta antiga de quando era): fazer a parte"
    alvo = cc.extrair(codigo)
    if not alvo["canais"]:
        return None, "nenhum canal lido"
    especiais = tuple(f"c{n}." for n in alvo.get("especiais", {}))   # canal com ajuste tecnico: nada nele
    difs = tuple(d for d in cc.comparar(cc.extrair(GABARITO), alvo) if not (especiais and d[0].startswith(especiais)))
    vivo = cc.equipamento_ao_vivo(pasta)
    canais, streams = cc._ler(pasta, "canais"), cc._ler(pasta, "streams")
    nomes, com_video, smart, movimento = {}, {}, {}, {}
    for n, itens in alvo["canais"].items():
        movimento[n] = str(itens.get("movimento")).lower() == "true"
        entrada = cc._bloco(canais, "VideoInputChannel", n)
        nomes[n] = cc._v(entrada, "name") or ""
        sinal = cc._v(entrada, "resDesc")
        com_video[n] = None if not sinal else "NO VIDEO" not in sinal.upper()
        smart[n] = cc._v(cc._sub(cc._bloco(streams, "StreamingChannel", f"{n}01"), "SmartCodec"), "enabled") == "true"
    cliente = cc._cliente(codigo).strip()
    return Leitura(cc._eh_jfl(pasta), vivo["modelo"] or "?", (vivo["firmware"] or "?").split()[0],
                   cc._nome_e_firmware(pasta)[0] or "", cc.nome_padrao(codigo, cliente) if cliente else "", difs,
                   nomes, com_video, smart, movimento), ""


# ---------- escrita ----------

def corrigir(codigo: str, acoes: tuple[str, ...]) -> list[str]:
    """Processo separado por DVR. Nunca passa --liberado: a trava da lista de exclusao vale sempre."""
    r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "corrigir_dvr.py"),
                        codigo, *acoes], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1500,
                       cwd=_RAIZ, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    linhas = [x for x in r.stdout.splitlines() if x.strip() and not x.startswith("dvr_repo:")]
    if r.returncode and not any(re.search(r"FALHOU|BLOQUEADO|falhou|sem resposta", x) for x in linhas):
        linhas.append(f"FALHOU: saida {r.returncode} {(r.stderr.strip().splitlines() or [''])[-1][:120]}")
    return linhas


def reiniciar(codigo: str) -> str | None:
    """Reinicia (so ISAPI) e espera a porta web cair, voltar e autenticar. None = voltou; senao o motivo."""
    import socket

    from dvr_core.comandos import _reboot_isapi
    from dvr_core.config import SERIE_ISAPI
    from dvr_core.http import _fechar_http_thread, _http
    from dvr_core.isapi import _autenticar_url
    from dvr_core.repo import carregar_dvr
    from dvr_tools import porta_http_dvr
    cad = carregar_dvr(codigo)
    if not cad or cad["tipo"] not in SERIE_ISAPI:
        return "nao enviado: so ISAPI"
    ip, porta = cad["ip"], porta_http_dvr(cad)
    url = f"http://{ip}:{porta}/ISAPI/System/deviceInfo"
    auth = _autenticar_url(ip, porta, url, cad["usuario"], cad["fila_senhas"], verbose=False)[0]
    if not auth:
        return "nao enviado: autenticacao falhou"
    try:
        motivo = cc.motivo_exclusao(codigo, cc._v(_http.get(url, auth=auth, timeout=15).text, "deviceName"))
    except OSError as exc:
        return f"nao enviado: {exc.__class__.__name__}"
    if motivo:
        return f"nao enviado: {motivo}"
    r = _reboot_isapi(ip, porta, auth)
    if not r["ok"] and r["status_code"] != "erro":   # "erro" = sem resposta: pode ter aceitado, entao espera cair
        return f"recusado: {r['status_code']}"

    def _responde() -> bool:
        try:
            socket.create_connection((ip, porta), 3).close()
            return True
        except OSError:
            return False

    def _entrar() -> str:
        """'200' = entrou. Login e conexao novos a cada vez (a sessao de antes do reinicio ja falhou em V4.83.614 que
        estava no ar), mas so com a senha que ja serviu: tentar a fila toda num DVR subindo pode bloquear o usuario."""
        _fechar_http_thread()
        try:
            return str(_http.get(url, auth=type(auth)(auth.username, auth.password), timeout=10).status_code)
        except OSError as exc:
            return exc.__class__.__name__
    limite, falhas = time.time() + ESPERA_CAIR_S, 0
    while falhas < 3:   # uma conexao perdida ainda nao e queda
        if time.time() > limite:
            return "recusado: o DVR nao caiu"
        falhas = 0 if _responde() else falhas + 1
        time.sleep(3)
    inicio, respostas = time.time(), []
    while time.time() < inicio + ESPERA_VOLTAR_S:
        if _responde():
            time.sleep(10)
            respostas.append(_entrar())
            print(f"      {codigo}: {time.time() - inicio:.0f} s depois de cair, login = {respostas[-1]}", flush=True)
            if respostas[-1] == "200":
                return None
        time.sleep(5)
    if respostas:
        return f"sem retorno: a porta web voltou, mas o login falhou {len(respostas)}x ({', '.join(sorted(set(respostas)))})"
    return "sem retorno: a porta web nao voltou"


def pede_reinicio(acoes) -> set[str]:
    """{'h265plus:3', 'idioma'}: partes do plano que so valem depois de reiniciar."""
    return {p for a in acoes for nome, _, valor in [a.partition("=")]
            for p in ([f"h265plus:{n}" for n in valor.split(",")] if nome == "h265plus" else ["idioma"] if nome == "idioma" else [])}


# ---------- um DVR ----------

class Agente:
    def __init__(self, simular: bool) -> None:
        self.simular, self.freio, self.estado = simular, Freio(), Estado()
        self.combinacoes = set(base()["combinacoes"])
        self.seriais, self.no_cadastro = Seriais(), {}   # codigo -> serial do cadastro, lido em cadastro()
        self.banco, self.vagas = threading.Lock(), threading.Semaphore(REINICIOS_SIMULTANEOS)

    def cuidar(self, codigo: str) -> str:
        """Checa, corrige, reinicia e confere. Devolve o status anotado."""
        if self.freio.parado() or not INICIO <= _agora() < FIM_DVR:
            return "adiado"
        try:
            status = self._cuidar(codigo)
        except Exception as exc:  # noqa: BLE001 -- um DVR nao pode derrubar o lote; fica anotado
            status = "erro"
            if not self.simular:
                try:
                    self.estado.anotar(codigo, status=status, motivo=f"{exc.__class__.__name__}: {str(exc)[:200]}")
                except OSError:
                    self.freio.motivo = "nao consegue gravar o estado em disco"
        print(f"{_agora()} {codigo}: {status}", flush=True)
        return status

    def _cuidar(self, codigo: str) -> str:
        anterior = self.estado.dvrs.get(codigo, {})
        leitura, erro = ler(codigo)
        if not leitura:
            return self._fim(codigo, "sem_leitura", motivo=erro)
        serial = cc.equipamento_ao_vivo(cc._pasta_dvr(codigo))["serial"]
        antigo = self.seriais.antigo(codigo, serial)
        era_excluido = bool(antigo and anterior.get("era_excluido"))   # marca propria: o status muda se uma leitura falhar
        if antigo:
            print(f"{_agora()} {codigo}: DVR trocado, {antigo} -> {_serial(serial)}", flush=True)
            if not era_excluido:
                anterior = {} if self.simular else self.estado.recomecar(codigo, _serial(serial), antigo)
        if not self.simular:
            self.seriais.anotar(codigo, serial, self.no_cadastro.get(codigo))
        if era_excluido:   # a exclusao vinha do nome gravado no aparelho antigo; o novo tem nome de fabrica
            return self._fim(codigo, "excluido", era_excluido=True, motivo="DVR trocado e o anterior era da lista de exclusao: confirmar")
        with self.banco:
            cadastro = [m[0] for m in cc.conferir_cadastro(codigo, cc._pasta_dvr(codigo))]
        if motivo := cc.motivo_exclusao(codigo, leitura.nome_dvr):
            return self._fim(codigo, "excluido", era_excluido=True, motivo=motivo)
        plano = planejar(leitura)
        combinacao = _combinacao(cc._pasta_dvr(codigo))
        if combinacao not in self.combinacoes:
            plano = Plano((), (), (f"modelo e firmware ainda nao validados: {combinacao}", *plano.acoes, *plano.pendencias))
        if anterior.get("reiniciado"):   # 1 reinicio por DVR: o que voltou atras depois dele e limitacao do firmware
            voltou = [a for a in plano.acoes if pede_reinicio([a])]
            plano = Plano(tuple(a for a in plano.acoes if a not in voltou), (),
                          (*(f"voltou depois do reinicio: {a}" for a in voltou), *plano.pendencias))
        # interrompido no meio da correcao: o que ja foi gravado nao aparece mais como diferenca, mas falta reiniciar
        falta = bool(anterior.get("falta_reiniciar")) or bool(set(anterior.get("talvez_reiniciar", ())) - pede_reinicio(plano.acoes))
        depois = tuple(dict.fromkeys((*anterior.get("depois", ()), *plano.depois_do_reinicio)))
        video_antes = anterior.get("video_antes") or [n for n, v in leitura.com_video.items() if v]
        resumo = {"modelo": combinacao, "pendencias": list(plano.pendencias),
                  "cadastro": anterior.get("cadastro") or cadastro,
                  "acoes": list(dict.fromkeys((*anterior.get("acoes", ()), *plano.acoes)))}
        if self.simular:
            print(f"--- {codigo} [{combinacao}] {len(leitura.difs)} diferencas\n    acoes: {' | '.join(plano.acoes) or 'nenhuma'}"
                  + (" | REINICIAR" if pede_reinicio(plano.acoes) else "")
                  + f"\n    so informar: {' | '.join(plano.pendencias) or 'nada'}", flush=True)
            return "simulado"
        if not (plano.acoes or falta or depois or anterior.get("video_antes")):
            return self._fim(codigo, "pendente" if plano.pendencias else "ok", motivo="", **resumo)

        self.estado.anotar(codigo, status="em_andamento", motivo="", depois=list(depois), falta_reiniciar=falta,
                           talvez_reiniciar=sorted(pede_reinicio(plano.acoes)), video_antes=video_antes, **resumo)
        saida = corrigir(codigo, plano.acoes) if plano.acoes else []
        gravou = [x for x in saida if "FALHOU" not in x and " -> " in x]
        falta = falta or any(re.search(r"reboot|^idioma: ", x, re.I) for x in gravou)
        self.estado.anotar(codigo, saida=[*anterior.get("saida", []), *saida], falta_reiniciar=falta, gravou=bool(gravou))
        if any("BLOQUEADO" in x for x in saida):
            return self._fim(codigo, "erro", motivo=saida[0])
        talvez = pede_reinicio(plano.acoes)
        if talvez and not falta and any("FALHOU" in x for x in saida):   # sem resposta pode ter gravado: rele antes de decidir
            agora, erro = ler(codigo)
            if not agora:
                self.freio.somar("sem leitura depois da correcao")
                return self._fim(codigo, "nao_conferido", motivo=erro)   # talvez_reiniciar fica para a proxima passada
            falta = bool(talvez - pede_reinicio(planejar(agora).acoes))
        self.estado.anotar(codigo, falta_reiniciar=falta, talvez_reiniciar=[])
        if plano.acoes and not gravou and any("FALHOU" in x or "falhou" in x for x in saida):
            self.freio.somar("nenhuma correcao aceita")
        if falta and anterior.get("reiniciado"):
            falta = False
            self.estado.anotar(codigo, falta_reiniciar=False, pede_outro_reinicio=True)
        if falta:
            falha = self._reiniciar(codigo, anterior)
            if falha:
                return falha
        if depois:
            self.estado.anotar(codigo, saida=[*self.estado.dvrs[codigo]["saida"], *corrigir(codigo, depois)], depois=[])
        return self._conferir(codigo, video_antes)

    def _reiniciar(self, codigo: str, anterior: dict) -> str | None:
        """None = reiniciou e voltou; senao o status final deste DVR por hoje."""
        with self.vagas:
            if self.freio.parado() or _agora() >= FIM_REINICIO:
                return self._fim(codigo, "falta_reiniciar", motivo="adiado")   # sem tentativa: continua na frente da fila
            tentativas = anterior.get("tentativas_reinicio", 0) + 1
            if tentativas > MAX_TENTATIVAS:   # caiu duas vezes no meio da espera
                return self._fim(codigo, "pendente", pendencias=["reinicio interrompido 2 vezes: conferir"])
            self.estado.anotar(codigo, tentou_reiniciar_em=_hoje(), tentativas_reinicio=tentativas)
            falha = reiniciar(codigo)
        if not falha:
            self.estado.anotar(codigo, falta_reiniciar=False, reiniciado=True)
            time.sleep(20)
            return None
        if falha.startswith("sem retorno"):   # se voltar sozinho, a proxima passada so termina a media e confere
            self.estado.anotar(codigo, falta_reiniciar=False, reiniciado=True)
            self.freio.somar("sem retorno do reinicio")
            return self._fim(codigo, "sem_retorno", motivo=falha)
        if falha.startswith("recusado"):
            self.freio.somar("reinicio recusado")
        if tentativas >= MAX_TENTATIVAS:
            return self._fim(codigo, "pendente", motivo=falha, pendencias=[f"reiniciar pela tela ({falha})"])
        return self._fim(codigo, "falta_reiniciar", motivo=falha)

    def _conferir(self, codigo: str, video_antes: list[int]) -> str:
        ultima, erro = None, ""
        for tentativa in range(3):   # logo depois do reinicio a coleta pode vir parcial e a camera ainda sem sinal
            if tentativa:
                time.sleep(30)
            agora, erro = ler(codigo)
            ultima = agora or ultima
            if agora and all(agora.com_video.get(n) for n in video_antes):
                break
        if not ultima:
            self.freio.somar("sem leitura depois da correcao")
            return self._fim(codigo, "nao_conferido", motivo=erro)
        perdidos = [n for n in video_antes if not ultima.com_video.get(n)]
        resto = planejar(ultima)
        sobra = [f"nao corrigiu: {a}" for a in resto.acoes] + list(resto.pendencias)
        if self.estado.dvrs[codigo].get("pede_outro_reinicio"):
            sobra.append("pede outro reinicio: conferir")
        self.estado.anotar(codigo, video_antes=[])
        if perdidos:
            self.freio.somar("camera perdida")
            return self._fim(codigo, "video_perdido", pendencias=[f"camera sem video depois da correcao: {perdidos}", *sobra])
        tentativas = self.estado.dvrs[codigo].get("tentativas", 0) + 1
        status = "corrigido" if not sobra else "incompleto" if resto.acoes and tentativas < MAX_TENTATIVAS else "pendente"
        return self._fim(codigo, status, pendencias=sobra, tentativas=tentativas, motivo="", conferido=True)

    def _fim(self, codigo: str, status: str, **campos) -> str:
        if self.simular:
            print(f"--- {codigo}: {status} {campos.get('motivo', '')}", flush=True)
        else:
            self.estado.anotar(codigo, status=status, **campos)
        return status

    # ---------- lotes ----------

    def cadastro(self) -> list[tuple]:
        """(codigo, nome, familia, situacao) dos DVRs ativos; guarda o serial de cada um."""
        con = sqlite3.connect(f"file:{os.path.join(_RAIZ, 'instance', 'dvrs.db')}?mode=ro", uri=True)
        try:
            linhas = con.execute("""SELECT d.codigo, d.nome_local, d.tipo_stream, upper(m.status), d.numero_serie
                                    FROM dvrs d JOIN dvr_monitor m ON m.dvr_id = d.id
                                    WHERE d.ativo = 1 AND d.tipo_equipamento = 'dvr' ORDER BY d.codigo""").fetchall()
        finally:
            con.close()
        self.no_cadastro = {linha[0]: linha[4] for linha in linhas}
        self.seriais.acompanhar(self.no_cadastro, {linha[0]: linha[2] for linha in linhas})
        return [linha[:4] for linha in linhas]

    def trocados(self) -> list[tuple[str, str]]:
        """(codigo, familia) com serial novo no cadastro desde a checagem, fora da exclusao."""
        return [(c, familia) for c, nome, familia, _ in self.cadastro()
                if self.seriais.trocado_no_cadastro(c, self.no_cadastro[c]) and not cc.excluido(c, nome)]

    def faltam(self) -> list[tuple[str, bool]]:
        """(codigo, online) dos Hikvision/JFL ativos nunca checados ou trocados depois da checagem, fora da exclusao."""
        checados = set(base()["checados"])

        def _falta(codigo: str) -> bool:
            if self.seriais.trocado_no_cadastro(codigo, self.no_cadastro[codigo]):
                return True
            ficha = self.estado.dvrs.get(codigo)
            return ficha.get("status") not in PRONTOS if ficha else codigo.replace(" ", "") not in checados
        return [(c, situacao not in (None, "OFFLINE")) for c, nome, familia, situacao in self.cadastro()
                if familia in FAMILIAS and c != GABARITO and _falta(c) and not cc.excluido(c, nome)]

    def fila(self) -> list[str]:
        """Quem falta e esta online. Embaralhada (fixa) para nao derrubar a mesma unidade junta."""
        def _agora_sim(codigo: str) -> bool:
            ficha = self.estado.dvrs.get(codigo, {})
            return entra_na_fila(ficha) or ficha.get("status") in PRONTOS   # pronto e ainda falta = trocado
        codigos = [c for c, online in self.faltam() if online and _agora_sim(c)]
        random.Random(1).shuffle(codigos)
        return sorted(codigos, key=lambda c: self.estado.dvrs.get(c, {}).get("status") not in ("em_andamento", "sem_retorno", "falta_reiniciar"))

    def _rodar(self, codigos: list[str]) -> list[str]:
        with ThreadPoolExecutor(SIMULTANEOS) as ex:
            return list(ex.map(self.cuidar, codigos))

    def lote(self, codigos: list[str]) -> Counter:
        feitos: list[str] = []
        gravados = 0
        while codigos and not self.simular and not self.freio.piloto_ok and not self.freio.parado():
            grupo, codigos = codigos[:CANARIOS], codigos[CANARIOS:]
            status = self._rodar(grupo)
            feitos += status
            if ruins := [f"{c}: {s}" for c, s in zip(grupo, status) if s in RUINS]:
                self.freio.parar(f"piloto com problema: {', '.join(ruins)}")
            fichas = [self.estado.dvrs.get(c, {}) for c in grupo]
            gravados += sum(bool(d.get("gravou") and d.get("conferido")) and d.get("status") != "incompleto" for d in fichas)
            if gravados >= PILOTO_MINIMO and not self.freio.parado():
                self.freio.piloto_aprovado()
                print(f"piloto aprovado: {gravados} DVRs gravados e conferidos", flush=True)
        if codigos and not self.freio.parado():
            feitos += self._rodar(codigos)
        conta = Counter(feitos)
        if not self.simular and len(feitos) >= MINIMO_PARA_METADE and (conta["sem_leitura"] + conta["erro"] + conta["nao_conferido"]) * 2 > len(feitos):
            self.freio.parar("mais da metade do lote sem resposta: rede?")
        return conta


def relatorio(dvrs: dict[str, dict]) -> str:
    conta = Counter(d.get("status") for d in dvrs.values())
    acoes = Counter(nome for d in dvrs.values() if d.get("saida") for nome in {a.partition("=")[0] for a in d.get("acoes", [])})
    pend: dict[str, list[str]] = {}
    for codigo, d in sorted(dvrs.items()):
        for p in d.get("pendencias", []) or ([d["motivo"]] if d.get("motivo") else []):
            pend.setdefault(re.sub(r" \(canais [\d,]+\)$", "", p), []).append(codigo)
    linhas = [f"# Agente de lote - {datetime.now():%d/%m/%Y %H:%M}", "", f"{len(dvrs)} DVRs: "
              + ", ".join(f"{s} {n}" for s, n in conta.most_common()),
              f"Reiniciados: {sum(bool(d.get('reiniciado')) for d in dvrs.values())}", "", "## Correcoes (DVRs)", ""]
    if trocados := sorted(c for c, d in dvrs.items() if d.get("trocado")):
        linhas[3:3] = [f"DVR trocado (serial novo), checado de novo: {', '.join(trocados)}"]
    linhas += [f"- {a}: {n}" for a, n in acoes.most_common()] + ["", "## Para decidir", ""]
    linhas += [f"- {p}: {len(c)} -- {', '.join(c)}" for p, c in sorted(pend.items(), key=lambda x: -len(x[1]))]
    return "\n".join(linhas) + "\n"


def _instancia_unica():
    from dvr_core.trava import travar
    return travar(os.path.join(PASTA, "agente.lock")) or sys.exit("ja existe um agente rodando")


def falta_para_rodar(simular: bool) -> str | None:
    """O que impede o agente de rodar nesta instalacao, ou None."""
    if not GABARITO:
        return "defina agente.gabarito no hermes.toml"
    if simular:
        return None
    if not _cfg("agente.ativo"):
        return "agente desligado (agente.ativo = false no hermes.toml); use --simular para so ver o plano"
    if not os.path.exists(ARQUIVO_EXCLUSOES):   # sem o arquivo nada seria excluido: exige que seja de proposito
        return "crie o agente_exclusoes.json (modelo: agente_exclusoes.example.json)"
    return None


def avisar_parada(motivo: str, faltam: int) -> None:
    """Aviso no Telegram aos admins do bot; falha no envio nao muda o resultado da rodada."""
    if not _cfg("agente.avisar_telegram"):
        return
    try:
        from app.telegram import enviar_mensagem_telegram
        from app.troca_dvr import _admins
        texto = (f"\u26d4 Agente de configuracao parado: {motivo}.\nFaltam {faltam} DVRs. Ele so volta depois de "
                 "conferir a causa e rodar: python ferramentas/agente_lote.py --liberar-freio")
        for chat_id in _admins():
            enviar_mensagem_telegram(chat_id, texto)
    except Exception as exc:  # noqa: BLE001
        print(f"aviso no Telegram falhou: {exc.__class__.__name__}", flush=True)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--simular", action="store_true")
    p.add_argument("--relatorio", action="store_true")
    p.add_argument("--liberar-freio", action="store_true")
    p.add_argument("--conferido", metavar="CODIGO", help="DVR trocado que foi checado a mao (Intelbras, INPEX ou o gabarito)")
    p.add_argument("--lote", type=int, default=50)
    p.add_argument("--lotes", type=int, default=1)
    a = p.parse_args()
    if a.relatorio:
        print(relatorio(_ler_json(ESTADO, {})))
        return 0
    if not (a.liberar_freio or a.conferido) and (falta := falta_para_rodar(a.simular)):
        print(f"nao rodou: {falta}")
        return 2
    trava = _instancia_unica()
    if a.liberar_freio:
        Freio().liberar()
        print("freio liberado: contadores zerados")
        return 0
    if a.conferido:
        agente = Agente(False)
        agente.cadastro()
        serial = agente.no_cadastro.get(a.conferido)
        if not _serial(serial):
            print(f"{a.conferido}: nao achei no cadastro ou sem numero de serie")
            return 1
        agente.seriais.anotar(a.conferido, serial, serial)
        print(f"{a.conferido}: serial {_serial(serial)} anotado como checado")
        return 0
    from dvr_core.repo import carregar_dvr
    carregar_dvr(GABARITO)   # abre o cadastro do banco antes das threads
    agente, n, vistos = Agente(a.simular), 0, set()
    ja_parado = agente.freio.motivo
    while not a.lotes or n < a.lotes:
        fila = [c for c in agente.fila() if c not in vistos]   # cada DVR uma vez por execucao
        if not fila or agente.freio.parado() or not INICIO <= _agora() < FIM_DVR:
            break
        n += 1
        print(f"=== lote {n}: {min(a.lote, len(fila))} de {len(fila)} na fila, {_agora()}", flush=True)
        vistos |= set(fila[:a.lote])
        conta = agente.lote(fila[:a.lote])
        print(f"=== fim do lote {n}: {dict(conta)}, {_agora()}", flush=True)
        if not a.simular:
            with open(os.path.join(PASTA, "relatorio.md"), "w", encoding="utf-8", newline="\n") as f:
                f.write(relatorio(agente.estado.dvrs))
    faltam = agente.faltam()
    print(f"ainda faltam {len(faltam)}: {sum(not o for _, o in faltam)} offline; online: {', '.join(c for c, o in faltam if o) or 'nenhum'}", flush=True)
    if trocados := agente.trocados():
        print("trocados por checar: " + ", ".join(
            f"{c} (fazer a parte e depois --conferido)" if f not in FAMILIAS or c == GABARITO else c for c, f in trocados), flush=True)
    print(f"parou: {agente.freio.parado() or 'fim dos lotes pedidos, da fila ou do horario'}", flush=True)
    if agente.freio.motivo and not ja_parado and not a.simular:
        avisar_parada(agente.freio.motivo, len(faltam))
    trava.close()
    return 1 if agente.freio.parado() else 0


if __name__ == "__main__":
    sys.exit(main())
