param(
    [string]$Mode = "",
    [switch]$NoFlip,
    [int]$Port = 8791,
    [string]$Name = "Opal C1 1440p60",
    [Nullable[int]]$YShift = $null
)

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $dir "opal_1440p60.py"

$extraArgs = @("--name", $Name, "--port", $Port)
if ($Mode -ne "") { $extraArgs += @("--mode", $Mode) }
if ($NoFlip) { $extraArgs += "--no-flip" }
if ($null -ne $YShift) { $extraArgs += @("--y-shift", $YShift) }

Write-Host "Starting Opal C1 Control Deck + UVC daemon..." -ForegroundColor Green
& uv run --python 3.12 --with "depthai==3.12.2" python -u $script @extraArgs
