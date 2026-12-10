# agendar_agente_planilha.ps1
# Execute como Administrador no PowerShell
#
# Registra a tarefa "Hermes - Agente Planilha Offline":
#   roda agente_planilha_offline.py todo dia as 07h30 e 15h00.

$PythonExe  = (Get-Command python).Source
$ScriptPath = "$PSScriptRoot\agente_planilha_offline.py"
$WorkDir    = $PSScriptRoot
$Nome       = "Hermes - Agente Planilha Offline"

if (-not (Test-Path $ScriptPath)) {
    Write-Host "ERRO: Script nao encontrado em $ScriptPath" -ForegroundColor Red
    exit 1
}

if (Get-ScheduledTask -TaskName $Nome -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $Nome -Confirm:$false
    Write-Host "Tarefa anterior removida." -ForegroundColor Yellow
}

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -MultipleInstances  IgnoreNew

$Action = New-ScheduledTaskAction `
    -Execute          $PythonExe `
    -Argument         "`"$ScriptPath`"" `
    -WorkingDirectory $WorkDir

$Triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "07:30"),
    (New-ScheduledTaskTrigger -Daily -At "15:00")
)

Register-ScheduledTask `
    -TaskName    $Nome `
    -Description "Atualiza a planilha de DVRs offline no Google Sheets. 07h30 e 15h00." `
    -Action      $Action `
    -Trigger     $Triggers `
    -Settings    $Settings `
    -User        $env:USERNAME `
    -RunLevel    Highest | Out-Null

Write-Host "Tarefa '$Nome' registrada: 07h30 e 15h00." -ForegroundColor Green
Write-Host "Log: $WorkDir\agente_planilha.log"
