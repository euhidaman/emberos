# Contribute to EmberOS

Use native Python 3.11 and authorized local wheels for your OS and CPU architecture. Follow the [quick start](README.md#quick-start) in a disposable checkout.

## Code conventions

- Put shared service logic in `emberos/` and typed operations in `use_cases/`.
- Use `emberos/platform_runtime.py` for runtime paths. Keep native API calls in platform adapters and WPF code in `desktop/`.
- Keep `gpu_mode` at `cpu` and `gpu_layers` at `0` in default configuration.
- Add a focused regression test in `tests/` for each change in behavior. Use copies of project files and a private test home.
- Report errors with the cause and an applicable action. Preserve exit codes and recovery records. Block an action if its permission check fails.

## Repository checks

File recovery tests require a local temporary directory with exclusive rename support. NFS can lack this support.

On Linux and macOS, select a local directory for `TMPDIR`. For example, use `export TMPDIR=/tmp` if `/tmp` is local. On Windows, set `TEMP` and `TMP` to a local directory in your test profile.

```powershell
$env:TEMP = Join-Path $env:LOCALAPPDATA 'Temp'
$env:TMP = $env:TEMP
```

Use an existing directory on a local volume. From the repository root, run these commands with the Python interpreter from setup.

```sh
python -B -m unittest discover -s tests
git diff --check
git diff --cached --check
```

To run only the repository checks for guides and installers, use `python -B -m unittest discover -s tests -p test_repository_guides.py`.

## Native checks

Use the [verification guide](docs/verification.md) for native smoke tests. Check the service and Tk client on each target OS. Test native permissions on an isolated desktop.

On Windows, use the .NET Framework 4.8 compiler for WPF. Test the scripts in `scripts/windows/` from a project path with spaces. Use absolute script paths from a different current directory, such as `$env:WINDIR\SysWOW64` if available. Check quoted CLI arguments and exit codes. Check setup, the tray, WPF, and shortcut creation and removal. Use `.\installer\build_installer.ps1 -Format NSIS` and `.\installer\build_installer.ps1 -Format WiX` from the source root. Test each installer and its uninstaller on a disposable installation.

## Review

Include the reason for the change, test results, and native test gaps. Update current guides when commands change. Keep model packs, credentials, personal files, logs, and private test records out of the change.

## Package checks

Use the [offline package guide](docs/packaging.md) for the source archive, installation, upgrade, and native matrix. Update the explicit payload manifest and MSI inventory together. The NSIS builder uses the payload manifest.

Run the package regressions with the selected interpreter.

```sh
python -B installer/package.py verify-wix
python -B -m unittest discover -s tests -p test_package.py -v
```

Build archives and native installers only in a disposable source copy. Keep generated files outside Git.
