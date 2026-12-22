# EmberOS

**A Local AI Agentic Layer for your Operating System**

EmberOS is a private desktop assistant for Windows, Linux, and macOS. It uses local models to propose actions from ordinary language. The shared service provides exact approval previews, typed operations, and file recovery. CPU execution is the default.

**Caution.** Linux CPU tests with Needle 3 exposed tool selection errors. Check each proposed action and its arguments before approval.

## Quick start

Use native Python 3.11 and an authorized directory of local wheels for your OS and CPU architecture. Set `EMBER_WHEELS` to the absolute path of that directory. Install Tk from local media for the portable desktop. Stop the service before setup. No model download is necessary for startup.

Run the commands from the project directory.

### Linux and macOS

```sh
python3.11 -m venv env/venv
. env/venv/bin/activate
python -m pip install --isolated --disable-pip-version-check --no-index --only-binary=:all: --find-links "$EMBER_WHEELS" requests click rich prompt-toolkit psutil
python -B -m emberos.service
```

In a second terminal, activate the same environment.

```sh
. env/venv/bin/activate
python -B -m emberos.cli status
python -B -m emberos.gui
```

### Windows

Use PowerShell 5.1 or later. Setup uses an existing embedded Python or native Python 3.11. Shortcut creation requires the Windows .NET Framework compiler.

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
| `installer/` | Windows NSIS and WiX v3 installer definitions |
| `tests/` | Regression tests and native smoke checks |
| `docs/` | Offline models, verification, and historical records |

Read [CONTRIBUTING.md](CONTRIBUTING.md) before a change. See [local memory and optional suggestions](USER_GUIDE.md#optional-suggestions), the [capability table and native test gaps](docs/verification.md#evidence-and-gaps), and the [historical records](docs/history/README.md).
