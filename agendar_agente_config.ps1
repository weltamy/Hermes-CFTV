# agendar_agente_config.ps1
# Execute como Administrador no PowerShell
#
# Registra a tarefa "Hermes - Agente Configuracao": 11h e 15h, todo dia.
# Checa, corrige e reinicia (se preciso) os DVRs que faltam checar e ja voltaram a ficar online.
# ESCREVE NOS DVRs. So roda com agente.ativo = true no hermes.toml.
# Pausar: criar o arquivo instance\agente_lote\PARAR
# Remover: Unregister-ScheduledTask -TaskName 'Hermes - Agente Configuracao'

$PythonExe  = Join-Path (Split-Path (Get-Command python).Source) "pythonw.exe"
$WorkDir    = $PSScriptRoot
$ScriptPath = "$WorkDir\ferramentas\agente_agendado.py"
$Nome       = "Hermes - Agente Configuracao"

if (-not (Test-Path $ScriptPath) -or -not (Test-Path $PythonExe)) {
    Write-Host "ERRO: nao encontrado: $ScriptPath ou $PythonExe" -ForegroundColor Red
    exit 1
}

# O proprio agente nao comeca DVR depois de agente.fim_dvr; o limite de tempo e so para processo travado
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 6) `
    -MultipleInstances  IgnoreNew

$Action = New-ScheduledTaskAction `
    -Execute          $PythonExe `
    -Argument         "`"$ScriptPath`"" `
    -WorkingDirectory $WorkDir

$Triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "11:00"),
    (New-ScheduledTaskTrigger -Daily -At "15:00")
)

try {
    Register-ScheduledTask `
        -TaskName    $Nome `
        -Description "Checa e corrige a configuracao dos DVRs que estavam offline e voltaram. 11h e 15h." `
        -Action      $Action `
        -Trigger     $Triggers `
        -Settings    $Settings `
        -Force -ErrorAction Stop | Out-Null
} catch {
    Write-Host "ERRO ao registrar: $_" -ForegroundColor Red
    exit 1
}
Write-Host "OK - Tarefa registrada: $Nome (11h e 15h)" -ForegroundColor Green
Write-Host "Log: $WorkDir\instance\agente_lote\agendado.log"
