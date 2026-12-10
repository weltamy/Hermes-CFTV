# configurar_nssm_hermes.ps1
# Execute como Administrador no PowerShell
#
# Configura dois servicos Windows via NSSM:
#   Hermes-Painel  -- wsgi.py  (Flask + Waitress, porta 5000)
#   Hermes-Bot     -- bot.py   (Telegram bot)
#
# Requer: NSSM instalado ou baixado automaticamente por este script

# ── Configuracao ──────────────────────────────────────────────────────────────
$BaseDir    = $PSScriptRoot
$WsgiScript = "$BaseDir\wsgi.py"
$BotScript  = "$BaseDir\bot.py"
$LogDir     = "$BaseDir\logs"
$NssmPath   = "C:\nssm\nssm.exe"

# ── Detectar Python ───────────────────────────────────────────────────────────
$PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $PythonExe) {
    $candidatos = @(
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "C:\Python313\python.exe",
        "C:\Python312\python.exe"
    )
    $PythonExe = $candidatos | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $PythonExe) {
    Write-Host "ERRO: Python nao encontrado. Verifique a instalacao." -ForegroundColor Red
    exit 1
}
Write-Host "Python: $PythonExe" -ForegroundColor Cyan

# ── Verificar arquivos do projeto ─────────────────────────────────────────────
foreach ($f in @($WsgiScript, $BotScript)) {
    if (-not (Test-Path $f)) {
        Write-Host "ERRO: Arquivo nao encontrado: $f" -ForegroundColor Red
        exit 1
    }
}

# ── Criar pasta de logs ───────────────────────────────────────────────────────
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
    Write-Host "Pasta de logs criada: $LogDir" -ForegroundColor Green
}

