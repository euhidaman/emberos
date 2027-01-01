# EmberOS

[![EmberOS checks memory, groups six real files and restores them.](.github/media/EmberOS-side-panel.gif)](https://raw.githubusercontent.com/euhidaman/emberos/main/.github/media/EmberOS-side-panel.mp4)

**[Watch the 34-second demo](https://raw.githubusercontent.com/euhidaman/emberos/main/.github/media/EmberOS-side-panel.mp4)** · [Quick start](#quick-start) · [User guide](USER_GUIDE.md) · [Hardware tests](docs/packaging.md#native-smoke-procedure)

**A Local AI Agentic Layer for your Operating System**

Ask EmberOS for help in your own words. Choose a file, type or speak your request, and check the proposed change.
You decide whether to confirm or cancel. EmberOS runs on Windows, macOS and Linux. It uses the CPU by default.

The Linux demo starts with “How much RAM is free?” A small local model proposes the memory check.
The [side panel](USER_GUIDE.md#side-panel) also has buttons to check your computer, group related files and undo changes.
The demo skips wait time. The memory figures describe the host computer.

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
10. Select **Next**.
11. Choose your [speech languages](desktop/README.md#speech-languages), or leave the field empty.
12. Select **Install**.
13. After setup succeeds, open **EmberOS Launch** from the Start menu.
14. Select **Task control** from the tray menu.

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

In the portable desktop, press **F7** to open the side panel. Select **Full view** to return.
For optional browser controls, see [Tab Review](integrations/tab-review/README.md).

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
