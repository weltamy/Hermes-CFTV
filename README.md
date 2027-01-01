<p align="center"><img src="static/img/hermes-lockup.png" alt="Hermes" width="320"></p>

# Hermes — monitoramento e operação de frotas de DVRs

O Hermes é um painel web para quem mantém dezenas ou milhares de DVRs e NVRs espalhados
por vários locais. Ele não grava vídeo: ele vigia a saúde dos equipamentos que gravam.

Hoje suporta **Hikvision/JFL (ISAPI)**, **Intelbras/Dahua (RPC2)** e **INPEX/Uniview (ONVIF + LAPI)**.

![Monitoramento](docs/preview/monitoramento.png)

| Relatório de disponibilidade | Topologia (croqui) | Mobile |
| --- | --- | --- |
| ![Disponibilidade](docs/preview/relatorio-disponibilidade.png) | ![Topologia](docs/preview/topologia.png) | ![Mobile](docs/preview/mobile.png) |

> As capturas usam um banco de demonstração com dados 100% fictícios (IPs da faixa de
> documentação, clientes e locais inventados). Para gerar o mesmo ambiente:
> `python docs/preview/gerar_demo.py` e depois
> `HERMES_DB_PATH=instance/demo.db HERMES_THREADS=worker python wsgi.py` (usuário e senha `demo`).

## O que ele faz

- **Disponibilidade:** online/offline, ping e porta, a cada 15 minutos.
- **Diagnóstico profundo** a cada 2 horas: erro ou troca de HD, câmeras apagadas ou sem vídeo,
  canal desconfigurado, data/hora errada, gravação de hoje e dos últimos 3 dias, serial e gateway.
- **Retenção:** quantos dias de gravação o HD realmente guarda.
- **Câmera presa em preto e branco** (IR travado): detecção diária por imagem, com
  classificação opcional de ambiente interno/externo por um modelo CLIP em ONNX.
- **Relatórios** de disponibilidade, câmeras, equipamentos e busca por cliente/zona
  (mapa de calor), com exportação para Excel.
- **Conferência de configuração** (`ferramentas/checar_config.py`, só leitura): compara
  DVRs Hikvision/JFL (ISAPI) e Intelbras (RPC2) com um DVR gabarito. Equipamentos que não
  devem ser alterados ficam em `agente_exclusoes.json` (modelo: `agente_exclusoes.example.json`).
