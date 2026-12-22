$ErrorActionPreference = "Stop"
$taskName = "OpalC1-HighFPS"
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "Removed Windows auto-start task '$taskName'." -ForegroundColor Yellow
} else {
    Write-Host "Task '$taskName' is not installed."
}
