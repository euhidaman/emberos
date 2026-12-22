#Requires -Version 5.1
<#
.SYNOPSIS
    Build an installer for EmberOS-Windows.
    Tries NSIS first (EXE), then WiX (MSI), then prints instructions.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ROOT = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Definition)
$installerDir = "$ROOT\installer"

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  EmberOS-Windows Installer Builder" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan

# ── Option A: NSIS ───────────────────────────────────────────────
$nsisExe = $null
$nsisLocations = @(
    (Get-Command makensis -ErrorAction SilentlyContinue | ForEach-Object { $_.Source }),
    "C:\Program Files (x86)\NSIS\makensis.exe",
    "C:\Program Files\NSIS\makensis.exe"
)
foreach ($loc in $nsisLocations) {
    if ($loc -and (Test-Path $loc)) {
        $nsisExe = $loc
        break
    }
}

if ($nsisExe) {
    Write-Host "Found NSIS at: $nsisExe" -ForegroundColor Green
    Write-Host "Building EXE installer..."

    # Generate NSIS script
    $nsiContent = @"
!include "MUI2.nsh"

Name "EmberOS-Windows"
OutFile "EmberOS-Windows-Setup.exe"
InstallDir "`$LOCALAPPDATA\EmberOS"
RequestExecutionLevel user

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Section "Install"
    SetOutPath `$INSTDIR

    ; Python source package
    SetOutPath "`$INSTDIR\emberos"
    File "$ROOT\emberos\*.py"
    File "$ROOT\emberos\model_catalog.json"
    File "$ROOT\emberos\needle_runtimes.json"

    SetOutPath "`$INSTDIR\use_cases"
    File "$ROOT\use_cases\*.py"

    SetOutPath "`$INSTDIR\desktop"
    File "$ROOT\desktop\*.py"
    File "$ROOT\desktop\*.cs"
    File "$ROOT\desktop\*.xaml"
    File "$ROOT\desktop\*.cmd"
    File "$ROOT\desktop\*.ico"
    File "$ROOT\desktop\*.csproj"
    File "$ROOT\desktop\*.manifest"
    File "$ROOT\desktop\README.md"

    SetOutPath "`$INSTDIR\docs"
    File "$ROOT\docs\offline-models.md"
    File "$ROOT\docs\verification.md"
    SetOutPath "`$INSTDIR\docs\history"
    File "$ROOT\docs\history\README.md"
    File "$ROOT\docs\history\PROTOTYPE-AUDIT.md"
    File "$ROOT\docs\history\PROTOTYPE-STATUS.md"
    File "$ROOT\docs\history\WINDOWS-VERIFY.md"
    File "$ROOT\docs\history\desktop-milestones.md"

    SetOutPath "`$INSTDIR\config"
    SetOverwrite off
    File "$ROOT\config\default.json"
    File "$ROOT\config\emberos.toml"
    SetOverwrite on

    SetOutPath "`$INSTDIR\scripts"
    File "$ROOT\scripts\*.py"
    File "$ROOT\scripts\*.cs"

    SetOutPath "`$INSTDIR\scripts\windows"
    File "$ROOT\scripts\windows\setup.ps1"
    File "$ROOT\scripts\windows\launch.ps1"
    File "$ROOT\scripts\windows\emberos.bat"

    SetOutPath `$INSTDIR
    File "$ROOT\README.md"
    File "$ROOT\USER_GUIDE.md"
    File "$ROOT\CONTRIBUTING.md"

    ; Create Start Menu shortcut
    CreateDirectory "`$SMPROGRAMS\EmberOS"
    CreateShortCut "`$SMPROGRAMS\EmberOS\EmberOS Launch.lnk" "`$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" "-ExecutionPolicy Bypass -File `$\"`$INSTDIR\scripts\windows\launch.ps1`$\"" "`$INSTDIR\desktop\EmberOS.ico"
    CreateShortCut "`$SMPROGRAMS\EmberOS\EmberOS Setup.lnk" "`$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" "-ExecutionPolicy Bypass -File `$\"`$INSTDIR\scripts\windows\setup.ps1`$\"" "`$INSTDIR\desktop\EmberOS.ico" 0 SW_SHOWNORMAL "" "Run first-time setup"

    ; Create uninstaller
    WriteUninstaller "`$INSTDIR\Uninstall.exe"
    CreateShortCut "`$SMPROGRAMS\EmberOS\Uninstall.lnk" "`$INSTDIR\Uninstall.exe"
SectionEnd

Section "Uninstall"
    ; Keep the user's configuration, model packs, history and recovery files.
    RMDir /r "`$INSTDIR\emberos"
    RMDir /r "`$INSTDIR\use_cases"
    RMDir /r "`$INSTDIR\desktop"
    RMDir /r "`$INSTDIR\scripts"
    RMDir /r "`$INSTDIR\env"
    Delete "`$INSTDIR\docs\offline-models.md"
    Delete "`$INSTDIR\docs\verification.md"
    Delete "`$INSTDIR\docs\history\README.md"
    Delete "`$INSTDIR\docs\history\PROTOTYPE-AUDIT.md"
    Delete "`$INSTDIR\docs\history\PROTOTYPE-STATUS.md"
    Delete "`$INSTDIR\docs\history\WINDOWS-VERIFY.md"
    Delete "`$INSTDIR\docs\history\desktop-milestones.md"
    RMDir "`$INSTDIR\docs\history"
    RMDir "`$INSTDIR\docs"
    Delete "`$INSTDIR\README.md"
    Delete "`$INSTDIR\USER_GUIDE.md"
    Delete "`$INSTDIR\CONTRIBUTING.md"
    Delete "`$INSTDIR\Uninstall.exe"
    RMDir "`$INSTDIR"

    ; Remove shortcuts
    Delete "`$SMPROGRAMS\EmberOS\EmberOS Launch.lnk"
    Delete "`$SMPROGRAMS\EmberOS\EmberOS Setup.lnk"
    Delete "`$SMPROGRAMS\EmberOS\Uninstall.lnk"
    RMDir "`$SMPROGRAMS\EmberOS"
SectionEnd
"@

    $nsiPath = "$installerDir\emberos.nsi"
    Set-Content -Path $nsiPath -Value $nsiContent -Encoding UTF8
    Write-Host "  Generated $nsiPath"

    # Compile
    Push-Location $installerDir
    try {
        & $nsisExe "emberos.nsi"
        if ($LASTEXITCODE -eq 0) {
            Write-Host ""
            Write-Host "SUCCESS: Installer built at $installerDir\EmberOS-Windows-Setup.exe" -ForegroundColor Green
        } else {
            throw "NSIS compilation failed with exit code $LASTEXITCODE."
        }
    } finally {
        Pop-Location
    }
    exit 0
}

