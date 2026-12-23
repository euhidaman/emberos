#Requires -Version 5.1
<#
.SYNOPSIS
    Build a per-user Windows installer from the exact offline payload.
#>
[CmdletBinding()]
param(
    [ValidateSet("Auto", "NSIS", "WiX")]
    [string]$Format = "NSIS",
    [ValidatePattern('^\d{1,3}\.\d{1,3}\.\d{1,5}$')]
    [string]$Version = "1.0.0",
    [string]$PythonExecutable,
    [string]$OutputDirectory,
    [string]$OfflineManifest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $PSScriptRoot

function Find-NativeTool([string]$Name, [string[]]$Candidates) {
    $command = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($command) { return $command.Source }
    foreach ($candidate in $Candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
    }
    return $null
}

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program failed with exit code $LASTEXITCODE."
    }
}

try {
    $versionParts = $Version.Split(".")
    if ([int]$versionParts[0] -gt 255 -or [int]$versionParts[1] -gt 255 -or
            [int]$versionParts[2] -gt 65535) {
        throw "Use a version in the range 0.0.0 to 255.255.65535."
    }

    $programFolders = @($env:ProgramFiles, ${env:ProgramFiles(x86)}) |
        Where-Object { $_ } | Select-Object -Unique
    $nsisPaths = @($programFolders | ForEach-Object { Join-Path $_ "NSIS\makensis.exe" })
    $wixPaths = @($programFolders | ForEach-Object {
        Join-Path $_ "WiX Toolset v3.14\bin\candle.exe"
        Join-Path $_ "WiX Toolset v3.11\bin\candle.exe"
    })
    $nsis = Find-NativeTool "makensis.exe" $nsisPaths
    if ($Format -eq "Auto") {
        if ($nsis) { $Format = "NSIS" } else { $Format = "WiX" }
    }
    if ($OfflineManifest -and $Format -ne "NSIS") {
        throw "The offline media build requires NSIS. Use -Format NSIS."
    }
    if ($OfflineManifest -and -not $OutputDirectory) {
        throw "Set -OutputDirectory to a private local build directory for the offline EXE."
    }
    if ($Format -eq "NSIS" -and -not $nsis) {
        throw "NSIS is absent. Install it from authorized local media or put makensis.exe on PATH."
    }
    if ($Format -eq "WiX") {
        $candle = Find-NativeTool "candle.exe" $wixPaths
        if (-not $candle) {
            throw "WiX v3 is absent. Install it from authorized local media or put candle.exe on PATH."
        }
        $light = Join-Path (Split-Path -Parent $candle) "light.exe"
        if (-not (Test-Path -LiteralPath $light -PathType Leaf)) {
            throw "WiX v3 is incomplete. Install light.exe with candle.exe."
        }
    }

    if ($PythonExecutable) {
        $python = (Resolve-Path -LiteralPath $PythonExecutable).Path
    } else {
        $python = "$ROOT\env\venv\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            $python = "$ROOT\env\python-embed\python.exe"
        }
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            $python = Find-NativeTool "python.exe" @()
        }
    }
    if (-not $python -or $python -like '*\Microsoft\WindowsApps\*') {
        throw "Set -PythonExecutable to an installed native Python 3.11 interpreter."
    }
    Invoke-Checked $python @("-B", "-c", "import sys; assert sys.version_info[:2] == (3, 11)")
    $package = Join-Path $PSScriptRoot "package.py"
    Invoke-Checked $python @("-B", $package, "verify-wix")

    if (-not $OutputDirectory) { $OutputDirectory = Join-Path $ROOT "dist" }
    New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
    $output = (Resolve-Path -LiteralPath $OutputDirectory).Path
    $icon = Join-Path $output "EmberOS-Setup.ico"
    try {
        Invoke-Checked $python @("-B", (Join-Path $ROOT "scripts\generate_icon.py"), $icon)
    } catch {
        throw "Installer icon creation failed. Use the offline setup interpreter with Pillow and requests."
    }

    if ($OfflineManifest) {
        $manifest = (Resolve-Path -LiteralPath $OfflineManifest).Path
        $setup = Join-Path $output "EmberOS-Windows-Offline-Setup.exe"
        Invoke-Checked $python @("-B", $package, "offline-exe", $setup,
            "--icon", $icon, "--version", $Version, "--manifest", $manifest, "--makensis", $nsis)
    } elseif ($Format -eq "NSIS") {
        $script = Join-Path $output "emberos.nsi"
        $setup = Join-Path $output "EmberOS-Windows-Setup.exe"
        Invoke-Checked $python @("-B", $package, "nsis", $script, $setup, "--icon", $icon, "--version", $Version)
        Invoke-Checked $nsis @("/WX", $script)
    } else {
        $object = Join-Path $output "emberos.wixobj"
        $setup = Join-Path $output "EmberOS-Windows-Setup.msi"
        Invoke-Checked $candle @("-dProjectRoot=$ROOT", "-dProductVersion=$Version",
            "-dSetupIcon=$icon", "-out", $object, (Join-Path $PSScriptRoot "emberos.wxs"))
        Invoke-Checked $light @($object, "-o", $setup)
    }
    if (-not (Test-Path -LiteralPath $setup -PathType Leaf)) {
        throw "The installer tool did not produce the expected file."
    }
    Write-Host "Installer built at $setup"
} catch {
    Write-Error "Installer build failed. $($_.Exception.Message)" -ErrorAction Continue
    exit 1
}
