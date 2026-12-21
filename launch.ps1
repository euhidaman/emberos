#Requires -Version 5.1
<#
.SYNOPSIS
    Launch EmberOS-Windows: start the service and system tray icon.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ROOT = Split-Path -Parent $MyInvocation.MyCommand.Definition
$runtimePython = "$ROOT\env\python-embed\python.exe"
if (-not (Test-Path $runtimePython)) {
    $runtimePython = "$ROOT\env\venv\Scripts\python.exe"
}
$logDir = "$ROOT\logs"
$launchLog = "$logDir\launch.log"

# Ensure log dir exists
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

# Check runtime exists
if (-not (Test-Path $runtimePython)) {
    Write-Host "ERROR: Python runtime not found at $runtimePython" -ForegroundColor Red
    Write-Host "Run setup.ps1 first."
    exit 1
}

# Start or reuse the current user's local API.
Push-Location $ROOT
try {
    & $runtimePython -B -m desktop.launcher --tray
    if ($LASTEXITCODE -ne 0) { throw "The local launcher failed." }
} finally {
    Pop-Location
}

# Log launch
Add-Content -Path $launchLog -Value "$timestamp - EmberOS launched"

Write-Host ""
Write-Host "EmberOS-Windows is running!" -ForegroundColor Green
Write-Host "  - System tray icon should appear in your taskbar"
Write-Host "  - Use 'emberos.bat chat' for terminal interaction"
Write-Host "  - Use 'emberos.bat status' to check status"
