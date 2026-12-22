$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $dir "opal_1440p60.py"
$venvPy = Join-Path $dir ".venv\Scripts\pythonw.exe"
$taskName = "OpalC1-HighFPS"

if (Test-Path $venvPy) {
    $exe = $venvPy
    $args = "-u `"$script`""
} else {
    $uv = "C:\Users\rishad\AppData\Local\hermes\bin\uv.exe"
    if (!(Test-Path $uv)) { $uv = "uv.exe" }
    $exe = $uv
    $args = "run --python 3.12 --with `"depthai==3.12.2`" pythonw -u `"$script`""
}

$action = New-ScheduledTaskAction -Execute $exe -Argument $args -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$trigger.Delay = "PT15S"
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Installed Windows auto-start task '$taskName' (15s logon delay, auto-restart on failure, runs via $exe)." -ForegroundColor Green