# ── Option B: WiX ────────────────────────────────────────────────
$wixBin = $null
$wixLocations = @(
    "C:\Program Files (x86)\WiX Toolset v3.14\bin",
    "C:\Program Files (x86)\WiX Toolset v3.11\bin",
    "C:\Program Files (x86)\WiX Toolset v4.0\bin"
)
foreach ($loc in $wixLocations) {
    if (Test-Path "$loc\candle.exe") {
        $wixBin = $loc
        break
    }
}

if ($wixBin) {
    Write-Host "Found WiX at: $wixBin" -ForegroundColor Green
    Write-Host "Building MSI installer..."

    Push-Location $installerDir
    try {
        & "$wixBin\candle.exe" "-dProjectRoot=$ROOT" "emberos.wxs"
        if ($LASTEXITCODE -eq 0) {
            & "$wixBin\light.exe" "emberos.wixobj" -o "EmberOS-Windows-Setup.msi"
            if ($LASTEXITCODE -eq 0) {
                Write-Host ""
                Write-Host "SUCCESS: Installer built at $installerDir\EmberOS-Windows-Setup.msi" -ForegroundColor Green
            } else {
                throw "WiX light.exe failed with exit code $LASTEXITCODE."
            }
        } else {
            throw "WiX candle.exe failed with exit code $LASTEXITCODE."
        }
    } finally {
        Pop-Location
    }
    exit 0
}

# ── Neither found ────────────────────────────────────────────────
Write-Host ""
Write-Host "No installer tool found (NSIS or WiX)." -ForegroundColor Yellow
Write-Host ""
Write-Host "To build an installer, install one of:" -ForegroundColor White
Write-Host "  Option A (recommended): NSIS — free, lightweight"
Write-Host "    Download: https://nsis.sourceforge.io/Download"
Write-Host "    After install, re-run this script."
Write-Host ""
Write-Host "  Option B: WiX Toolset v3 — MSI installer"
Write-Host "    Download: https://wixtoolset.org/releases/"
Write-Host ""
exit 1