# ── Instalar NSSM se nao existir ──────────────────────────────────────────────
if (-not (Test-Path $NssmPath)) {
    Write-Host "NSSM nao encontrado em $NssmPath. Baixando..." -ForegroundColor Yellow

    $NssmZip = "$env:TEMP\nssm.zip"
    $NssmDir = "C:\nssm"

    try {
        Invoke-WebRequest `
            -Uri     "https://nssm.cc/release/nssm-2.24.zip" `
            -OutFile $NssmZip `
            -UseBasicParsing

        Expand-Archive -Path $NssmZip -DestinationPath "$env:TEMP\nssm_extract" -Force

        # Detectar arquitetura e copiar binario correto
        $arch = if ([Environment]::Is64BitOperatingSystem) { "win64" } else { "win32" }
        $NssmBin = Get-ChildItem "$env:TEMP\nssm_extract" -Filter "nssm.exe" -Recurse |
                   Where-Object { $_.FullName -like "*$arch*" } |
                   Select-Object -First 1

        if (-not $NssmBin) {
            $NssmBin = Get-ChildItem "$env:TEMP\nssm_extract" -Filter "nssm.exe" -Recurse |
                       Select-Object -First 1
        }

        New-Item -ItemType Directory -Path $NssmDir -Force | Out-Null
        Copy-Item $NssmBin.FullName -Destination $NssmPath -Force

        # Adicionar C:\nssm ao PATH do sistema
        $SysPath = [Environment]::GetEnvironmentVariable("Path", "Machine")
        if ($SysPath -notlike "*C:\nssm*") {
            [Environment]::SetEnvironmentVariable("Path", "$SysPath;C:\nssm", "Machine")
        }

        Write-Host "NSSM instalado em $NssmPath" -ForegroundColor Green
        Remove-Item "$env:TEMP\nssm_extract" -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item $NssmZip -Force -ErrorAction SilentlyContinue

    } catch {
        Write-Host "Falha ao baixar NSSM automaticamente." -ForegroundColor Red
        Write-Host "Baixe manualmente em https://nssm.cc/download" -ForegroundColor Yellow
        Write-Host "Extraia nssm.exe para C:\nssm\nssm.exe e execute este script novamente."
        exit 1
    }
}

Write-Host "NSSM: $NssmPath" -ForegroundColor Cyan

# ── Funcao auxiliar: configurar um servico ────────────────────────────────────
function Configurar-Servico {
    param(
        [string]$Nome,
        [string]$Script,
        [string]$LogStdout,
        [string]$LogStderr,
        [string]$Descricao
    )

    Write-Host ""
    Write-Host "Configurando $Nome..." -ForegroundColor Yellow

    # Parar e remover se ja existir
    $existente = Get-Service -Name $Nome -ErrorAction SilentlyContinue
    if ($existente) {
        Write-Host "  Servico ja existe. Parando e reconfigurando..."
        & $NssmPath stop   $Nome confirm 2>$null
        & $NssmPath remove $Nome confirm 2>$null
        Start-Sleep -Seconds 2
    }

    # Instalar
    & $NssmPath install $Nome $PythonExe $Script
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  ERRO ao instalar $Nome" -ForegroundColor Red
        return $false
    }

    # Configuracoes do servico
    & $NssmPath set $Nome AppDirectory      $BaseDir
    & $NssmPath set $Nome Description       $Descricao
    & $NssmPath set $Nome Start             SERVICE_AUTO_START
    & $NssmPath set $Nome AppStdout         $LogStdout
    & $NssmPath set $Nome AppStderr         $LogStderr
    & $NssmPath set $Nome AppStdoutCreationDisposition 4   # append
    & $NssmPath set $Nome AppStderrCreationDisposition 4   # append
    & $NssmPath set $Nome AppRotateFiles    1               # rotacao de logs
    & $NssmPath set $Nome AppRotateBytes    10485760        # 10 MB por arquivo
    & $NssmPath set $Nome AppRotateOnline   1
    & $NssmPath set $Nome AppRestartDelay   5000            # reiniciar apos 5s em falha
    & $NssmPath set $Nome AppThrottle       10000           # throttle de reinicio

    # Herdar PATH do usuario (importante para Python/ffmpeg no PATH do usuario)
    $UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $SysPath  = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $FullPath = "$SysPath;$UserPath"
    & $NssmPath set $Nome AppEnvironmentExtra "PATH=$FullPath"

    Write-Host "  $Nome configurado." -ForegroundColor Green
    return $true
}

# ── Configurar Hermes-Painel ──────────────────────────────────────────────────
$ok1 = Configurar-Servico `
    -Nome       "Hermes-Painel" `
    -Script     $WsgiScript `
    -LogStdout  "$LogDir\painel_stdout.log" `
    -LogStderr  "$LogDir\painel_stderr.log" `
    -Descricao  "Hermes CFTV - Painel Web (Flask + Waitress porta 5000)"

# ── Configurar Hermes-Bot ─────────────────────────────────────────────────────
$ok2 = Configurar-Servico `
    -Nome       "Hermes-Bot" `
    -Script     $BotScript `
    -LogStdout  "$LogDir\bot_stdout.log" `
    -LogStderr  "$LogDir\bot_stderr.log" `
    -Descricao  "Hermes CFTV - Bot Telegram"

# ── Iniciar servicos ──────────────────────────────────────────────────────────
Write-Host ""
Write-Host "Iniciando servicos..." -ForegroundColor Yellow

if ($ok1) {
    & $NssmPath start "Hermes-Painel"
    Start-Sleep -Seconds 3
    $s1 = Get-Service "Hermes-Painel" -ErrorAction SilentlyContinue
    $cor = if ($s1.Status -eq "Running") { "Green" } else { "Red" }
    Write-Host "  Hermes-Painel: $($s1.Status)" -ForegroundColor $cor
}

if ($ok2) {
    & $NssmPath start "Hermes-Bot"
    Start-Sleep -Seconds 3
    $s2 = Get-Service "Hermes-Bot" -ErrorAction SilentlyContinue
    $cor = if ($s2.Status -eq "Running") { "Green" } else { "Red" }
    Write-Host "  Hermes-Bot:    $($s2.Status)" -ForegroundColor $cor
}

# ── Resumo ────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "=" * 60 -ForegroundColor Cyan
Write-Host "Configuracao concluida!" -ForegroundColor Cyan
Write-Host ""
Write-Host "Comandos uteis:" -ForegroundColor White
Write-Host "  Ver status       : Get-Service Hermes-Painel, Hermes-Bot"
Write-Host "  Iniciar painel   : Start-Service Hermes-Painel"
Write-Host "  Parar painel     : Stop-Service Hermes-Painel"
Write-Host "  Reiniciar painel : Restart-Service Hermes-Painel"
Write-Host "  Iniciar bot      : Start-Service Hermes-Bot"
Write-Host "  Parar bot        : Stop-Service Hermes-Bot"
Write-Host "  Ver logs painel  : Get-Content '$LogDir\painel_stderr.log' -Tail 50"
Write-Host "  Ver logs bot     : Get-Content '$LogDir\bot_stderr.log' -Tail 50"
Write-Host ""
Write-Host "Configurar via GUI: nssm edit Hermes-Painel" -ForegroundColor Yellow
Write-Host "=" * 60 -ForegroundColor Cyan
