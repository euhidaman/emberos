# Offline installation packages

EmberOS has a common source package for Windows, macOS, and Linux. Windows also has NSIS v3 EXE and WiX v3 MSI installers. Use a native Python 3.11 interpreter and local wheels for the OS and CPU architecture.

The [payload manifest](../installer/payload.txt) specifies each file. The package tool checks the MSI inventory against the manifest. The NSIS builder uses the same manifest. The payload contains the Python service, typed operations, desktop resources, CPU evaluation tools, launchers, and default configuration.

Keep model packs, native model releases, speech packs, and user data on separate media. Use the [offline model guide](offline-models.md) for optional capabilities. CPU startup needs no model or accelerator package. The optional offline packages can include an approved set of Python wheels.

## Windows EXE

Interactive setup asks for your [speech languages](../desktop/README.md#speech-languages).
The same choice applies to portable setup on Windows, macOS and Linux.

The EXE installs EmberOS for the current user. It needs no administrator rights. The standard EXE uses Python and wheels from separate local media. For an EXE with approved local runtime media, see [EXE with local runtime media](#exe-with-local-runtime-media).

Use Windows PowerShell 5.1 with permission to run the local scripts. Install native Windows Python 3.11 with pip and venv. Include Tk for the portable desktop. Only the optional WPF client needs the .NET Framework 4.8 compiler.

Prepare a local folder with Windows wheels for Python 3.11 and your CPU architecture. Include all dependencies of these packages.

| Purpose | Required packages |
| --- | --- |
| Windows access and tray | `pywin32`, `pystray`, `Pillow`, `psutil`, `pyperclip`, `pygetwindow` |
| Service and CLI | `requests`, `rich`, `click`, `prompt-toolkit`, `setuptools` |

**Caution.** The EXE has no digital signature. Use only trusted local media. The publisher name in the wizard does not authenticate the file.

1. Open PowerShell in the folder with `EmberOS-Windows-Setup.exe`.
2. Compare the result of this command with the SHA-256 from the trusted release record.

   ```powershell
   Get-FileHash -Algorithm SHA256 .\EmberOS-Windows-Setup.exe
   ```

3. Stop the service before an upgrade.
4. Close all clients.
5. Back up the configuration, data, and recovery files.
6. Open the EXE as the intended Windows user.
7. For a new installation, select a new or empty local folder.
8. For an update, use the folder of the registered EXE installation.
9. On **Offline setup**, select **Install files and set up now**.
10. Select the installed `python.exe`.
11. Select the folder with the wheels.
12. Select **Install**.
13. After setup succeeds, open **EmberOS Launch** from the Start menu.
14. Select **Task control** from the tray menu.

The default folder is `%LOCALAPPDATA%\EmberOS`. Use a local path of at most 180 characters for the installation. The EXE with local runtime media can require a shorter path. The Python path and the wheel folder path can each have up to 240 characters. Avoid network drives, links, and redirected folders.

Setup uses local wheels only. A new installation uses `env\venv` and defaults to CPU mode. An update reuses the installed Python environment and keeps the configuration. The EXE creates Start menu shortcuts. It does not build WPF or start the app.

**Install files only** and silent installation (`/S`) defer setup. To complete setup, run the EXE again with local media. The **EmberOS Setup** shortcut uses the local Python environment or Python on `PATH` and the `EMBER_WHEELS` variable. Use the wizard to select the paths directly.

If setup fails, the files remain in the installation folder. Check the details in the wizard. Correct the error before the first launch.

### EXE with local runtime media

Use `EmberOS-Windows-Offline-Setup.exe` if an authorized build includes Python 3.11 and the complete set of Windows wheels. Use the EXE for the CPU architecture in the release record. Verify the SHA-256 of the EXE against that record.

1. Stop the service before an update.
2. Close the clients.
3. Back up the configuration, data, and recovery files.
4. Open the verified EXE as the intended Windows user.
5. Select the new or registered installation folder.
6. Select **Install files and set up now**.
7. Select **Install**.
8. Open **EmberOS Launch** after setup succeeds.

The wizard supplies the Python and wheel paths. Setup checks the inventory hash from the installer before it starts Python. It rejects unlisted, redirected, changed, or absent files.

PowerShell 5.1 and permission to run local scripts are necessary. Select **Install files only** to defer setup. Silent installation (`/S`) also defers setup. Open **EmberOS Setup** from the Start menu to complete setup with the included media.

Each install puts the approved media in a new directory under `env\offline-media`. The media includes its SHA-256 inventory, `media.sha256`. A new virtual environment uses the included Python as its base. An update can reuse the existing Python environment. Select files-only installation if you must keep the versions of the existing dependencies.

Keep the media directories that an installed virtual environment uses. The uninstaller keeps these directories and the local dependencies. If setup fails, check the error and run **EmberOS Setup** again. If the media is damaged, run the verified EXE again. A later install uses a new media directory.

### Remove the EXE installation

1. Stop the service.
2. Close the clients.
3. Back up the configuration, data, and recovery files.
4. Open **Installed apps** in Windows Settings.
5. Select **Uninstall** for **EmberOS**.

The uninstaller keeps configuration, data, logs, models, and local dependencies. Use a new folder for a new installation if these files remain. Keep the old folder until you verify the new installation and your backups.

### Manual Windows setup

Use these steps after a files-only installation or a setup error. The commands also show the full error if a shortcut closes. Keep the service stopped until setup succeeds.

1. Open Windows PowerShell in the installation folder. The default folder is `%LOCALAPPDATA%\EmberOS`.
2. Set `$EmberPython` to the full path of the installed Python 3.11 executable.
3. Set `$env:EMBER_WHEELS` to the full path of the local wheel folder.
4. Run setup.

   ```powershell
   .\scripts\windows\setup.ps1 -PythonExecutable $EmberPython -OfflineWheels $env:EMBER_WHEELS -SkipShortcuts
   ```

5. If setup fails, correct the reported error before you retry. Check the Python version, wheel dependencies, and local script policy.
6. After setup succeeds, open **EmberOS Launch**.
7. Check the service from the installation folder.

   ```powershell
   .\scripts\windows\emberos.bat status
   ```

For the optional WPF client, run `.\desktop\launch.cmd` from the installation folder. See the [desktop guide](../desktop/README.md#windows-shortcuts) for separate WPF shortcuts.

## Portable source package

Build the package from a reviewed source copy. Use the native Python 3.11 interpreter. The commands below use `python` for that interpreter.

Set `EMBER_MEDIA` to an existing directory on authorized local media. Set `EMBER_INSTALL` to a new directory with an existing parent. Select a local filesystem with exclusive rename support.

### macOS and Linux

1. Build the archive from the source directory.

   ```sh
   python -B installer/package.py build "$EMBER_MEDIA/EmberOS.zip"
   python -B -m zipfile -e "$EMBER_MEDIA/EmberOS.zip" "$EMBER_MEDIA/source"
   ```

2. Install from the extracted media.

   ```sh
   python -B "$EMBER_MEDIA/source/installer/package.py" install "$EMBER_INSTALL"
   python -B "$EMBER_INSTALL/scripts/portable.py" setup --wheels "$EMBER_WHEELS"
   ```

3. Start the service in a terminal.

   ```sh
   python -B "$EMBER_INSTALL/scripts/portable.py" start
   ```

4. Open a second terminal.
5. Check the service and open the desktop.

   ```sh
   python -B "$EMBER_INSTALL/scripts/portable.py" cli status
   python -B "$EMBER_INSTALL/scripts/portable.py" gui
   ```

Use `compact` for the compact control. Use `tray` after you install the optional local pystray package. See the [desktop guide](../desktop/README.md) for dependencies and permission controls.

### Windows

Use PowerShell 5.1 or later. Set the same paths with PowerShell environment variables. Use a native Python 3.11 interpreter from local media.

```powershell
python -B installer/package.py build "$env:EMBER_MEDIA\EmberOS.zip"
python -B -m zipfile -e "$env:EMBER_MEDIA\EmberOS.zip" "$env:EMBER_MEDIA\source"
python -B "$env:EMBER_MEDIA\source\installer\package.py" install "$env:EMBER_INSTALL"
python -B "$env:EMBER_INSTALL\scripts\portable.py" setup --wheels "$env:EMBER_WHEELS"
python -B "$env:EMBER_INSTALL\scripts\portable.py" start
```

Open a second terminal.

```powershell
python -B "$env:EMBER_INSTALL\scripts\portable.py" cli status
python -B "$env:EMBER_INSTALL\scripts\portable.py" gui
```

For the WPF option, follow the [Windows quick start](../README.md#quick-start).

The portable setup installs the base packages into `env/venv`. Pillow supplies the original desktop icon and CPU image support. Use local Python media with venv, pip, and the Tk package for desktop use. Setup reports absent Tk separately. CLI and service controls remain available. The launcher uses the local virtual environment when it exists. An explicitly selected native interpreter can also start the clients.

### Portable package with local wheels

Use this option for a single OS, CPU architecture, and native Python 3.11. Prepare a complete, compatible set of approved wheels in a separate directory named `wheels`. Use one wheel for each required distribution and dependency. Keep the SHA-256 manifest in the parent directory of `wheels`. See [Local media manifest](#local-media-manifest).

1. Set `EMBER_WHEEL_MANIFEST` to the verified manifest path.
2. Build the source archive with the approved wheels.

   ```sh
   python -B installer/package.py build "$EMBER_MEDIA/EmberOS.zip" --wheel-manifest "$EMBER_WHEEL_MANIFEST"
   ```

3. Verify the archive hash against the trusted build record.
4. Extract the archive into a new directory with the native Python interpreter.

   ```sh
   python -B -m zipfile -e "$EMBER_MEDIA/EmberOS.zip" "$EMBER_MEDIA/source"
   ```

5. Verify the included wheels.
6. Install the source package.
7. Run setup with the complete wheel set.

   ```sh
   python -B "$EMBER_MEDIA/source/installer/package.py" verify-media "$EMBER_MEDIA/source/wheels.sha256"
   python -B "$EMBER_MEDIA/source/installer/package.py" install "$EMBER_INSTALL"
   python -B "$EMBER_INSTALL/scripts/portable.py" setup --wheels "$EMBER_MEDIA/source/wheels" --exact-wheels
   ```

On Windows, use PowerShell with the same paths.

```powershell
python -B installer/package.py build "$env:EMBER_MEDIA\EmberOS.zip" --wheel-manifest "$env:EMBER_WHEEL_MANIFEST"
python -B -m zipfile -e "$env:EMBER_MEDIA\EmberOS.zip" "$env:EMBER_MEDIA\source"
python -B "$env:EMBER_MEDIA\source\installer\package.py" verify-media "$env:EMBER_MEDIA\source\wheels.sha256"
python -B "$env:EMBER_MEDIA\source\installer\package.py" install "$env:EMBER_INSTALL"
python -B "$env:EMBER_INSTALL\scripts\portable.py" setup --wheels "$env:EMBER_MEDIA\source\wheels" --exact-wheels
```

The archive includes the source payload, approved wheels, and `wheels.sha256`. Installation copies the source payload. The wheels stay on the extracted media for setup or repair. Setup checks the hashes in `wheels.sha256` on private copies. It ignores unlisted wheels.

Exact-wheel setup installs the supplied files with dependency resolution off. It checks the installed dependencies and required imports. Supply native Python with venv and pip separately. Include Tk in the native Python media for desktop use.

## Upgrade and removal

**Caution.** Stop all tasks and close all EmberOS clients before you change an installation.

1. Stop the service with Ctrl+C in its terminal.
2. Stop any registered Windows service that you use.
3. Back up the installation's configuration, data, models, and recovery files to authorized local media.
4. Extract the new package into a separate directory.
5. Set `EMBER_MEDIA` to the new media directory.
6. Run the upgrade from the new media.

   ```sh
   python -B "$EMBER_MEDIA/source/installer/package.py" upgrade "$EMBER_INSTALL"
   ```

   ```powershell
   python -B "$env:EMBER_MEDIA\source\installer\package.py" upgrade "$env:EMBER_INSTALL"
   ```

7. Run portable setup again with the local wheels for the new version.
8. Start the service and check the history and recovery records.

The upgrade writes only the files in the payload manifest. It preserves existing default JSON and TOML configuration. It uses a backup of each replaced file to recover from a file operation error. The `.emberos-update` directory prevents concurrent package changes.

If a process ends unexpectedly during an update, leave the service stopped. Keep the `.emberos-update/old` backup and the trusted media. Inspect the affected files and restore the prior files before you clear the update directory. Apply the upgrade again. A new installation uses a new directory.

Use the matching media to remove a portable installation after all clients and services stop.

```sh
python -B "$EMBER_MEDIA/source/installer/package.py" remove "$EMBER_INSTALL"
```

```powershell
python -B "$env:EMBER_MEDIA\source\installer\package.py" remove "$env:EMBER_INSTALL"
```

Removal keeps the configuration, data, models, logs, local dependencies, and files outside the payload. Keep those files for recovery or a future installation. Use the upgrade command with the retained configuration to reinstall in that directory.

## Windows installers

### Build the installers

Use the source directory and authorized local NSIS v3 or WiX v3 tools. Put the compiler on PATH or use its standard program directory. Set `$EmberPython` to the native Python 3.11 interpreter from base setup. Use a Python environment with Pillow and requests.

The builder creates the blue icon and the wizard bitmaps from the original artwork. The default build produces `dist\EmberOS-Windows-Setup.exe` with version `1.0.0`. Use `-Version` to set the three numeric parts of the version.

```powershell
.\installer\build_installer.ps1 -PythonExecutable $EmberPython
.\installer\build_installer.ps1 -Format WiX -PythonExecutable $EmberPython -Version 1.0.1
```

The default build directory is `dist`. Use `-OutputDirectory` to select a different local directory. Set a higher three-part MSI version for an upgrade. The two formats install for the current user. The default path is `%LOCALAPPDATA%\EmberOS`. Use one installer format for an installation.

### Local media manifest

Supply an approved SHA-256 list in UTF-8. Each line has the 64-digit SHA-256, two spaces, and the path of one file. Use forward slashes and paths relative to the manifest directory. Use each path once. Use the hashes from the trusted media records. Compare them with the files on the local drive.

Include the [portable base packages](../scripts/portable.py) and their dependencies for a portable archive.

Include every necessary wheel under `wheels/`. For a Windows EXE with local runtime media, also include the approved files under `python/`. The builder accepts files only from the manifest. Keep other files outside the manifest. The tool checks each listed hash, wheel metadata, and required paths.

Use independent files without links. The tool accepts local version identifiers with a plus sign.

For a Windows runtime, use a clean, relocatable native Python 3.11 layout. Include `python.exe`, `python311.dll`, `python3.dll`, and `LICENSE.txt`. Include the required standard library in `Lib` and native libraries in `DLLs`. Include the venv and ensurepip resources in `Lib`. Include the venv launcher in `Lib/venv/scripts/nt`. Include the native modules for ctypes, SQLite, and SSL.

Include Tk and its `tcl` resources for the optional Tk desktop. Include the required local runtime DLLs.

Exclude developer tools, virtual environments, installed site packages, caches, user files, and model packs. Include all dependencies of the [Windows base packages](#windows-exe) in the wheel set.

### Build the EXE with local runtime media

Use a disposable native Windows build profile with the same CPU architecture as the runtime. Use approved, local Python 3.11, Pillow, requests, and NSIS v3. Disable network access. Set `$OfflineManifest` to the approved media manifest. Set `$BuildOutput` to a private local directory outside the source tree. Select a new output file.

1. Check the manifest and its required resources.

   ```powershell
   & $EmberPython -B installer/package.py verify-media $OfflineManifest --windows
   ```

2. Build the EXE with the approved media.

   ```powershell
   .\installer\build_installer.ps1 -Format NSIS -PythonExecutable $EmberPython -OfflineManifest $OfflineManifest -OutputDirectory $BuildOutput
   ```

3. Check the SHA-256 of the completed EXE.

   ```powershell
   Get-FileHash -Algorithm SHA256 (Join-Path $BuildOutput 'EmberOS-Windows-Offline-Setup.exe')
   ```

The builder copies the listed files into a private temporary directory. It checks the executable and DLL architecture. It uses the relocated interpreter to test Python 3.11, the local standard library, venv, and pip. It runs the Windows setup and CLI help in a private source copy. It installs the exact wheel set with dependency resolution off. It checks the required imports and dependencies.

It checks the approved file hashes again before compilation. A failed check stops the build before compilation. The builder deletes the temporary files and keeps the completed EXE in the selected directory. The build with local runtime media requires native Windows. The standard NSIS script can also use a cross-platform NSIS compiler.

### Test the installers

1. Run the selected installer in a disposable Windows profile.
2. For the standard EXE, check offline setup and files-only installation in separate profiles.
3. For the EXE with local runtime media, check setup and deferred setup in separate profiles.
4. For the MSI or standard files-only installation, complete [manual setup](#manual-windows-setup).
5. Check the service with `.\scripts\windows\emberos.bat status`.
6. Check the CLI, Tk client, tray, and optional WPF client.
7. Stop the task and close the clients.
8. Stop the service.
9. Run an upgrade with the same installer format.
10. Check the configuration, history, recovery records, and optional model paths.
11. Run `desktop\remove-shortcuts.cmd` before removal if Windows setup created the WPF shortcuts.
12. Remove EmberOS through **Installed apps**.
13. Check that the installer shortcuts disappear and that the user data remains.

For the EXE, check the artwork at 100% and 150% display scale. Check keyboard access to both file selectors. Test an incomplete wheel set in a clean profile. Verify that setup reports failure and permits a retry. Check that `/S` does not start Python or PowerShell. Test that setup rejects an unrelated folder and a redirected package path.

For the EXE with local runtime media, use a clean target that has no external Python installation. Disconnect the network. Verify setup without Python or wheel path entry. Select files-only installation in another profile. Run the setup shortcut. Repeat with `/S`. Check that the installer starts no setup process.

Verify that the new virtual environment uses the retained local base. Upgrade a standard EXE installation with the offline EXE. Keep the configuration and previous media during the upgrade. Test a redirected media parent and a path that exceeds the installer limit. Check that the installer rejects these paths before file operations. Remove the package.

Verify that the local dependencies and retained media remain. Use a missing or hash-mismatched approved resource on the build host. Verify that no offline EXE appears.

If a background service remains after the clients close, use the Windows process controls after the task becomes idle. For repeatable tests, keep the service in its foreground terminal.

The NSIS uninstaller removes exact package files and empty package directories. The MSI preserves its permanent configuration component. Local dependencies and WPF build output remain in the installation directory.

## Native validation matrix

Run these checks on each authorized OS and architecture. Use a disposable local profile and actual project documents.

From a disposable source copy, run the native package regressions with the selected interpreter.

```sh
python -B -m unittest discover -s tests -p test_package.py -v
python -B -m unittest discover -s tests -p test_repository_guides.py -v
```

Keep real accounts, personal files, microphone input, and production desktop sessions outside automated tests.

| Check | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Package and install | Standard NSIS, NSIS with local runtime media, MSI, portable source and wheel kit | Portable source and wheel kit | Portable source and wheel kit |
| Clean CPU startup | Native Python, no accelerator packages, no models | Same check | Same check |
| Upgrade and removal | Both installer formats and portable removal | Portable upgrade and removal | Portable upgrade and removal |
| Path and exit codes | PowerShell, batch, WPF, paths with spaces | Portable launcher, paths with spaces | Portable launcher, paths with spaces |
| Desktop controls | Tk, WPF, tray | Tk, native menu or tray | Tk, X11 and Wayland menu or tray |
| Native access | UI Automation and current-user permissions | Accessibility, Input Monitoring, and screen permission | AT-SPI and compositor permissions |
| Voice | Local microphone permission, output, echo, Stop | Local microphone permission, output, echo, Stop | Local audio permissions, output, echo, Stop |
| Architecture | Native x86-64 and ARM64 Python and wheels | Native x86-64 and ARM64 Python and wheels | Native x86-64 and ARM64 Python and wheels |

### Native smoke procedure

1. Repeat the install with network access disabled.
2. Use a path with spaces and an unrelated current directory.
3. Check the CLI help and one quoted file path from the installed package.
4. Check that the CLI returns a failure for an invalid argument.
5. Check setup with an absent interpreter and an absent wheel directory.
6. Check desktop startup with absent Tk and absent launcher resources.
7. Restore the complete installation.
8. Run the [CPU evaluation](../benchmarks/README.md) on the native interpreter.
9. Check startup, resource use, idle model state, and loopback authentication.
10. Check the compact control, keyboard access, Pause, and Stop on an isolated desktop.
11. Run the native observation and permission checks in the [verification guide](verification.md).
12. Import only a verified local model pack and a compatible native runtime.
13. Check model-free denial, local inference, audio interruption, echo, and permission denial on authorized hardware.
14. Repeat the upgrade and removal checks with retained project data.
15. Record the OS, architecture, CPU limit, RAM, package inventory, test counts, and actual results.

Use approved recorded or live speech only in a separate authorized audio session. Check physical speech onset and speaker echo separately from software Stop. Report the actual network attempts and missing measures. See the [capability table](verification.md#evidence-and-gaps) for current evidence and gaps.

### Evidence gaps for the offline packages

- Windows requires a native test of the EXE with approved runtime media and a complete wheel set. Check x86-64 and ARM64 separately. A Linux NSIS build can verify the standard EXE inventory and resources. Native Windows setup, launch, upgrade, removal, and MSI checks remain necessary.
- macOS requires native checks with an approved wheel kit and Python for each supported architecture. Native Tk, tray, and permission checks remain necessary.
- Linux x86-64 passed a private test with 14 local wheels and Python 3.11. The archive excluded an unlisted wheel. Setup rejected a changed wheel before it created the environment. Installation, the CLI, upgrade, and removal passed. Other architectures and the native Tk desktop require separate tests.

Record the actual results for each platform. Report absent runtime media, wheels, tools, or native test hardware.
