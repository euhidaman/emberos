#Requires -Version 5.1
<#
.SYNOPSIS
    Set up EmberOS for the current user from local Python and wheel files.
#>
[CmdletBinding()]
param(
    [switch]$RebuildBitNet,
    [switch]$CpuOnly,
    [switch]$SkipShortcuts,
    [switch]$InstallBitNet,
    [string]$OfflineWheels = $env:EMBER_WHEELS,
    [string]$PythonExecutable,
    [string]$BitNetModel,
    [string]$RuntimeDirectory,
    [string]$RuntimeSha256
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

function Invoke-EmberNative([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program failed with exit code $LASTEXITCODE."
    }
}

try {
    if ($RebuildBitNet) {
        throw "Use a separately verified native BitNet release. See docs/offline-models.md."
    }
    if ($InstallBitNet -and (-not $BitNetModel -or -not $RuntimeDirectory -or -not $RuntimeSha256)) {
        throw "Use -BitNetModel, -RuntimeDirectory and -RuntimeSha256 with -InstallBitNet."
    }
    if (($RuntimeDirectory -or $RuntimeSha256 -or $BitNetModel) -and -not $InstallBitNet) {
        throw "Use -InstallBitNet to import the local BitNet files."
    }

    $wheelDirectory = $null
    if ($OfflineWheels) {
        $wheelDirectory = (Resolve-Path -LiteralPath $OfflineWheels).Path
        if (-not (Test-Path -LiteralPath $wheelDirectory -PathType Container)) {
            throw "The offline wheel path must be a directory."
        }
    }

    Push-Location -LiteralPath $ROOT
    try {
        $embedDir = "$ROOT\env\python-embed"
        $python = "$embedDir\python.exe"
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            $python = "$ROOT\env\venv\Scripts\python.exe"
        }
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            if ($PythonExecutable) {
                $nativePython = (Resolve-Path -LiteralPath $PythonExecutable).Path
            } else {
                $nativeCommand = Get-Command python.exe -ErrorAction SilentlyContinue
                if (-not $nativeCommand) {
                    throw "Set -PythonExecutable to an installed native Python 3.11 interpreter."
                }
                $nativePython = $nativeCommand.Source
            }
            if ($nativePython -like '*\Microsoft\WindowsApps\*' -or
                    -not (Test-Path -LiteralPath $nativePython -PathType Leaf)) {
                throw "Install native Python 3.11 from local media before setup."
            }
            Invoke-EmberNative $nativePython @('-c', 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else ''Native Python 3.11 is required.'')')
            if (-not $wheelDirectory) {
                throw "Supply -OfflineWheels or set EMBER_WHEELS to local Python 3.11 wheels."
            }
            Invoke-EmberNative $nativePython @('-m', 'venv', "$ROOT\env\venv")
        }

        Invoke-EmberNative $python @('-c', 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else ''Native Python 3.11 is required.'')')
        # Preserve a previously installed embedded Python environment.
        if ($python -eq "$embedDir\python.exe") {
            $pth = Get-ChildItem "$embedDir\*._pth" | Select-Object -First 1
            if ($pth) {
                $content = Get-Content $pth.FullName -Raw
                if ($content -match '#import site') {
                    $content = $content -replace '#import site', 'import site'
                    [IO.File]::WriteAllText($pth.FullName, $content, (New-Object Text.UTF8Encoding($false)))
                }
            }
        }

        $packages = @('pywin32','pystray','Pillow','requests','psutil','pyperclip','pygetwindow',
                      'rich','click','prompt-toolkit','setuptools')
        $previousPipConfig = $env:PIP_CONFIG_FILE
        try {
            $env:PIP_CONFIG_FILE = "nul"
            if ($wheelDirectory) {
                Invoke-EmberNative $python (@('-m','pip','--isolated','--disable-pip-version-check',
                    'install','--no-index','--only-binary=:all:','--find-links',$wheelDirectory) + $packages)
            }
            Invoke-EmberNative $python @('-m','pip','--isolated','--disable-pip-version-check','check')
        } finally {
            $env:PIP_CONFIG_FILE = $previousPipConfig
        }
        Invoke-EmberNative $python @('-B','-c','import pathlib, sys, sysconfig; pathlib.Path(sysconfig.get_path(''purelib''), ''emberos_root.pth'').write_text(sys.argv[1] + chr(10), encoding=''utf-8'')',$ROOT)
        Invoke-EmberNative $python @('-B','-c','import setuptools, psutil, rich, win32api, win32serviceutil, pystray, PIL, pyperclip, pygetwindow, requests, click, prompt_toolkit, emberos.service; assert emberos.service._HAS_WIN32')
        Invoke-EmberNative $python @('-B','-m','emberos.model_packs','catalog')

        if ($InstallBitNet) {
            Invoke-EmberNative $python @('-B','-m','emberos.model_packs','install','bitnet',$BitNetModel)
            Invoke-EmberNative $python @('-B','-m','emberos.model_packs','install-runtime',$RuntimeDirectory,'--sha256',$RuntimeSha256,'--family','bitnet')
        }
        if ($CpuOnly) {
            $cfgPath = "$ROOT\config\default.json"
            $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
            $cfg.gpu_mode = "cpu"
            $cfg.gpu_layers = 0
            [IO.File]::WriteAllText($cfgPath, ($cfg | ConvertTo-Json -Depth 5),
                (New-Object Text.UTF8Encoding($false)))
        }
        if (-not $SkipShortcuts) {
            Invoke-EmberNative cmd.exe @('/d','/c','desktop\install-shortcuts.cmd','/quiet')
        }
        Write-Host "Setup complete. From the project folder, run scripts\windows\launch.ps1."
    } finally {
        Pop-Location
    }
} catch {
    Write-Error "Setup failed. $($_.Exception.Message) Use local Python 3.11 and -OfflineWheels." -ErrorAction Continue
    exit 1
}
