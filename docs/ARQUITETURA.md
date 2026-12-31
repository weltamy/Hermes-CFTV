# Arquitetura do Hermes

O Hermes roda como três processos que compartilham o mesmo banco SQLite
(`instance/dvrs.db`, a fonte de verdade):

| Processo | Entrada | Papel |
| --- | --- | --- |
| Painel | `wsgi.py` → `app/` | Flask servido por Waitress na porta 5000 |
| Worker | `worker.py` | Rotinas de fundo (opcional: com `HERMES_THREADS=painel` elas rodam dentro do painel) |
| Bot | `bot.py` → `bot_core/` | Bot Telegram de campo; lê o cadastro pela API `/api/*` do painel |

```
             navegador ──HTTP/HLS──► Painel (Flask) ──┐
                                                       ├──► SQLite (instance/dvrs.db)
 Telegram ◄──► Bot ──/api/* (token)──► Painel          │
                                     Worker ───────────┘
 Painel / Worker / Bot ──► dvr_core ──ISAPI / RPC2 / ONVIF+LAPI / RTSP──► DVRs e NVRs
```

## Pastas

- `app/` — o painel, em blueprints: `auth`, `dvrs`, `usuarios`, `monitoramento`, `midia`,
  `logs`, `api`, `relatorios`, `configurar`, `stream`, `mobile`, `topologia`.
  - `monitor.py` — ciclo de disponibilidade (15 min).
  - `diagnostico.py` — diagnóstico profundo (2 h): HD, câmeras, gravação, serial, gateway.
  - `stream.py` — proxy RTSP → HLS com ffmpeg (um ffmpeg por canal, sessões por cliente).
  - `pb_auto.py` — rotina diária que acha câmeras presas em preto e branco (IR).
  - `retencao_auto.py` — quantos dias de gravação o HD guarda.
  - `consumo.py` — CPU/memória dos serviços (`instance/consumo.db`).
  - `armazenamento.py` — medição diária do espaço em disco por tipo de arquivo (página Consumo).
  - `worker_estado.py` — estado e comandos entre painel e worker.
  - `relatorios/` — um módulo por relatório, com exportação Excel.
  - `topologia/` — croquis interativos de locais com vários DVRs (`croquis/exemplo.json`).
- `dvr_core/` — biblioteca de acesso aos equipamentos. `dvr_tools.py` é a fachada de linha de comando.
- `bot_core/` — o bot, um módulo por seção (cada um só importa dos anteriores).
- `templates/`, `static/` — Jinja2, CSS e hls.js.
- `ferramentas/` — diagnósticos avulsos (retenção, câmera sem vídeo, P/B, mosaico, serial) e o agente
  de configuração: `agente_lote.py` (execução, estado, freio), `agente_plano.py` (regras, sem rede),
  `corrigir_dvr.py` (única parte que grava no DVR) e `agente_agendado.py`.
- `testar/` — testes sem rede e fixtures anonimizadas de respostas de DVRs.
- Raiz — scripts de operação: configurar e ativar DVR, importar configuração, sondador
  multiprotocolo (`sondar_dvr.py`), backup, serviços Windows (`*.ps1`).

## Convenções

1. **Três famílias de protocolo, nunca misturadas:** ISAPI (Hikvision/JFL), RPC2 (Intelbras/Dahua)
   e ONVIF+LAPI (INPEX/Uniview, em `dvr_core/onvif.py`). Marcas e famílias vêm do registro
   `dvr_core/marcas.py` (embutidas + `[marcas.*]` do `hermes.toml`). Teste a família
   (`tipo in SERIE_ISAPI`, `marcas.familia(tipo)`), nunca o nome da marca; URL RTSP sai de
   `marcas.perfil_rtsp(tipo)`, autodetecção de `marcas.por_modelo(modelo)`. Para uma marca
   nova, descubra a família com `sondar_dvr.py`.
2. **Porta HTTP padrão dos DVRs vem do `hermes.toml`** (`dvr.porta_http_padrao`, 80 se não
   houver arquivo). Use `dvr_core.config.PORTA_HTTP_PADRAO`, nunca um número cru. Exceções são por tipo de equipamento
   (`dvr_tools.porta_http_de`) ou pelo campo `http_port` do cadastro (`dvr_tools.porta_http_dvr`),
   nunca por marca.
3. **Scripts PowerShell só com ASCII.** Acentos e caracteres de desenho quebram o parser.
4. **Níveis de acesso:** 0 monitor, 1 operador, 2 admin, 3 superadmin (`app/models.py`).
   Rota nova acessível ao monitor entra em `ROTAS_MONITOR`.
5. **Rotas `/api/*` usam token (`PANEL_API_TOKEN`), não sessão,** e nunca redirecionam.
6. **`.env` é obrigatório:** sem `FLASK_SECRET_KEY` e `PANEL_API_TOKEN` o painel não sobe.
7. **Rotas não leem estado de thread direto:** use `worker_estado.estado("monitor")`.
   Fluxos disparados pela interface sempre chamam `done_cb`, inclusive em erro.
8. **Função pública do `dvr_core` que abre sessão** leva o decorador `@_com_logout`.
9. **Senha de DVR nunca no código.** Fica em `credentials.json` (modelo em
   `credentials.example.json`), lida por `credenciais.valor(...)`.
10. **Escolha de instalação vai no `hermes.toml`, não no código.** Fuso, portas, NTP, horários
    das rotinas e padrões do bot são lidos por `hermes_config.cfg("secao.chave")`; o padrão
    neutro fica em `hermes_config.PADROES` e o modelo comentado em `hermes.example.toml`.
    Os testes usam o perfil `testar/hermes.teste.toml`.
11. **Rotina de fundo nova entra em `app/rotinas.py`** (lista única usada pelo painel e pelo
    worker), e ganha `rotinas.<nome>.ativo`. Módulo opcional novo ganha uma chave em
    `[modulos]`; o template testa `modulos.<nome>` antes de mostrar o item de menu.
12. **Nome de campo na tela vem de `rotulo`:** nos templates use `{{ rotulo.zona }}`,
    `{{ rotulo.cliente }}` etc. (`unidades.rotulos`), nunca o texto fixo; nas planilhas o
    `_sheet_header` já traduz. Senha do admin de equipamento sai de
    `configurar_dvr.senha_admin_para(serial)` (`dvr.senha_admin.estrategia`).

## Testes

```
python testar/test_status.py                      # e os demais testar/test_*.py
python testar/fixtures_dvr.py reproduzir           # respostas gravadas, relógio congelado
python testar/fixtures_dvr.py resultados out.json testar/variacoes_status.py
```

`fixtures_dvr.py gravar` grava fixtures novas a partir de DVRs reais. Anonimize antes de
versionar (veja `CONTRIBUTING.md`).

## Serviços Windows

`configurar_nssm_hermes.ps1` e `configurar_nssm_worker.ps1` registram os serviços com NSSM
(baixe em https://nssm.cc). Comandos úteis em [comandos-nssm.txt](comandos-nssm.txt).
Backup agendado: `agendar_backup_hermes.ps1` (executar como Administrador).
