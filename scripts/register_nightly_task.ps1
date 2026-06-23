# Register White Wolf nightly pipeline in Windows Task Scheduler (run as Administrator).
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Python = (Get-Command py).Source
$Action = New-ScheduledTaskAction -Execute $Python -Argument "scripts\nightly_pipeline.py" -WorkingDirectory $ProjectRoot
$Trigger = New-ScheduledTaskTrigger -Daily -At "23:30"
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
Register-ScheduledTask -TaskName "WhiteWolfNightlyPipeline" -Action $Action -Trigger $Trigger -Settings $Settings -Description "White Wolf kennel intelligence nightly pipeline"
Write-Host "Registered scheduled task: WhiteWolfNightlyPipeline (daily 23:30)"
Write-Host "Project: $ProjectRoot"
