# agendar_backup_hermes.ps1
# Execute como Administrador no PowerShell
#
# Registra DUAS tarefas separadas:
#   1. Hermes - Backup Completo    : banco + codigo + imagens FULL mensal
#                                    Gatilhos: 07h00 diario + ao fazer logon (delay 5 min);
#                                    roda 1x por dia (o backup_hermes.py ignora a 2a)
#   2. Hermes - Backup Incremental : banco + codigo + imagens INCR (so novas)
#                                    Gatilho: 16h30 diario

$PythonExe  = (Get-Command python).Source
$ScriptPath = "$PSScriptRoot\backup_hermes.py"
$WorkDir    = $PSScriptRoot

if (-not (Test-Path $ScriptPath)) {
    Write-Host "ERRO: Script nao encontrado em $ScriptPath" -ForegroundColor Red
    exit 1
}

# Remove tarefa antiga (migracao da versao anterior)
$TarefaAntiga = "Hermes - Backup Automatico"
if (Get-ScheduledTask -TaskName $TarefaAntiga -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TarefaAntiga -Confirm:$false
    Write-Host "Tarefa antiga '$TarefaAntiga' removida." -ForegroundColor Yellow
}

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -MultipleInstances  IgnoreNew

# === TAREFA 1 - Backup Completo (07h00 + boot) ================================

$NomeCompleto = "Hermes - Backup Completo"
$DescCompleto = "Backup banco + codigo + imagens FULL mensal. Gatilhos: 07h00 diario e ao fazer logon (1x por dia)."

$ActionCompleto = New-ScheduledTaskAction `
    -Execute          $PythonExe `
    -Argument         "`"$ScriptPath`" --modo completo" `
    -WorkingDirectory $WorkDir

$TriggerDiario07 = New-ScheduledTaskTrigger -Daily -At "07:00"

# A tarefa roda na sessao do usuario (logon interativo): as 07h00 com o PC ligado mas
# sem ninguem logado, o Agendador NAO inicia (evento 332) -- em nov/2026 o completo so
# rodou 3 vezes. Por isso o gatilho de logon (substitui o "ao ligar o PC", que caia no
# mesmo problema): entrou no Windows depois das 07h00 -> backup 5 min depois.
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$TriggerLogon.Delay = "PT5M"

Register-ScheduledTask `
    -TaskName    $NomeCompleto `
    -Description $DescCompleto `
    -Action      $ActionCompleto `
    -Trigger     @($TriggerDiario07, $TriggerLogon) `
    -Settings    $Settings `
    -RunLevel    Highest `
    -Force | Out-Null

if ($?) {
    Write-Host "OK - Tarefa registrada: $NomeCompleto" -ForegroundColor Green
    Write-Host "     Gatilhos: 07h00 diario + ao fazer logon (apos 5 min), 1x por dia"
} else {
    Write-Host "ERRO ao registrar '$NomeCompleto'." -ForegroundColor Red
}

# === TAREFA 2 - Backup Incremental (16h30 diario) =============================

$NomeIncr = "Hermes - Backup Incremental"
$DescIncr = "Backup banco + codigo + imagens INCR (novas desde ultimo backup). Gatilho: 16h30 diario."

$ActionIncr = New-ScheduledTaskAction `
    -Execute          $PythonExe `
    -Argument         "`"$ScriptPath`" --modo incremental" `
    -WorkingDirectory $WorkDir

$TriggerDiario1630 = New-ScheduledTaskTrigger -Daily -At "16:30"

Register-ScheduledTask `
    -TaskName    $NomeIncr `
    -Description $DescIncr `
    -Action      $ActionIncr `
    -Trigger     @($TriggerDiario1630) `
    -Settings    $Settings `
    -RunLevel    Highest `
    -Force | Out-Null

if ($?) {
    Write-Host "OK - Tarefa registrada: $NomeIncr" -ForegroundColor Green
    Write-Host "     Gatilho: 16h30 diario"
} else {
    Write-Host "ERRO ao registrar '$NomeIncr'." -ForegroundColor Red
}

# === Resumo ===================================================================

Write-Host ""
Write-Host "Para testar agora:" -ForegroundColor Cyan
Write-Host "  Start-ScheduledTask -TaskName '$NomeCompleto'"
Write-Host "  Start-ScheduledTask -TaskName '$NomeIncr'"
Write-Host ""
Write-Host "Para verificar resultado:" -ForegroundColor Cyan
Write-Host "  Get-ScheduledTaskInfo -TaskName '$NomeCompleto' | Select LastRunTime, LastTaskResult"
Write-Host "  Get-ScheduledTaskInfo -TaskName '$NomeIncr'     | Select LastRunTime, LastTaskResult"
Write-Host "  (LastTaskResult = 0 = sucesso)"
Write-Host ""
Write-Host "Log do backup: $WorkDir\backup_hermes.log" -ForegroundColor Cyan
