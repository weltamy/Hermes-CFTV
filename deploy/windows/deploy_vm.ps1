# deploy_vm.ps1 -- envia o Hermes deste Windows para a VM Linux.
#
#   .\deploy\windows\deploy_vm.ps1 -Vm usuario@IP                      # so o codigo (atualizacao)
#   .\deploy\windows\deploy_vm.ps1 -Vm usuario@IP -Dados D:\hermes     # codigo + dados da pasta do Hermes
#   .\deploy\windows\deploy_vm.ps1 -Vm usuario@IP -Dados backup.zip -Config D:\segredos
#
# -Vm       usuario com sudo na VM
# -Dados    pasta do Hermes ou ZIP do backup_hermes.py. SUBSTITUI o banco que estiver na VM.
# -Config   pasta com .env, credentials.json e/ou hermes.toml (o ZIP do backup nao tem os dois primeiros)
# -Codigo   pasta git de onde sai o codigo (padrao: este repositorio). Vai o ultimo commit.
# -Producao liga bot e backup na VM. Use so depois de parar o Hermes antigo.
#
# Pede a senha da VM a cada conexao; com chave SSH nao pede. Nada e alterado
# neste computador. Passo a passo: docs/VM_LINUX.md
param(
    [Parameter(Mandatory = $true)][string]$Vm,
    [string]$Dados,
    [string]$Config,
    [string]$Codigo,
    [int]$Porta = 22,
    [switch]$Producao
)
$ErrorActionPreference = "Stop"
$Repo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if (-not $Codigo) { $Codigo = $Repo }

function Conferir($Oque) {
    if ($LASTEXITCODE -ne 0) { throw "$Oque falhou (codigo $LASTEXITCODE)." }
}
foreach ($cmd in "git", "ssh", "scp", "tar") {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { throw "Nao achei o comando $cmd." }
}
foreach ($p in $Dados, $Config) {
    if ($p -and -not (Test-Path -LiteralPath $p)) { throw "Nao achei $p" }
}
if ($Producao) {
    Write-Host "Modo PRODUCAO: o bot e as rotinas vao rodar na VM." -ForegroundColor Yellow
    if ((Read-Host "O Hermes antigo ja esta parado? Digite SIM") -ne "SIM") { return }
}

$Tmp = Join-Path ([IO.Path]::GetTempPath()) ("hermes_deploy_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $Tmp | Out-Null
try {
    Write-Host "== Codigo: $Codigo" -ForegroundColor Cyan
    if (git -C $Codigo status --porcelain --untracked-files=no) {
        Write-Host "  Ha alteracoes sem commit: elas NAO vao para a VM." -ForegroundColor Yellow
    }
    # autocrlf desligado: script de Linux com fim de linha do Windows nao roda.
    git -C $Codigo -c core.autocrlf=false archive --format=tar -o (Join-Path $Tmp "codigo.tar") HEAD
    Conferir "git archive"
    git -C $Repo -c core.autocrlf=false archive --format=tar -o (Join-Path $Tmp "deploy.tar") HEAD deploy
    Conferir "git archive (deploy)"
    $Arquivos = @("codigo.tar", "deploy.tar")
    $Opcoes = "--codigo codigo.tar"

    if ($Dados) {
        Write-Host "== Dados: $Dados" -ForegroundColor Cyan
        $Py = @("-I", (Join-Path $Repo "deploy/vm/dados.py"), "criar", "--origem", $Dados,
                "--saida", (Join-Path $Tmp "dados.tar"))
        if ($Config) { $Py += @("--config", $Config) }
        python @Py
        Conferir "Copia dos dados"
        $Arquivos += "dados.tar"
        $Opcoes += " --dados dados.tar"
    }
    if ($Producao) { $Opcoes += " --modo producao" }

    Write-Host "== Enviando para $Vm" -ForegroundColor Cyan
    # Pasta so do usuario (o pacote de dados tem senhas) e so deste deploy. Sobras de um
    # deploy interrompido ha mais de uma hora sao apagadas.
    $Remota = ".hermes-deploy-" + (Get-Date -Format "yyyyMMddHHmmss")
    ssh -p $Porta $Vm "find . -maxdepth 1 -name '.hermes-deploy-*' -mmin +60 -exec rm -rf {} + ; mkdir -m 700 $Remota"
    Conferir "Conexao com a VM"
    # Caminho relativo: o scp le "C:" como nome de servidor.
    Push-Location $Tmp
    try { scp -q -P $Porta @Arquivos "${Vm}:$Remota/" } finally { Pop-Location }
    Conferir "Envio"

    Write-Host "== Instalando na VM" -ForegroundColor Cyan
    ssh -t -p $Porta $Vm "cd $Remota && tar -xf deploy.tar && sudo bash deploy/vm/implantar.sh $Opcoes; r=`$?; rm -rf ~/$Remota; exit `$r"
    Conferir "Instalacao na VM"
    Write-Host "Deploy concluido." -ForegroundColor Green
}
finally {
    Remove-Item -Recurse -Force -LiteralPath $Tmp
}