- **Agente de configuração** (`ferramentas/agente_lote.py`): checa cada DVR Hikvision/JFL contra
  o gabarito, corrige o que tem regra segura, reinicia quando preciso e confere de novo.
  Vem desligado: ver [Agente de configuração](#agente-de-configuração).
- **Vídeo ao vivo** no navegador (RTSP → HLS via ffmpeg), versão mobile e croquis de topologia.
- **Configuração remota:** usuários, NTP e importação de configuração por modelo.
- **Bot Telegram** para a equipe de campo: mosaico de câmeras, histórico, consultas,
  imagem noturna e mapa da topologia (liberado por usuário no painel).

## Requisitos

- Python 3.13+
- [ffmpeg](https://ffmpeg.org) no PATH (ou em `FFMPEG_BIN`) para vídeo ao vivo e mosaicos
- Para rodar como serviço: Windows com [NSSM](https://nssm.cc), Linux com systemd ou Docker
  (veja abaixo)

## Instalação

```bash
git clone https://github.com/<usuario>/hermes.git
cd hermes
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # Linux/macOS: cp .env.example .env
copy credentials.example.json credentials.json
copy hermes.example.toml hermes.toml
```

Preencha `FLASK_SECRET_KEY` e `PANEL_API_TOKEN` no `.env` (valores longos e aleatórios) e as
senhas padrão da frota no `credentials.json`. No `hermes.toml` ficam as escolhas da sua
instalação: fuso, porta HTTP dos equipamentos, NTP, horários das rotinas e o horário de acesso
inicial do bot, formato do código das unidades, nomes dos campos (zona, bairro, cliente) e a
regra da senha do admin ao configurar um equipamento. Tudo nele é opcional; sem ele valem padrões neutros (porta 80, fuso do servidor).
Depois:

```bash
python wsgi.py
```

Abra `http://localhost:5000`. No primeiro start o banco é criado em `instance/dvrs.db` e um
usuário `admin` recebe uma senha aleatória, mostrada no console. Troque-a em `/painel-usuarios`.

Para o bot, preencha `BOT_TOKEN` e rode `python bot.py`. Para separar as rotinas de fundo do
painel, use `HERMES_THREADS=worker` e rode `python worker.py`.

### Módulos opcionais

Bot Telegram, topologia, versão mobile, consumo do sistema e cada rotina de fundo (monitor,
diagnóstico, serial, retenção, P/B) podem ser desligados no `hermes.toml`, nas seções
`[modulos]` e `[rotinas.<nome>]` (`ativo = false`). Módulo desligado não sobe e some do menu.

`requirements.txt` instala tudo. Para instalar só o necessário: `requirements-base.txt`
(painel e worker) mais os extras `requirements-bot.txt`, `requirements-pb.txt` (classificação
de câmera P/B) e `requirements-ferramentas.txt` (scripts avulsos).

### Marcas de equipamento

Hikvision e JFL (ISAPI), Intelbras (RPC2) e INPEX (ONVIF+LAPI) vêm embutidas. Uma marca nova
que fala um desses protocolos entra no `hermes.toml`, sem mexer no código: diga a família, o
padrão de URL RTSP de uma marca embutida e, se quiser, os prefixos de modelo para
autodetecção (exemplo em `hermes.example.toml`, seção `[marcas.*]`). `sondar_dvr.py` ajuda a
descobrir qual protocolo o equipamento fala. Um protocolo novo ainda pede código em `dvr_core/`.

### Como serviço no Windows

```powershell
.\configurar_nssm_hermes.ps1        # Hermes-Painel e Hermes-Bot
.\configurar_nssm_worker.ps1        # Hermes-Worker (opcional)
.\agendar_backup_hermes.ps1         # backup diário (como Administrador)
```

### Como serviço no Linux (systemd)

```bash
sudo cp deploy/systemd/hermes-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hermes-painel hermes-worker   # e hermes-bot, se usar o bot
```

Os arquivos assumem o Hermes em `/opt/hermes`, com o ambiente virtual em `.venv` e o usuário
`hermes`; ajuste `User` e `WorkingDirectory` se for diferente. Use `HERMES_THREADS=worker` no `.env`.

### Do Windows para uma VM Linux

[docs/VM_LINUX.md](docs/VM_LINUX.md) mostra como criar a VM no Hyper-V e enviar código, banco,
imagens e configuração com um comando (`deploy/windows/deploy_vm.ps1`). Dá para testar a VM com o
Hermes do Windows ainda no ar.

### Docker (Linux)

```bash
mkdir -p instance logs storage
docker compose up -d --build                # painel + worker
docker compose --profile bot up -d          # + bot Telegram
```

Antes, crie `.env`, `credentials.json` e `hermes.toml` a partir dos modelos. Os containers usam
a rede do servidor (`network_mode: host`) para alcançar os DVRs da rede local. Os dados ficam
nas pastas `instance/`, `logs/` e `storage/` do servidor; `HERMES_UID`/`HERMES_GID` no `.env`
definem o dono delas.

### Agente de configuração

O agente **escreve nos DVRs** (configura e reinicia), por isso vem desligado. Para usar:

1. No `hermes.toml`, preencha `[agente]`: `gabarito` (código do DVR modelo) e os valores gravados
   (idioma, data e fonte do OSD). O fuso do menu vem de `dvr.fuso_windows` e o NTP de `[dvr]`.
2. Copie `agente_exclusoes.example.json` para `agente_exclusoes.json` e liste os DVRs que ele não
   pode alterar. Sem esse arquivo o agente não roda.
3. Guarde a configuração do gabarito com `python ferramentas/checar_config.py <gabarito> <outro DVR>`.
4. Rode `python ferramentas/agente_lote.py --simular` e confira o plano. Só então use `ativo = true`.

Para agendar: `agendar_agente_config.ps1` (Windows, 11h e 15h) ou cron/timer no Linux chamando
`python ferramentas/agente_agendado.py`. Ele só trabalha no horário de `[agente]`, reinicia cada
aparelho uma vez e para sozinho depois de falhas repetidas, avisando os administradores do bot no
Telegram. Depois de conferir a causa: `agente_lote.py --liberar-freio`. Pausa a qualquer momento:
criar o arquivo `instance/agente_lote/PARAR`.

## Testes

Os testes não precisam de rede nem de DVR: usam respostas gravadas e anonimizadas.

```bash
python testar/test_status.py        # e os demais testar/test_*.py
python testar/fixtures_dvr.py reproduzir
```

## Estrutura

```
app/          painel Flask (blueprints, rotinas de fundo, relatórios, stream)
dvr_core/     acesso aos equipamentos: ISAPI, RPC2, ONVIF+LAPI
bot_core/     bot Telegram
templates/    páginas Jinja2          static/   CSS, imagens, hls.js
ferramentas/  diagnósticos avulsos    testar/   testes e fixtures
deploy/       systemd e deploy para VM Linux
docs/         arquitetura e operação
```

Detalhes e convenções em [docs/ARQUITETURA.md](docs/ARQUITETURA.md).

## Segurança

O painel foi feito para rede interna. Veja [SECURITY.md](SECURITY.md) antes de implantar e
para relatar vulnerabilidades.

## Contribuindo

Veja [CONTRIBUTING.md](CONTRIBUTING.md).

## Licença

[MIT](LICENSE). Componentes de terceiros em [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Hikvision, Intelbras, Dahua, JFL, INPEX e Uniview são marcas de seus donos; este projeto não
é afiliado a eles.
