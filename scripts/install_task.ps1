<#
 Registers a Windows Task Scheduler task that starts Ai Bot when YOU sign in (MT5 needs your desktop session).
 Runs with no time limit, restarts after a crash, and ignores a second start (the app has a single-instance guard).
 Usage:  powershell -ExecutionPolicy Bypass -File .\scripts\install_task.ps1 [-AutoStart]
 -AutoStart also starts scanning as soon as the app launches. Without it, press "Start scheduler" in the dashboard.
#>
param([switch]$AutoStart, [string]$TaskName = 'AiBot-RitishLabs')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$run = Join-Path $root 'run.ps1'
$flag = ''; if ($AutoStart) { $flag = ' -AutoStart' }
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $root `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$run`"$flag"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "Task '$TaskName' registered. It starts at your next sign-in. Start it now with:  Start-ScheduledTask -TaskName $TaskName"
Write-Host 'Keep Windows signed in (locking is fine) and keep the PC awake: MT5 stops working if you sign out or sleep.'
