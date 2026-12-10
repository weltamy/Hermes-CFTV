# configurar_nssm_worker.ps1  -- Fase 4: servico Hermes-Worker
# Execute como Administrador no PowerShell, na pasta cftv_app.
#
#   .\configurar_nssm_worker.ps1            instala o servico (PARADO) e nao muda nada
#   .\configurar_nssm_worker.ps1 -Ativar    HERMES_THREADS=worker no .env, reinicia o
#                                           Hermes-Painel e inicia o Hermes-Worker
#   .\configurar_nssm_worker.ps1 -Reverter  HERMES_THREADS=painel no .env, para o
#                                           Hermes-Worker e reinicia o Hermes-Painel
#
# ASCII puro (CLAUDE.md regra 2).

param([switch]$Ativar, [switch]$Reverter)

$BaseDir   = $PSScriptRoot
$Script    = "$BaseDir\worker.py"
$EnvFile   = "$BaseDir\.env"
$LogDir    = "$BaseDir\logs"
$Nome      = "Hermes-Worker"
$NssmPath  = "C:\nssm\nssm.exe"
if (-not (Test-Path $NssmPath)) { $NssmPath = "$BaseDir\nssm.exe" }
if (-not (Test-Path $NssmPath)) { Write-Host "ERRO: nssm.exe nao encontrado" -ForegroundColor Red; exit 1 }

function Definir-Modo([string]$valor) {
    $linhas = @()
    if (Test-Path $EnvFile) { $linhas = Get-Content $EnvFile -Encoding UTF8 }
    $achou = $false
    $novas = foreach ($l in $linhas) {
        if ($l -match '^\s*HERMES_THREADS\s*=') { $achou = $true; "HERMES_THREADS=$valor" } else { $l }
    }
    if (-not $achou) { $novas = @($novas) + "HERMES_THREADS=$valor" }
    Copy-Item $EnvFile "$EnvFile.bak-modo" -Force
    # UTF-8 SEM BOM: com BOM a 1a chave do .env vira "\ufeffCHAVE" e o painel nao sobe
    [System.IO.File]::WriteAllLines($EnvFile, [string[]]$novas, (New-Object System.Text.UTF8Encoding $false))
    Write-Host "  .env: HERMES_THREADS=$valor  (copia anterior: .env.bak-modo)" -ForegroundColor Cyan
}

if ($Reverter) {
    Write-Host "Revertendo para o modo antigo (rotinas dentro do painel)..." -ForegroundColor Yellow
    & $NssmPath stop $Nome confirm 2>$null
    Definir-Modo "painel"
    Restart-Service "Hermes-Painel"
    Start-Sleep -Seconds 3
    Get-Service "Hermes-Painel", $Nome -ErrorAction SilentlyContinue | Format-Table Name, Status
    exit 0
}

# -- Python ---------------------------------------------------------------------
$PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $PythonExe) {
    $PythonExe = @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
                   "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
                   "C:\Python313\python.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $PythonExe) { Write-Host "ERRO: Python nao encontrado" -ForegroundColor Red; exit 1 }
if (-not (Test-Path $Script)) { Write-Host "ERRO: $Script nao encontrado" -ForegroundColor Red; exit 1 }
Write-Host "Python: $PythonExe" -ForegroundColor Cyan

# -- Instalar / reconfigurar o servico -------------------------------------------
$existente = Get-Service -Name $Nome -ErrorAction SilentlyContinue
if ($existente) {
    Write-Host "Servico $Nome ja existe: parando e reconfigurando..."
    & $NssmPath stop   $Nome confirm 2>$null
    & $NssmPath remove $Nome confirm 2>$null
    Start-Sleep -Seconds 2
}
& $NssmPath install $Nome $PythonExe $Script
if ($LASTEXITCODE -ne 0) { Write-Host "ERRO ao instalar $Nome" -ForegroundColor Red; exit 1 }
& $NssmPath set $Nome AppDirectory      $BaseDir
& $NssmPath set $Nome Description       "Hermes CFTV - rotinas de fundo (monitor, diagnostico, serial, retencao)"
& $NssmPath set $Nome Start             SERVICE_AUTO_START
& $NssmPath set $Nome AppStdout         "$LogDir\worker_stdout.log"
& $NssmPath set $Nome AppStderr         "$LogDir\worker_stderr.log"
& $NssmPath set $Nome AppStdoutCreationDisposition 4
& $NssmPath set $Nome AppStderrCreationDisposition 4
& $NssmPath set $Nome AppRotateFiles    1
& $NssmPath set $Nome AppRotateBytes    10485760
& $NssmPath set $Nome AppRotateOnline   1
& $NssmPath set $Nome AppRestartDelay   5000
& $NssmPath set $Nome AppThrottle       10000
& $NssmPath set $Nome AppStopMethodConsole 15000     # Ctrl+C e ate 15 s para sair
$FullPath = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
& $NssmPath set $Nome AppEnvironmentExtra "PATH=$FullPath"
Write-Host "$Nome instalado (parado)." -ForegroundColor Green

if (-not $Ativar) {
    Write-Host ""
    Write-Host "Nada mudou na producao. Para ativar o worker:" -ForegroundColor White
    Write-Host "  .\configurar_nssm_worker.ps1 -Ativar"
    exit 0
}

# -- Ativar: painel para de rodar as rotinas, worker assume -----------------------
Write-Host ""
Write-Host "Ativando o modo worker..." -ForegroundColor Yellow
Definir-Modo "worker"
Restart-Service "Hermes-Painel"
Start-Sleep -Seconds 5
& $NssmPath start $Nome
Start-Sleep -Seconds 10
Get-Service "Hermes-Painel", $Nome | Format-Table Name, Status
Write-Host "Conferir:" -ForegroundColor White
Write-Host "  Get-Content '$LogDir\worker.log' -Tail 20"
Write-Host "  (Invoke-WebRequest http://127.0.0.1:5000/api/health -UseBasicParsing).Content"
Write-Host "Voltar atras: .\configurar_nssm_worker.ps1 -Reverter"
