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
    [string]$RuntimeSha256,
    [switch]$ExactWheels,
    [string]$MediaSha256,
    [string]$Languages = $env:EMBEROS_SETUP_LANGUAGES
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

function Get-VerifiedWheels([string]$Directory, [string]$Interpreter, [string]$Digest) {
    # Check the installer inventory before any media code can run.
    if ($Digest -notmatch '^[0-9a-f]{64}$' -or $Directory -notmatch '^[a-z]:\\') {
        throw "Use the offline installer with its original media inventory."
    }
    $rootDir = [IO.DirectoryInfo]::new($Directory).Parent
    if ($Directory -ne [IO.Path]::Combine($rootDir.FullName, "wheels") -or
        $Interpreter -ne [IO.Path]::Combine($rootDir.FullName, "python\python.exe")) {
        throw "Use the Python interpreter and wheels from the same offline installer."
    }
    $drive = [IO.DriveInfo]::new($rootDir.Root.FullName)
    if ($drive.DriveType.ToString() -notin @("Fixed", "Removable")) {
        throw "Keep the offline media on a local drive."
    }
    for ($parent = $rootDir; $null -ne $parent; $parent = $parent.Parent) {
        if (-not $parent.Exists -or ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "The media directory is absent or redirected."
        }
    }
    $manifest = [IO.FileInfo]::new([IO.Path]::Combine($rootDir.FullName, "media.sha256"))
    if (-not $manifest.Exists -or ($manifest.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Restore the local media inventory from the verified EXE."
    }
    $bytes = [IO.File]::ReadAllBytes($manifest.FullName)
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $actual = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace("-", "")
        if ($actual -ne $Digest) { throw "The offline media inventory changed." }
        $expected = @{}
        foreach ($line in [Text.Encoding]::UTF8.GetString($bytes).TrimEnd([char]10).Split([char]10)) {
            if (-not ($line -cmatch '^([0-9a-f]{64})  ((?:python|wheels)/[A-Za-z0-9_.+/-]+)$')) {
                throw "The offline media inventory is invalid."
            }
            $name = [IO.Path]::Combine($rootDir.FullName, $Matches[2].Replace("/", "\"))
            if ($expected.ContainsKey($name)) { throw "Duplicate offline media file." }
            $expected[$name] = $Matches[1]
        }
        if (-not $expected.ContainsKey($Interpreter)) { throw "The interpreter is absent from the inventory." }
        $directories = [Collections.Generic.Queue[IO.DirectoryInfo]]::new()
        $directories.Enqueue($rootDir)
        while ($directories.Count) {
            $folder = $directories.Dequeue()
            foreach ($item in $folder.EnumerateFileSystemInfos()) {
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                    throw "The media contains a redirected path."
                }
                if ($item -is [IO.DirectoryInfo]) {
                    $directories.Enqueue($item)
                    continue
                }
                if ($item.FullName -eq $manifest.FullName) { continue }
                if (-not $expected.ContainsKey($item.FullName)) {
                    throw "The offline media contains an unlisted file."
                }
                $stream = $item.OpenRead()
                try {
                    $actual = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace("-", "")
                } finally {
                    $stream.Dispose()
                }
                if ($actual -ne $expected[$item.FullName]) { throw "An offline media file changed." }
                $expected.Remove($item.FullName)
                if ($item.DirectoryName -eq $Directory -and $item.Extension -eq ".whl") { $item }
            }
        }
        if ($expected.Count) { throw "The offline media is incomplete." }
    } finally {
        $sha.Dispose()
    }
}

$previousBytecode = $env:PYTHONDONTWRITEBYTECODE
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
    $wheelFiles = @()
    if ($ExactWheels) {
        $wheelFiles = @(Get-VerifiedWheels $OfflineWheels $PythonExecutable $MediaSha256)
        if ($wheelFiles.Count -eq 0) { throw "The verified wheel directory is empty." }
        $wheelDirectory = $OfflineWheels
        # The deferred setup shortcut must also check a retained environment.
        foreach ($relative in @('env', 'env\venv', 'env\venv\Scripts', 'env\venv\Scripts\python.exe',
                                'env\python-embed', 'env\python-embed\python.exe')) {
            $candidate = Join-Path $ROOT $relative
            if ((Test-Path -LiteralPath $candidate) -and
                ((Get-Item -Force -LiteralPath $candidate).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Use a local Python environment without redirected paths."
            }
        }
        $env:PYTHONDONTWRITEBYTECODE = "1"
    } elseif ($MediaSha256) {
        throw "Use the verified offline installer for exact setup."
    } elseif ($OfflineWheels) {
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
            Invoke-EmberNative $nativePython @('-I','-B','-c', 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else ''Native Python 3.11 is required.'')')
            if (-not $wheelDirectory) {
                throw "Supply -OfflineWheels or set EMBER_WHEELS to local Python 3.11 wheels."
            }
            Invoke-EmberNative $nativePython @('-I','-B','-m', 'venv', "$ROOT\env\venv")
        }

        Invoke-EmberNative $python @('-I','-B','-c', 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else ''Native Python 3.11 is required.'')')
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
            if ($ExactWheels) {
                # The complete set is explicit. A dependency URL must never trigger a download.
                Invoke-EmberNative $python (@('-I','-B','-m','pip','--isolated','--disable-pip-version-check',
                    'install','--no-index','--no-deps','--no-cache-dir','--only-binary=:all:') +
                    @($wheelFiles | ForEach-Object { $_.FullName }))
            } elseif ($wheelDirectory) {
                Invoke-EmberNative $python (@('-m','pip','--isolated','--disable-pip-version-check',
                    'install','--no-index','--only-binary=:all:','--find-links',$wheelDirectory) + $packages)
            }
            Invoke-EmberNative $python @('-I','-B','-m','pip','--isolated','--disable-pip-version-check','check')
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
        $languageArgs = @('-B','-m','emberos.voice_languages')
        if ($Languages -or [Console]::IsInputRedirected -or [Environment]::GetCommandLineArgs() -contains '-NonInteractive') {
            $languageArgs += "--languages=$Languages"
        }
        Invoke-EmberNative $python $languageArgs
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
} finally {
    $env:PYTHONDONTWRITEBYTECODE = $previousBytecode
}
