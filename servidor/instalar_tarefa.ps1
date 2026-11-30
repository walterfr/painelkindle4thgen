# Registra o servidor no Agendador de Tarefas: inicia ao fazer logon (precisa da sessão do usuário
# para ler notificações/mídia), sem janela, e reinicia se cair. Rodar uma vez; não precisa de admin.
$dir = $PSScriptRoot
$acao = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\pythonw.exe" -Argument "servidor.py" -WorkingDirectory $dir
$gatilho = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$config = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "Kindle Painel" -Action $acao -Trigger $gatilho -Settings $config `
    -Description "Servidor do painel e-ink do Kindle 4" -Force | Out-Null
Start-ScheduledTask -TaskName "Kindle Painel"
Get-ScheduledTask -TaskName "Kindle Painel" | Select-Object TaskName, State
# Remover: Unregister-ScheduledTask -TaskName "Kindle Painel" -Confirm:$false
