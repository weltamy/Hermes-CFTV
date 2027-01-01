# Hermes numa máquina virtual Linux

Passo a passo para rodar o Hermes numa VM Ubuntu dentro de um PC com Windows e enviar o
código e os dados do Windows para ela. A parte da VM serve também para um servidor Linux físico.

O deploy tem dois modos:

| Modo | Painel | Rotinas (worker) | Bot Telegram | Backup diário | Agente de configuração |
| --- | --- | --- | --- | --- | --- |
| **teste** (padrão) | sim | sim | só com um token próprio da VM | não | não |
| **produção** (`-Producao`) | sim | sim | sim | sim | só com `agente.ativo = true` |

No modo teste o Hermes antigo continua no ar. O `BOT_TOKEN` dele não vai para a VM, porque o
Telegram não aceita dois bots com o mesmo token. As rotinas da VM consultam os mesmos DVRs, então
a carga de consultas dobra enquanto os dois rodam.

## 1. Criar a VM (Hyper-V)

Precisa do Windows Pro, Enterprise ou Education e da virtualização ligada na BIOS. No Windows Home,
use o VirtualBox com a rede em modo **bridge** e siga do passo 2.

No PowerShell **como Administrador**:

```powershell
Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V -All   # reinicie o PC depois
```

Baixe a ISO do [Ubuntu Server 26.04 LTS](https://ubuntu.com/download/server). Depois de reiniciar,
ajuste os caminhos e rode, também como Administrador:

```powershell
Get-NetAdapter -Physical                     # veja o nome da placa de rede com cabo
$Iso   = "C:\ISO\ubuntu-26.04-live-server-amd64.iso"
$Pasta = "C:\VMs"

# A VM entra na rede como um computador a mais e alcança os DVRs.
# A rede do PC cai por alguns segundos neste comando.
New-VMSwitch -Name "Rede-Local" -NetAdapterName "Ethernet" -AllowManagementOS $true

New-VM -Name "Hermes" -Generation 2 -MemoryStartupBytes 2GB -SwitchName "Rede-Local" `
       -Path $Pasta -NewVHDPath "$Pasta\Hermes\Hermes.vhdx" -NewVHDSizeBytes 50GB
Set-VMProcessor -VMName "Hermes" -Count 4
Set-VMMemory    -VMName "Hermes" -DynamicMemoryEnabled $false
Set-VMFirmware  -VMName "Hermes" -SecureBootTemplate MicrosoftUEFICertificateAuthority
Add-VMDvdDrive  -VMName "Hermes" -Path $Iso
Set-VMFirmware  -VMName "Hermes" -FirstBootDevice (Get-VMDvdDrive -VMName "Hermes")
# Liga junto com o Windows e desliga direito quando ele desliga.
Set-VM -Name "Hermes" -AutomaticStartAction Start -AutomaticStopAction ShutDown
Start-VM "Hermes"
vmconnect localhost "Hermes"
```

Com 4 processadores virtuais, 2 GB de RAM e 50 GB de disco dá para testar: numa VM com dados fictícios,
sistema, painel e worker usaram 0,6 GB de RAM e 3,1 GB de disco. Vídeo ao vivo e a checagem de câmera
P/B gastam mais. Escolha um disco com os 50 GB livres, porque o arquivo da VM cresce com o uso.

Na instalação do Ubuntu:

- **Rede:** ponha um IP fixo livre da mesma rede do PC (*Edit IPv4 > Manual*).
- **SSH:** marque **Install OpenSSH server**.
- Anote o usuário criado; ele aparece abaixo como `usuario`. Não use o nome `hermes`, que é do serviço.

No fim, antes de reiniciar a VM: `Set-VMDvdDrive -VMName "Hermes" -Path $null`.

## 2. Primeiro deploy

No Windows, na pasta do repositório. Precisa de git, Python e do cliente SSH do Windows.

**Com a pasta do Hermes em mãos** (leva banco, imagens, `.env`, `credentials.json` e `hermes.toml`):

```powershell
.\deploy\windows\deploy_vm.ps1 -Vm usuario@IP-DA-VM -Dados C:\caminho\do\hermes
```

**Só com o ZIP do backup:** ele não traz `.env`, `credentials.json` nem imagens. Copie os dois
arquivos do Hermes antigo para uma pasta, junto com o `hermes.toml` se quiser trocá-lo:

```powershell
.\deploy\windows\deploy_vm.ps1 -Vm usuario@IP-DA-VM -Dados C:\backup\hermes_backup_AAAAMMDD_HHMM.zip -Config C:\segredos
```

Se o PowerShell bloquear o script, rode antes `Set-ExecutionPolicy -Scope Process Bypass`.

O script pede a senha da VM a cada conexão. O primeiro deploy baixa o ffmpeg e as bibliotecas, então
demora mais. No fim ele mostra o endereço do painel; entre com o usuário e a senha de sempre.

O deploy nunca altera a pasta de origem. De `instance/` vão só os itens conhecidos; o resto aparece
na tela como "ficou de fora".

### A chave do `.env` precisa ser a do Hermes antigo

As senhas dos DVRs estão cifradas no banco com a `FLASK_SECRET_KEY`. Se a chave não for a mesma, o
painel abre e mostra os cadastros, mas o worker fica **desligado**: com as senhas ilegíveis, ele
tentaria senhas erradas na frota e poderia bloquear o usuário nos equipamentos.

## 3. Conferir

```bash
systemctl status hermes-painel hermes-worker
sudo tail -f /opt/hermes/logs/worker.log
```

No painel, compare o total de online e offline com o Hermes antigo depois da primeira rodada do
monitor. Se quase tudo aparecer offline, teste da VM: `ping IP-DE-UM-DVR`. Sem resposta, o problema
é a rede da VM (bridge, IP ou máscara), não o Hermes.

Para testar o bot, crie outro no @BotFather, ponha o token em `BOT_TOKEN` no `/opt/hermes/.env` da VM
(`sudo nano`) e rode `sudo systemctl enable --now hermes-bot`. Os próximos deploys mantêm esse token.

## 4. Atualizar

Só o código, sem mexer nos dados da VM:

```powershell
git pull
.\deploy\windows\deploy_vm.ps1 -Vm usuario@IP-DA-VM
```

Com `-Dados`, o banco da VM é **substituído** pelo do Windows. O anterior fica em
`/opt/hermes/instance/dvrs.db.anterior`.

## 5. Virar para produção

1. Pare o Hermes antigo, incluindo as tarefas agendadas:
   `Stop-Service Hermes-Bot, Hermes-Worker, Hermes-Painel`, e mude os serviços para início manual.
2. Leve os dados atuais: `.\deploy\windows\deploy_vm.ps1 -Vm usuario@IP-DA-VM -Dados C:\caminho\do\hermes -Producao`
3. Troque o endereço do painel nos atalhos e avise a equipe.

Para voltar atrás, pare a VM e inicie os serviços do Windows. O que foi registrado só na VM não volta.

O backup roda às 07:00 e às 16:30 e grava em `/var/backups/hermes`, **dentro da VM**. Se o disco do
PC falhar, os dois se perdem: copie essa pasta para outro lugar. Para mudar o destino, use
`sudo systemctl edit hermes-backup-completo` (e `-incremental`) e troque `HERMES_BACKUP_DIRS`.

O agente de configuração, que corrige e reinicia DVRs, roda às 11:00 e às 15:00. O deploy só o liga
se o `hermes.toml` tiver `agente.ativo = true`; depois de mudar isso, rode o deploy de novo.

A tarefa da planilha de offline do Windows não é criada na VM.
