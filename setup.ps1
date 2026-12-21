#Requires -Version 5.1
<#
.SYNOPSIS
    EmberOS-Windows Master Setup Script.
    Run once to set up the entire environment: embedded Python, dependencies,
    BitNet build, model download, and configuration.
#>

[CmdletBinding()]
param([switch]$RebuildBitNet, [switch]$CpuOnly, [switch]$SkipShortcuts)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ROOT = $PSScriptRoot
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
function Invoke-EmberNative([string]$Program,[string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program $($Arguments -join ' ') failed (exit $LASTEXITCODE)." }
}
function Install-EmberUserShortcuts {
    Push-Location $ROOT
    try { Invoke-EmberNative cmd.exe @('/d','/c','desktop\install-shortcuts.cmd','/quiet') }
    finally { Pop-Location }
}
try {
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $options = '-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $PSCommandPath
    if ($RebuildBitNet) { $options += ' -RebuildBitNet' }
    if ($CpuOnly) { $options += ' -CpuOnly' }
    $options += ' -SkipShortcuts'
    $run = Start-Process powershell.exe -ArgumentList $options -Verb RunAs -Wait -PassThru
    if ($run.ExitCode -ne 0) { exit $run.ExitCode }
    if (-not $SkipShortcuts) {
        Install-EmberUserShortcuts
        Write-Host "Setup complete. Open EmberOS from Desktop or Start."
    }
    exit 0
}

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  EmberOS-Windows Setup" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan
Write-Host ""

# ── Helper: invoke a .bat and import its env vars ──────────────────────────────
function Invoke-CmdScript {
    param([string]$ScriptPath, [string]$Arguments = "")
    $lines = & cmd.exe /d /c ('call "{0}" {1} >nul && set' -f $ScriptPath,$Arguments)
    if ($LASTEXITCODE -ne 0) { throw "Loading developer environment from $ScriptPath failed (exit $LASTEXITCODE)." }
    foreach ($line in $lines) {
        if ($line -match '^([^=]+)=(.*)$') { [Environment]::SetEnvironmentVariable($Matches[1],$Matches[2],'Process') }
    }

}

# ── Helper: write text file without BOM (PS5.1 Set-Content -Encoding UTF8 adds BOM) ─────
function Write-NoBom {
    param([string]$Path, [string]$Content)
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

# ==============================================================================
# STEP 1: CPU and GPU Detection
# ==============================================================================
Write-Host "[1/7] Detecting hardware..." -ForegroundColor Yellow

$cpuArch = "x86_64"
if ([System.Environment]::Is64BitOperatingSystem) {
    if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { $cpuArch = "arm64" }
}

$processors = Get-CimInstance Win32_Processor
$physicalCores = ($processors | Measure-Object -Property NumberOfCores -Sum).Sum
$cpuCountObj = $processors | Measure-Object -Property NumberOfLogicalProcessors -Sum
$cpuCount = [int]$cpuCountObj.Sum
if (-not $cpuCount) { $cpuCount = [int]$env:NUMBER_OF_PROCESSORS }

$quantType = "i2_s"
if ($cpuArch -eq "arm64") { $quantType = "tl1" }

Write-Host "  CPU: $cpuArch, $cpuCount logical cores"
Write-Host "  Quant type: $quantType"

$gpuMode    = "cpu"
$gpuName    = ""
$gpuVram    = 0
$cudaVersion = ""

if (-not $CpuOnly -and $env:EMBEROS_ENABLE_CUDA -eq "1") {
    try {
        $nvsmiOut = & nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null
        if ($LASTEXITCODE -eq 0 -and $nvsmiOut) {
            $parts   = $nvsmiOut.Split(",")
            $gpuName = $parts[0].Trim()
            $gpuVram = [int]($parts[1].Trim())
            Write-Host "  GPU: $gpuName, $gpuVram MB VRAM"

            $nvsmiAll = (& nvidia-smi 2>$null) -join " "
            if ($nvsmiAll -match "CUDA Version:\s*([\d.]+)") {
                $cudaVersion = $Matches[1]
                $cudaParts   = $cudaVersion.Split(".")
                $cudaMajMin  = [double]($cudaParts[0] + "." + $cudaParts[1])
                if ($cudaMajMin -ge 11.8) { $gpuMode = "cuda" }
            }
            Write-Host "  CUDA: $cudaVersion, mode: $gpuMode"
        }
    } catch {
        Write-Host "  No NVIDIA GPU detected - CPU mode"
    }

}

$gpuLayersVal = 0
if ($gpuMode -eq "cuda" -and $env:EMBEROS_GPU_LAYERS) { $gpuLayersVal = [Math]::Max(0, [int]$env:EMBEROS_GPU_LAYERS) }

$ramObj = Get-CimInstance Win32_ComputerSystem
$ramGb  = [math]::Round($ramObj.TotalPhysicalMemory / 1GB, 1)

$hardwareData = [ordered]@{
    cpu_arch      = $cpuArch
    cpu_cores     = [int]$physicalCores
    cpu_threads   = [int]$cpuCount
    ram_gb        = $ramGb
    gpu_available = ($gpuMode -eq "cuda")
    gpu_name      = $gpuName
    gpu_vram_mb   = $gpuVram
    gpu_mode      = $gpuMode
    cuda_version  = $cudaVersion
    quant_type    = $quantType
    gpu_layers    = $gpuLayersVal
}


# ==============================================================================
# STEP 2: Prerequisites Check
# ==============================================================================
Write-Host ""
Write-Host "[2/7] Checking prerequisites..." -ForegroundColor Yellow

$gitCmd = Get-Command git -ErrorAction SilentlyContinue
if (-not $gitCmd) {
    Write-Host "  ERROR: Git not found in PATH." -ForegroundColor Red
    Write-Host "  Install from https://git-scm.com/download/win then re-run."
    exit 1
}
$gitVerRaw = & git --version
if ($LASTEXITCODE -ne 0) { throw "git --version failed." }
$gitVer    = $gitVerRaw -replace "git version ", ""
Write-Host "  Git OK: $gitVer"

$vsWherePath = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$components = @('Microsoft.VisualStudio.Component.VC.Tools.x86.x64',
    'Microsoft.VisualStudio.Component.VC.Llvm.Clang','Microsoft.VisualStudio.Component.VC.Llvm.ClangToolset',
    'Microsoft.VisualStudio.Component.VC.CMake.Project','Microsoft.VisualStudio.Component.Windows11SDK.22621')
function Get-EmberVS([switch]$Partial) {
    if (-not (Test-Path $vsWherePath)) { return }
    $options = @('-products','*','-version','[17.0,18.0)','-format','json')
    if ($Partial) { $options += '-all' }
    else { $options += '-requires'; $options += $components }
    $raw = & $vsWherePath @options
    if ($LASTEXITCODE -ne 0) { throw "vswhere failed (exit $LASTEXITCODE)." }
    foreach ($item in (($raw -join [Environment]::NewLine) | ConvertFrom-Json)) {
        if ($Partial) {
            if ($item.productId -eq 'Microsoft.VisualStudio.Product.BuildTools') { return $item.installationPath }
        } elseif ($item.isComplete -eq $true -and $item.isLaunchable -eq $true) { return $item.installationPath }
    }
}
function Assert-EmberInstallerIdle {
    $busy = Get-CimInstance Win32_Process | Where-Object {
        $_.Name -in @('vs_installer.exe','vs_installershell.exe','vs_buildtools.exe','vs_setup_bootstrapper.exe') -or
        ($_.Name -eq 'setup.exe' -and $_.ExecutablePath -like '*\Microsoft Visual Studio\Installer\*')
    }
    if ($busy) { throw 'Another Visual Studio Installer is running. Close it or wait for it to finish, then rerun setup.' }
}
$vsPath = $null
if ($RebuildBitNet -or -not (Test-Path "$ROOT\bitnet\llama-server.exe" -PathType Leaf)) {
    $vsPath = Get-EmberVS
    if (-not $vsPath) {
        Assert-EmberInstallerIdle
        $disk = Get-PSDrive -Name ($env:SystemDrive.TrimEnd(':'))
        if ($disk.Free -lt 20GB) { throw "Build Tools needs 20 GB free on $env:SystemDrive. Available: $([math]::Round($disk.Free/1GB,1)) GB." }
        New-Item -ItemType Directory -Force -Path "$ROOT\env" | Out-Null
        $installer = "$ROOT\env\vs_buildtools.exe"
        Invoke-WebRequest 'https://aka.ms/vs/17/release/vs_buildtools.exe' -UseBasicParsing -OutFile $installer
        $options = @('--quiet','--wait','--norestart','--nocache')
        $existing = Get-EmberVS -Partial
        if ($existing) { $options = @('modify','--installPath',('"{0}"' -f $existing)) + $options }
        foreach ($component in $components) { $options += @('--add',$component) }
        Assert-EmberInstallerIdle
        $run = Start-Process $installer -ArgumentList $options -Wait -PassThru
        if ($run.ExitCode -eq 3010) { throw 'Build Tools needs a restart. Restart Windows and rerun setup.' }
        if ($run.ExitCode -ne 0) { throw "Build Tools failed (exit $($run.ExitCode))." }
        $vsPath = Get-EmberVS
        if (-not $vsPath) { throw 'VS Installer did not produce a complete VS 2022 installation with ClangCL, CMake, x64 tools and Windows SDK.' }
    }
    $env:CMAKE_GENERATOR = 'Visual Studio 17 2022'
    $env:CMAKE_GENERATOR_INSTANCE = $vsPath
    Invoke-CmdScript (Join-Path $vsPath 'Common7\Tools\VsDevCmd.bat') '-arch=x64'
    Invoke-EmberNative cmake @('--version')
}

# STEP 3: Embedded Python Setup
# ==============================================================================
Write-Host ""
Write-Host "[3/7] Setting up embedded Python environment..." -ForegroundColor Yellow

# The embeddable Python zip does not include the venv stdlib module.
# We install pip directly into the embedded Python and use it as-is —
# the embedded package is already isolated (no system site-packages).
$envDir     = "$ROOT\env"
$embedDir   = "$envDir\python-embed"
$venvPython = "$embedDir\python.exe"
$venvPip    = "$embedDir\Scripts\pip.exe"

New-Item -ItemType Directory -Force -Path $embedDir | Out-Null

$pyZipUrl  = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
$pyZipFile = "$envDir\python-embed.zip"

if (Test-Path $venvPython) {
    Write-Host "  Embedded Python already present - skipping download."
} else {
    Write-Host "  Downloading Python 3.11.9 embeddable..."
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $pyZipUrl -OutFile $pyZipFile -UseBasicParsing
    Expand-Archive -Path $pyZipFile -DestinationPath $embedDir -Force
    Remove-Item $pyZipFile -Force
    Write-Host "  Python extracted."
}

# Enable import site so pip-installed packages are importable
$pthFile = Get-ChildItem "$embedDir\*.pth" -ErrorAction SilentlyContinue |
           Where-Object { $_.Name -match "python\d+\._pth" } |
           Select-Object -First 1
if (-not $pthFile) {
    $pthFile = Get-ChildItem "$embedDir\*._pth" -ErrorAction SilentlyContinue |
               Select-Object -First 1
}
if ($pthFile) {
    $pthContent = Get-Content $pthFile.FullName -Raw
    if ($pthContent -match "#import site") {
        $pthContent = $pthContent -replace "#import site", "import site"
        [System.IO.File]::WriteAllText($pthFile.FullName,$pthContent,[Text.Encoding]::ASCII)
        $pthName = $pthFile.Name
        Write-Host "  Enabled import site in $pthName"
    }
}

$env:Path = "$embedDir;$embedDir\Scripts;$env:Path"
function Repair-EmberPip {
    $bootstrap = "$envDir\get-pip.py"
    Invoke-WebRequest 'https://bootstrap.pypa.io/get-pip.py' -UseBasicParsing -OutFile $bootstrap
    Invoke-EmberNative $venvPython @($bootstrap,'--ignore-installed','--no-deps','--no-warn-script-location')
    Invoke-EmberNative $venvPython @('-m','pip','--version')
}
& $venvPython -m pip --version
if ($LASTEXITCODE -ne 0) { Repair-EmberPip }
& $venvPython -m pip check
if ($LASTEXITCODE -ne 0) {
    Write-Warning 'pip check failed. Repairing pip and resolving project dependencies.'
    Repair-EmberPip
}
Write-Host '[4/7] Installing Python dependencies...'
Invoke-EmberNative $venvPython @('-m','pip','install','--upgrade','pip')
$index = 'https://download.pytorch.org/whl/cpu'
if ($gpuMode -eq 'cuda') { $index = 'https://download.pytorch.org/whl/cu121' }
Invoke-EmberNative $venvPython @('-m','pip','install','torch','--index-url',$index)
$packages = @('pywin32','pystray','Pillow','requests','psutil','pyperclip','pygetwindow','huggingface_hub',
    'transformers','numpy','pydantic','rich','click','chromadb','sentence-transformers','poetry-core','setuptools','pybase64')
Invoke-EmberNative $venvPython (@('-m','pip','install') + $packages)

# Write a .pth file into embedded Python site-packages so 'import emberos' works
# without needing PYTHONPATH to be set externally (service, REPL, etc.)
$sitePkgsDir = "$embedDir\Lib\site-packages"
if (Test-Path $sitePkgsDir) {
    # Use .NET WriteAllText with explicit no-BOM UTF8 encoding.
    # PS5.1's Set-Content -Encoding UTF8 writes a BOM which Python's .pth processor rejects.
    $pthPath  = "$sitePkgsDir\emberos_root.pth"
    $noBomUtf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($pthPath, $ROOT + "`n", $noBomUtf8)
    Write-Host "  emberos root path registered in site-packages." -ForegroundColor Green
}

# ==============================================================================
# STEP 5: Model Download
# ==============================================================================
Write-Host ""
Write-Host "[5/7] Downloading BitNet model..." -ForegroundColor Yellow

$modelsDir = "$ROOT\models\BitNet-b1.58-2B-4T"
$modelFile = "$modelsDir\ggml-model-$quantType.gguf"
if (-not (Test-Path $modelFile -PathType Leaf) -or (Get-Item $modelFile).Length -eq 0) {
    Invoke-EmberNative $venvPython @("$ROOT\scripts\download_model.py")
}
if (-not (Test-Path $modelFile -PathType Leaf) -or (Get-Item $modelFile).Length -eq 0) {
    throw "Missing or empty model after download: $modelFile"
}

# ==============================================================================
# STEP 6: BitNet Build
# ==============================================================================
Write-Host ""
Write-Host "[6/7] Building BitNet inference server..." -ForegroundColor Yellow

$bitnetDir   = "$ROOT\bitnet"
$bitnetSrc   = "$bitnetDir\src"
$llamaServer = "$bitnetDir\llama-server.exe"

if ((Test-Path $llamaServer -PathType Leaf) -and -not $RebuildBitNet) {
    if (Test-Path "$bitnetSrc\setup_env.py") { Invoke-EmberNative $venvPython @("$ROOT\scripts\patch_bitnet.py","$bitnetSrc\setup_env.py") }
    Write-Host "  Binary already exists - skipping build."
} else {
    New-Item -ItemType Directory -Force -Path $bitnetDir | Out-Null

    if (-not (Test-Path "$bitnetSrc\.git")) {
        Write-Host "  Cloning BitNet..."
        & git clone --recursive https://github.com/microsoft/BitNet.git $bitnetSrc
        if ($LASTEXITCODE -ne 0) {
            Write-Host "  ERROR: Failed to clone BitNet." -ForegroundColor Red
            exit 1
        }
    } else {
        Write-Host "  BitNet already cloned."
    }

    Invoke-EmberNative git @('-C',$bitnetSrc,'submodule','update','--init','--recursive')
    Invoke-EmberNative $venvPython @("$ROOT\scripts\patch_bitnet.py","$bitnetSrc\setup_env.py")
    $bitnetReqs = "$bitnetSrc\requirements.txt"
    if (Test-Path $bitnetReqs) {
        Write-Host "  Installing BitNet Python requirements..."
        Push-Location $bitnetSrc
        try { Invoke-EmberNative $venvPython @('-m','pip','install','-r',$bitnetReqs) }
        finally { Pop-Location }
    }

    Write-Host "  Running BitNet setup_env.py (downloads pre-built binaries or builds from source)..."
    # setup_env.py accepted flags: --model-dir, --quant-type (no --use-cuda flag exists)
    $setupArgs = @("$bitnetSrc\setup_env.py", "--model-dir", $modelsDir, "--quant-type", $quantType)

    Push-Location $bitnetSrc
    try {
        Invoke-EmberNative $venvPython $setupArgs
    } finally {
        Pop-Location
    }

    $searchPaths = @(
        "$bitnetSrc\build\bin\Release",
        "$bitnetSrc\build\bin",
        "$bitnetSrc\build\Release\bin"
    )
    $buildBinDir = $null
    foreach ($sp in $searchPaths) {
        if (Test-Path "$sp\llama-server.exe") { $buildBinDir = $sp; break }
    }
    if (-not $buildBinDir) {
        $found = Get-ChildItem "$bitnetSrc\build" -Recurse -Filter "llama-server.exe" -ErrorAction SilentlyContinue |
                 Select-Object -First 1
        if ($found) { $buildBinDir = $found.DirectoryName }
    }

    if ($buildBinDir -and (Test-Path "$buildBinDir\llama-server.exe")) {
        Copy-Item "$buildBinDir\llama-server.exe" $llamaServer -Force
        # Copy required DLLs (ggml.dll, llama.dll) alongside the exe
        Get-ChildItem "$buildBinDir\*.dll" -ErrorAction SilentlyContinue | ForEach-Object {
            Copy-Item $_.FullName "$bitnetDir\$($_.Name)" -Force
        }
        Write-Host "  Copied llama-server.exe + DLLs" -ForegroundColor Green
        if (Test-Path "$buildBinDir\llama-cli.exe") {
            Copy-Item "$buildBinDir\llama-cli.exe" "$bitnetDir\llama-cli.exe" -Force
        }
        if (Test-Path "$buildBinDir\llama-quantize.exe") {
            Copy-Item "$buildBinDir\llama-quantize.exe" "$bitnetDir\llama-quantize.exe" -Force
        }
    } else {
        throw "Build produced no llama-server.exe under $bitnetSrc\\build."

    }
}

if (-not (Test-Path $llamaServer -PathType Leaf) -or (Get-Item $llamaServer).Length -eq 0) { throw "Missing or empty server: $llamaServer" }
Invoke-EmberNative $llamaServer @('--version')
Invoke-EmberNative $venvPython @('-m','pip','--version')
Invoke-EmberNative $venvPython @('-m','pip','check')
Invoke-EmberNative $venvPython @('-c','import setuptools, poetry.core, pybase64, psutil, pydantic, rich, sentence_transformers, chromadb, torch, win32serviceutil, win32api, pystray, PIL, pyperclip, pygetwindow, requests, transformers, numpy, click, huggingface_hub, emberos.service; assert emberos.service._HAS_WIN32')
$hardwareData['bitnet_binary'] = 'bitnet/llama-server.exe'
Write-NoBom -Path "$ROOT\config\hardware.json" -Content ($hardwareData | ConvertTo-Json -Depth 5)

# ==============================================================================
# STEP 7: Finalize Config and Register Service
# ==============================================================================
Write-Host ""
Write-Host "[7/7] Finalizing configuration..." -ForegroundColor Yellow

$cfgPath = "$ROOT\config\default.json"
$cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
$cfg.model_path = "models/BitNet-b1.58-2B-4T/ggml-model-$quantType.gguf"
$cfg.threads    = 'auto'
$cfg.gpu_mode   = $gpuMode
$cfg.quant_type = $quantType
$cfg.gpu_layers = $gpuLayersVal
$cfgFinal = $cfg | ConvertTo-Json -Depth 5
Write-NoBom -Path $cfgPath -Content $cfgFinal
Write-Host "  Config updated."

New-Item -ItemType Directory -Force -Path "$ROOT\logs" | Out-Null
New-Item -ItemType Directory -Force -Path "$ROOT\data"  | Out-Null

Write-Host "  Registering Windows Service..."
$verb = 'install'
if (Get-Service EmberOSAgent -ErrorAction SilentlyContinue) { $verb = 'update' }
Invoke-EmberNative $venvPython @('-m','emberos.service',$verb)
Get-Service EmberOSAgent -ErrorAction Stop | Out-Null
if (-not $SkipShortcuts) { Install-EmberUserShortcuts }

# ==============================================================================
# Done
# ==============================================================================
Write-Host ""
Write-Host "============================================" -ForegroundColor Green
if ($SkipShortcuts) { Write-Host "  EmberOS core setup complete (shortcuts handled separately)." -ForegroundColor Green }
else { Write-Host "  EmberOS-Windows Setup Complete!" -ForegroundColor Green }
Write-Host "============================================" -ForegroundColor Green
Write-Host ""
Write-Host "Quick start:"
Write-Host "  Start service : python -m emberos.service" -ForegroundColor Cyan
Write-Host "  Terminal REPL : .\emberos.bat" -ForegroundColor Cyan
Write-Host "  GUI window    : .\emberos.bat gui" -ForegroundColor Cyan
Write-Host ""
$hwLine = "Hardware: $cpuArch, $cpuCount threads, $ramGb GB RAM"
Write-Host $hwLine
if ($gpuMode -eq "cuda") {
    $gpuLine = "GPU: $gpuName - $gpuVram MB VRAM - CUDA $cudaVersion"
    Write-Host $gpuLine -ForegroundColor Green
} else {
    Write-Host "Mode: CPU-only" -ForegroundColor Yellow
}

exit 0
} catch {
    [Console]::Error.WriteLine("Setup failed: $($_.Exception.Message)")
    exit 1
}
