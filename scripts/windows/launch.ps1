#Requires -Version 5.1
<#
.SYNOPSIS
    Launch EmberOS-Windows: start the service and system tray icon.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ROOT = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$runtimePython = "$ROOT\env\python-embed\python.exe"
if (-not (Test-Path -LiteralPath $runtimePython -PathType Leaf)) {
    $runtimePython = "$ROOT\env\venv\Scripts\python.exe"
}
$logDir = "$ROOT\logs"
$launchLog = "$logDir\launch.log"

$timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

# Check runtime exists
if (-not (Test-Path -LiteralPath $runtimePython -PathType Leaf)) {
    Write-Host "ERROR: Python runtime not found at $runtimePython" -ForegroundColor Red
    Write-Host "From the project folder, run scripts\windows\setup.ps1 first."
    exit 1
}

if (-not (Test-Path -LiteralPath "$ROOT\desktop\launcher.py" -PathType Leaf)) {
    Write-Host "ERROR: The desktop launcher is missing. Reapply the installation." -ForegroundColor Red
    exit 1
}
# The tray is optional. Check its local dependencies before the service starts.
& $runtimePython -B -c "import PIL, pystray, psutil"
$trayExit = $LASTEXITCODE
if ($trayExit -ne 0) {
    Write-Host "ERROR: The tray is unavailable. Install the local tray wheels or use the CLI or Tk client." -ForegroundColor Red
    exit $trayExit
}
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Start or reuse the current user's local API.
Push-Location -LiteralPath $ROOT
try {
    & $runtimePython -B -m desktop.launcher --tray
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

# Log launch
Add-Content -Path $launchLog -Value "$timestamp - EmberOS launched"

Write-Host ""
Write-Host "EmberOS service is ready. Tray launch requested." -ForegroundColor Green
Write-Host "  - Use 'scripts\windows\emberos.bat repl' from the project folder for terminal interaction"
Write-Host "  - Use 'scripts\windows\emberos.bat status' from the project folder to check status"
