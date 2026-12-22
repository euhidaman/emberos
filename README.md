# EmberOS

**A Local AI Agentic Layer for your Operating System**

EmberOS is a private desktop assistant for Windows, macOS, and Linux. It uses local models to propose actions from ordinary language. The shared service uses typed operations, exact approval previews, and file recovery. CPU execution is the default.

**Caution.** Linux CPU tests with Needle 3 exposed tool selection errors. Check each proposed action and its arguments before approval.

Use the command line or the soft-blue desktop control. Pause, Stop, recovery, and diagnostics work without model packs. Optional speech uses local CPU adapters. The [capability table](docs/verification.md#evidence-and-gaps) identifies tested features and native gaps.

## Quick start

Use native Python 3.11 and an authorized directory of local wheels for your OS and CPU architecture. Set `EMBER_WHEELS` to that directory. Install Tk from local media for the portable desktop. No model download is necessary for startup.

### macOS and Linux

Run these commands from the project directory.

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

Run setup from PowerShell in the project directory. Use the existing embedded Python or a native Python 3.11 installation.

```powershell
.\setup.ps1 -OfflineWheels $env:EMBER_WHEELS -CpuOnly
.\emberos.bat start
```

In a second terminal, check the service. Open the WPF client or the portable Tk client.

```powershell
.\emberos.bat status
.\desktop\launch.cmd
# Alternative with Tk:
.\emberos.bat gui
```

Use `-PythonExecutable` with setup to specify a native interpreter. Use `-SkipShortcuts` when you only need the CLI or Tk client.

## Use EmberOS

Use the selected Python interpreter for the commands below. On Windows, `emberos.bat` accepts the same CLI arguments.

```sh
python -B -m emberos.cli --help
python -B -m emberos.cli repl
python -B -m emberos.cli tools
```

Use `query` or `repl` for language requests. Use `operation` for explicit typed operations. Use `approval` for exact preview decisions. The CLI also accepts one request per line from standard input in non-interactive REPL mode.

Import a verified [offline model pack and native runtime](docs/offline-models.md) for language requests. The assistant reports unavailable inference if no compatible pack exists. The service starts without weights and releases the model after each completion.

## Documentation

- [User guide](USER_GUIDE.md) — manual controls, approval, privacy, and file recovery.
- [Desktop and voice](desktop/README.md) — compact control, tray, shortcuts, and optional speech.
- [Offline model packs](docs/offline-models.md) — publisher catalog, local imports, runtime trust, and CPU limits.
- [Verification](docs/verification.md) — capability table, native smoke tests, and developer checks.
- [Historical records](docs/history/README.md) — prior prototype reports and milestone evidence.
