# EmberOS

[![EmberOS on Linux. The user opens chat, reviews a file rename and cancels it.](.github/media/EmberOS-desktop.gif)](https://raw.githubusercontent.com/euhidaman/emberos/main/.github/media/EmberOS-desktop.mp4)

**[Desktop tour · 32 s](https://raw.githubusercontent.com/euhidaman/emberos/main/.github/media/EmberOS-desktop.mp4)** · [Launcher](https://raw.githubusercontent.com/euhidaman/emberos/main/.github/media/EmberOS-launcher.mp4) · [Close-up](https://raw.githubusercontent.com/euhidaman/emberos/main/.github/media/EmberOS-closeup.mp4) · [File approval](https://raw.githubusercontent.com/euhidaman/emberos/main/.github/media/EmberOS-approval.mp4)

EmberOS lets you review a proposed action before it changes your files. In the tour, the user cancels a rename and the file keeps its name.

These silent Linux demos use the local API for previews. No model or microphone was active.

**A Local AI Agentic Layer for your Operating System**

EmberOS is a private desktop assistant for Windows, Linux, and macOS. It uses local models to propose actions from ordinary language. The shared service provides exact approval previews, typed operations, and file recovery. CPU execution is the default.

**Caution.** Linux CPU tests with Needle 3 exposed tool selection errors. Check each proposed action and its arguments before approval.

## Quick start

The Windows EXE can install the files and set up the local CPU environment. The [offline package guide](docs/packaging.md) also covers portable installation, upgrades, and removal.

### Windows EXE

**Caution.** This build has no digital signature. Verify the EXE hash against the trusted release record before use. Use only trusted local Python and wheel files.

1. Install native Python 3.11 for Windows with pip, venv, and Tk from local media.
2. Prepare the [Windows wheels](docs/packaging.md#windows-exe) for your CPU architecture.
3. Stop the service before an upgrade.
4. Close all EmberOS clients.
5. Open `EmberOS-Windows-Setup.exe` as the current user.
6. Accept the default folder or select a new local folder.
7. On **Offline setup**, select **Install files and set up now**.
8. Select the installed `python.exe`.
9. Select the local wheel folder.
10. Select **Install**.
11. After setup succeeds, open **EmberOS Launch** from the Start menu.
12. Select **Task control** from the tray menu.

The wizard uses Windows PowerShell 5.1. The default folder is `%LOCALAPPDATA%\EmberOS`. The standard EXE contains no Python interpreter, wheels, speech engine, model, or model runtime. CPU startup needs no model.

**Install files only** defers setup. For first use, run the EXE again with local media or follow the [manual setup procedure](docs/packaging.md#manual-windows-setup). Use the same procedure if setup fails.

A separate [installer build option](docs/packaging.md#exe-with-local-runtime-media) accepts approved Python and wheel media. This option requires native Windows verification.

### Source packages

Use native Python 3.11 and local wheels for your OS and CPU architecture. Set `EMBER_WHEELS` to the absolute path of the wheel folder. Install Tk from local media for the portable desktop. Stop the service before setup. Run the commands from the project directory.

#### Linux and macOS

```sh
python3.11 -B scripts/portable.py setup --wheels "$EMBER_WHEELS"
. env/venv/bin/activate
python -B -m emberos.service
```

In a second terminal, activate the same environment.

```sh
. env/venv/bin/activate
python -B -m emberos.cli status
python -B -m emberos.gui
```

#### Windows from source

For CLI and Tk with the base wheels, use the [portable setup](docs/packaging.md#windows).

Use Windows PowerShell 5.1. The optional WPF shortcuts require the .NET Framework 4.8 compiler.

```powershell
.\scripts\windows\setup.ps1 -OfflineWheels $env:EMBER_WHEELS -CpuOnly
.\scripts\windows\emberos.bat start
```

Use `-PythonExecutable` to specify a native interpreter. Use `-SkipShortcuts` for CLI or Tk setup without the WPF build.

In a second terminal, check the service and open a client.

```powershell
.\scripts\windows\emberos.bat status
.\scripts\windows\emberos.bat gui
```

For WPF, run `.\desktop\launch.cmd`. To start or reuse the service with tray access, run `.\scripts\windows\launch.ps1`. See the [desktop guide](desktop/README.md#windows-shortcuts) for shortcuts and removal.

## Use EmberOS

Use the selected Python interpreter on any OS. On Windows, `.\scripts\windows\emberos.bat` accepts the same CLI arguments.

```sh
python -B -m emberos.cli --help
python -B -m emberos.cli repl
python -B -m emberos.cli tools
```

Use `query` or `repl` for language requests. Import a verified [offline model pack and native runtime](docs/offline-models.md) for inference. Manual operations, approval, Pause, Stop, recovery, and diagnostics remain available without a model.

See the [user guide](USER_GUIDE.md) for controls, privacy, and recovery. See [desktop and voice](desktop/README.md) for optional local speech and native access.

## Repository guide

| Directory | Contents |
| --- | --- |
| `emberos/` | Shared Python service, CLI, Tk client, and native adapters |
| `use_cases/` | Typed operations |
| `config/` | Default configuration |
| `scripts/` | Python utilities and Windows entry points in `scripts/windows/` |
| `desktop/` | Windows WPF project, launcher, and shortcut scripts |
| `installer/` | Offline source package, payload manifest, and Windows installer definitions |
| `tests/` | Regression tests and native smoke checks |
| `docs/` | Offline models, verification, and historical records |

Read [CONTRIBUTING.md](CONTRIBUTING.md) before a change. See [local memory and optional suggestions](USER_GUIDE.md#optional-suggestions), the [capability table and native test gaps](docs/verification.md#evidence-and-gaps), and the [historical records](docs/history/README.md).
