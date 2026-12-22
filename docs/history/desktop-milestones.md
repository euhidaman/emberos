# Historical desktop milestones

This record preserves the desktop guide from commit `2d76dd4`. Commands and feature descriptions reflect their original phase.

For current instructions, see the [desktop guide](../../desktop/README.md) and the [verification guide](../verification.md).

# EmberOS desktop chat

EmberOS has a WPF client for Windows and a portable Tk client for Windows, macOS, and Linux. Both clients use the shared local agent API. The agent holds one pending confirmation. Open Details or Review preview to inspect the current proposal in the main panel.

## Windows shortcuts

In an existing working installation, double-click **desktop\install-shortcuts.cmd** once as the intended Windows user. Then double-click **EmberOS** on the Desktop or select it from Start. No PowerShell, SDK, or administrator access is required for these shortcuts. The project directory must be writable to build the two executables. New full setups also run the installer unless given -SkipShortcuts. Double-click **desktop\remove-shortcuts.cmd** to remove this installation's two links without removing files or stopping processes. Shortcut creation and removal run in the compiled C# host using Windows Shell; they do not import pywin32 into the embedded Python.

The installer uses the Windows .NET Framework compiler with C# 5 and the WPF resources. The project file also supports developer SDK builds. An SDK is optional.

The icon verifies the local agent API if it is ready. It waits for a backend that is in its startup period. Otherwise it starts **env\python-embed\python.exe** as the signed-in user, without a console. A connection timeout is checked against the local TCP listener table before it is treated as an occupied port. The launcher uses the Windows mutex API through ctypes, not pywin32. It does not elevate, start, stop, or change the Windows service. Leave an already-running startup to finish before opening another backend manually. The service and manual commands do not participate in the icon's lock.

**Closing chat leaves the backend running**, including one launched by the icon. A small message explains this after the WPF window closes. This avoids interrupting file operations and makes reopening faster. The backend continues to use memory. Use the backend under the signed-in Windows account. A managed Windows service requires the same account and a loaded user profile. System service accounts cannot provide the interactive user API. Use the foreground service or the shortcut for routine use.

Launcher diagnostics, including the first port probe and the exact Python executable used to spawn the backend, are in **%LOCALAPPDATA%\EmberOS\logs\launcher.log**. Backend startup output is in **%LOCALAPPDATA%\EmberOS\logs\backend-startup.log**. Service and model logs remain under **logs** in the project. The manual Windows test procedure is in WINDOWS-VERIFY.md.

For the original client-only path, start the backend yourself and run **desktop\launch.cmd**. The 20261210 version passed this check on Windows. The current WPF build still requires a native check.

## What to check on screen

1. Open the client. Check rounded edges, readable text, and the dark background on your Windows theme. The client requests Mica when DWM supports it and otherwise uses a soft-blue gradient. Drag the title bar, resize, maximize, restore, minimize, restore from the taskbar, then close and reopen. Check at your usual display scaling.
2. Choose **Check RAM**. Check the static activity indicator and the verified task state after a reply. Check the color and wrapping of both chat bubbles.
3. Choose **Choose folder…**. Test Up, double-check the selected path, enter a path with spaces, and try an unavailable path. Cancel should close the picker without sending a request. **Use this folder** should request a preview.
4. In the preview, check every source and destination, type icons, long path wrapping, and the two buttons. Confirm and Cancel must only act on the current preview. Scroll up to check older previews have no active buttons.
5. Choose **Undo…**. Review the prompt and confirm. If the service is stopped, a query should show a readable error and re-enable input. Use the Tk client with a Tk-capable Python installation. Use the native window controls to minimize and restore.


## Optional local voice

Windows, macOS, and Linux are product targets. The WPF client remains a Windows option. The portable Tk client uses the same local audio process and task controls.

Voice has a CPU path. The service starts without speech packs, audio packages, or a GPU. The audio process starts when you select a voice control. The service does not open audio devices.

Select **Talk** for push-to-talk. The audio process aborts its output and requests a task pause before it opens the microphone. It uses the device clock to allow a 200 ms quiet period after output.

Select **Listen** for one voice request with no reply output. The process binds the request to the current task. It requests pause when it detects speech. The process does not request pause if the capture ends with no speech.

Select **Read & listen** to permit one voice request during local reply output. This optional mode requires SpeexDSP, PortAudio, and both local packs. The process uses separate native input and output streams. It sends actual render samples to a CPU echo filter. It uses the device timestamps to align the render and capture frames. The process cancels new render blocks at speech onset. It requests a task pause and aborts the output queue before recognition. The microphone stays open until the request ends.

Use Talk if the echo filter, device clock, or simultaneous streams are unavailable. The echo filter and energy detector require tests with authorized recordings. The detector uses 20 ms frames and two consecutive frames above its energy threshold. The capture limit is 10 seconds. The detector ends a request after 500 ms of quiet. The optional reply output can end early at the capture limit. Use Read reply to hear the complete reply.

The process uses the default PortAudio devices unless you select devices. It checks the sample rates. It converts capture samples to 16 kHz for recognition. Read & listen requires a common mono rate of 8 to 48 kHz. The echo reference retains a maximum of 32 render blocks. Capture and output buffers have fixed limits. The filter uses a 300 ms tail.

### Local packs

Use Python 3.11. Use a Python installation with Tk for the portable desktop. Use the local PortAudio library for the audio adapters. Select CPU wheels and packs for the architecture and OS of your computer.

The recognition adapter uses the Sherpa-ONNX streaming transducer API. The speech adapter uses the Piper 1.2 API and the CPU provider of ONNX Runtime. Each adapter requests one inference thread. Each voice request loads its model when necessary and releases the model after the request.

The service and CLI require the basic local dependencies. Install them from an authorized offline wheel directory. Use an environment in the ignored `env/` directory or another user-owned directory.

**Windows**

1. Use the Python interpreter from the Windows installation.
2. Install the optional voice packages from your local wheel directory.
3. Use a Tk-capable Python interpreter for the portable client.

```cmd
env\python-embed\python.exe -m pip install --no-index --find-links "%VOICE_WHEELS%" sounddevice sherpa-onnx "piper-tts==1.2.0"
```

**macOS and Linux**

1. Use a Python 3.11 installation with Tk.
2. Create a virtual environment.
3. Install the local wheels.
4. Install the native PortAudio library from an authorized local package if the Python wheel does not supply it.

```sh
python3.11 -m venv env/venv
env/venv/bin/python -m pip install --no-index --find-links "$VOICE_WHEELS" requests click rich prompt-toolkit psutil
env/venv/bin/python -m pip install --no-index --find-links "$VOICE_WHEELS" sounddevice sherpa-onnx "piper-tts==1.2.0"
```

The wheel directory must contain the dependencies for the selected platform. The audio adapters do not fetch packages or models. Check the availability of CPU wheels for x86-64 and ARM64 before installation.

Copy the compatible ASR and TTS files to local directories. Use a 16 kHz streaming transducer with 80 feature dimensions. Keep the original Piper configuration that matches the voice.

```text
models/voice/asr/tokens.txt
models/voice/asr/encoder.onnx
models/voice/asr/decoder.onnx
models/voice/asr/joiner.onnx
models/voice/tts/voice.onnx
models/voice/tts/voice.onnx.json
```

Set `voice_asr_path` and `voice_tts_path` to use different local directories. Use `config/default.json` or the `[voice]` section of `config/emberos.toml`. Use absolute paths or paths relative to the project. Set `voice_input_device` and `voice_output_device` to the PortAudio device names if necessary. Leave these values empty to use the default devices. Run the local Python interpreter with `-m sounddevice` to list devices on the target computer.

For Read & listen, install a compatible CPU build of SpeexDSP from an authorized local package. The process searches for the native SpeexDSP library. Set `voice_echo_library` to the path of the DLL, dylib, or shared library if the system search fails. Leave this value empty for automatic search. Match the architecture of the Python interpreter. No SpeexDSP library is necessary for Talk, Listen, or Read reply.

Text requests remain available if a voice pack is absent and a verified language model is present. The client reports an unavailable voice capability if a required package, pack, or device fails.

### Voice controls

1. Select **Talk**, **Listen**, or **Read & listen**.
2. Wait until the microphone status says **Microphone on**.
3. Speak one request.
4. Select **Mute microphone** to cancel the request if necessary.
5. Review the recognized speech and result.

Select **Cancel voice request** during setup or recognition. The microphone closes before recognition starts. The recognizer receives PCM in 100 ms blocks through the streaming API. The read-only transcript appears in the WPF and portable clients. A new voice request or text query clears this view. Audio data stays in memory. The standard local chat history rules apply to text that the client sends.

Use ordinary language for speech requests. The local interpreter uses the same policy for recognized speech and text. Speech onset holds an active task before recognition.

An idle task accepts the recognized text through the language API. If a task remains active, its executor is busy. The client retains the transcript and leaves that task paused. Stop the task, then send the transcript.

Speech onset cancels the approval for the observed preview. A new preview requires a new approval. Select Confirm or Cancel in the review panel. Use the manual Stop, Pause, Resume, and Mute controls.

Select **Read reply** for local speech output of up to 400 characters. Select **Silence** to stop that output. Select **Talk** to interrupt speech output and start a voice request. Press Escape twice to mute audio and request Stop. The Stop button remains visible. The audio process exits if it cannot release a native device.

Review the transcript and result. Use the approval controls for file effects. Silence or unavailable inference leaves an interrupted task paused.

Use the CLI for one push-to-talk request. Add `--listen` to request pause at speech onset. Press Ctrl+C to mute. The CLI submits the transcript if the service is idle. If a task is active, stop it before you send the transcript.

```sh
python -m emberos.cli talk
python -m emberos.cli talk --request-id TASK_ID
python -m emberos.cli talk --listen --request-id TASK_ID
```

### Native smoke tests

Run the tests on an authorized computer with disposable copies of actual project files. Use an authorized microphone and output device. Use the OS permission prompts. Respect a denial of permission.

**Windows**

1. Start the local service with the installed Python interpreter and `-m emberos.service`.
2. Start the WPF desktop with `desktop\launch.cmd`.
3. Repeat the voice control checks in the portable client with a Tk-capable interpreter and `-m emberos.gui`.

**macOS**

1. Start `env/venv/bin/python -m emberos.service` in a terminal.
2. Start `env/venv/bin/python -m emberos.gui` in a second terminal.
3. Check the microphone permission in the OS prompt when you select Talk.

**Linux**

1. Start `env/venv/bin/python -m emberos.service` in a terminal.
2. Start `env/venv/bin/python -m emberos.gui` in a second terminal.
3. Check the default device and permitted native audio path on your desktop.
4. Check window movement with the compositor.

Repeat these checks on each OS.

1. Start the client with no speech packs.
2. Select Talk and check the unavailable state.
3. Verify the manual task controls. Verify the unavailable state if no language model is present.
4. Select the local speech packs.
5. Request a preview for a disposable folder.
6. Select Talk during an active task.
7. Check the pause state before the microphone opens.
8. Select Stop or press Escape twice.
9. Check that no new file effect starts after Stop.
10. Check that the task cannot resume.
11. Request Undo and compare the restored bytes with the original copies.
12. Select Read reply for a non-private result.
13. Select Talk before the reply ends.
14. Check that the output stops before capture.
15. Select Mute during capture and during recognition.
16. Check that no late recognition result changes the task.
17. Deny microphone permission and check the unavailable state.
18. Check the CLI Talk and Listen commands.
19. Select Listen during an active task.
20. Check that the task stays active before speech.
21. Speak a request.
22. Check that the task pauses before recognition.
23. Select Listen with a preview open.
24. Speak a correction.
25. Check that the old preview cannot receive approval.
26. Check that the interpreter requires a new preview.
27. Check the exact revised preview before approval.
28. Check the read-only transcript.
29. Select Read & listen without SpeexDSP.
30. Check the unavailable state and use Talk.
31. Select Read & listen with a compatible SpeexDSP library.
32. Interrupt the reply with Talk.
33. Check that playback stops and capture stays open until the request ends.
34. Check that reply echo cannot resume a paused task.
35. Mute during reply output and check that both devices release.

Use actual monotonic timestamps and authorized audio for latency measurements. Report the speech onset to pause time, detection to silence time, and manual Stop acknowledgement time separately. The initial goals are 150 ms to pause and 30 ms to silence.

## Local policy and API access

The service uses IPv4 loopback. An unauthenticated `GET /health` returns only `{"status": "ok"}`. All other API routes require the current user's credential. Clients check the listener proof before they send credentials or queries. The service rejects browser origins and non-loopback Host headers.

The service stores a new credential for each listener. The current OS account is the principal for the API. Other applications under that account can use the credential. The service removes the credential file during a normal shutdown.

| Platform | Runtime directory |
| --- | --- |
| Windows | `%LOCALAPPDATA%/EmberOS/runtime` |
| macOS | `~/Library/Application Support/EmberOS/runtime` |
| Linux | `$XDG_RUNTIME_DIR/emberos` if available, or `~/.local/state/emberos/runtime` |

An explicit `EMBEROS_RUNTIME_DIR` selects a user-owned directory. Use the same value for each client and the service. DPAPI protects the Windows credential. On POSIX systems, the directory must have mode 0700 and the credential file must have mode 0600.

The service has one capability registry. The interpreter gets capability groups and exact schemas from this registry. It accepts a structured answer, clarification, group request, or plan.

Each plan step has a unique ID, earlier dependencies, a registered tool, and typed arguments. The service validates the complete plan before an effect. It rejects unknown tools, invalid values, and stale targets. It checks each target again at the execution boundary.

The authenticated `/query` route accepts language only. The authenticated `/operations` route accepts explicit program steps. The authenticated `/approval` route requires a decision, approval token, preview request ID, and preview generation. An approval expires after 300 seconds. A model reply cannot approve a plan.

Use `emberos tools` to inspect the available schemas. Use `emberos approval` with the exact fields that the CLI displays. Use the desktop review panel for approvals.

Each registry permit identifies one job and its generation. The pending preview identifies its original job. After the user approves the preview, the service issues permits for the approval request. A file preview identifies the selected paths and their observed state. The policy rejects a changed target, a canceled preview, or a replayed approval. For a task removal, the preview lists the exact task IDs. A later task cannot enter that removal plan.

Model text cannot run a shell. The application catalog uses installed native app records. A launch requires the exact installed application ID and a current target identity. Native window and clipboard operations require permission and identity adapters. The service performs no passive desktop or clipboard observation at startup.

The previous `confirm_destructive` configuration remains readable. The required approval policy applies to all values of that setting.

### Local policy smoke checks

Use a disposable copy of the project. Use the current user's installed Python 3.11 interpreter. Set no model paths to live packs.

**Windows**

```powershell
& .\env\python-embed\python.exe -B -m unittest discover -s tests -p test_policy.py -v
& .\env\python-embed\python.exe -B -m emberos.service
```

Use a second terminal to run `desktop\launch.cmd` or the CLI query command. Check the DPAPI credential for the signed-in user.

**macOS and Linux**

```sh
env/venv/bin/python -B -m unittest discover -s tests -p test_policy.py -v
env/venv/bin/python -B -m emberos.service
```

Use a second terminal to run the portable client or the CLI query command. Check the private runtime directory and file permissions.

Repeat these checks on each OS.

1. Request a directory list for the disposable copy with a typed program operation.
2. Request an exact move or delete preview.
3. Inspect the target paths.
4. Cancel the preview.
5. Check that all original bytes match.
6. Request a new preview.
7. Approve the new preview.
8. Request Undo.
9. Compare the restored bytes.
10. Check Stop and status during an active task.
11. Repeat the startup with no model pack.

The automated policy suite uses actual loopback services and copies of project files. It checks denied requests, listener identity, malformed proposals, expiry, concurrent approval, and file recovery.

### Evidence and gaps

| Capability | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Current-user API and listener proof | DPAPI and WPF native checks pending | Native check pending | Real loopback and POSIX permission checks passed |
| Typed program policy and separate approvals | Native check pending | Native check pending | Real loopback and file effects passed |
| Language interpretation with a verified pack | Unverified | Unverified | Unverified |
| Installed application discovery and launch | Unverified | Unverified | Headless unavailable path only |
| Shared task control and preview cancellation | Native test pending | Native test pending | Real loopback checks passed |
| File recovery | Native test pending | Native test pending | Real file effects, process exits, and exact job recovery passed |
| Voice process and absent packs | Native test pending | Native test pending | Actual Python process and CLI checks passed |
| Desktop voice controls | XAML resource check passed. WPF runtime unverified. | Tk runtime unverified | Tk runtime unverified |
| CPU capture, output, and rate conversion | Unverified | Unverified | Unverified |
| CPU Sherpa-ONNX and Piper packs | Unverified | Unverified | Unverified |
| Acoustic echo cancellation | Native audio unverified | Native audio unverified | Native filter lifecycle passed. Acoustic effect unverified. |
| ARM64 execution | Unverified | Unverified | Unverified |
| Native permission checks | Unverified | Unverified | Unverified |
| Tray or menu access | Native test pending | Source check passed. Native test pending. | Source check passed. Native test pending. |
| Compact task control | WPF XML and source checks passed. Native test pending. | Tk source check passed. Native test pending. | Tk source and loopback checks passed. Native window test pending. |

The phase 03 Linux integration checks use Python 3.11.4 on x86-64. The kernel is `5.14.0-741.37.1.el9_9.0.1.x86_64`. This interpreter has no sounddevice, Sherpa-ONNX, Piper, or Tk packages. The installed SpeexDSP library initialized and released a 16 kHz filter. No test supplied audio to the filter or opened a device. No test started a model or the desktop monitor.

All 76 regression tests passed in each of three runs. The suite includes 26 voice checks and 50 other regression checks. The older fixture-based tests remain in the suite. The real loopback tests used disposable copies of project files. They checked speech onset at the control boundary, mute, Continue, correction, new approval, and byte recovery. A text check rejected a resume command from reply text. The acoustic echo path remains unverified.

The second run used 2 CPU cores, a 4 GiB address-space limit, hash seed 17, and UTC. The third run used the same limits, hash seed 31, the America/Toronto time zone, and reverse test order. Its Python thread switch interval was 1 ms. The Python syntax and XAML resource checks passed. No WPF compiler was available.

A separate process check used the same CPU and address-space limits. The process used no model packs. The source size includes the configuration, platform module, CLI, and three voice modules, plus the package initializer.

| Measurement | Observation |
| --- | --- |
| Startup to Mute acknowledgement | 115.12 ms |
| Idle interval | 2.0 s |
| Idle CPU | 0 ticks at 100 ticks/s |
| Idle resident memory | 21,992 KiB |
| Peak resident memory of the process | 21,992 KiB |
| Size of the copied voice program source | 89,635 bytes |
| Mapped audio, inference, and accelerator libraries | None from the checked list |
| Text Stop acknowledgement, standard run | 0.72 ms |
| Text Stop acknowledgement, constrained run | 0.39 ms |
| Text Stop acknowledgement, reverse run | 0.37 ms |

Speech onset to pause, detection to acoustic silence, and spoken Stop acknowledgement have no measurements. The source size excludes installed Python and native libraries. Full installation size, model memory, and native device behavior remain unverified. The 2-core and 4 GiB limits are engineering targets for the complete assistant.

The shared platform module selects the current Python interpreter on macOS and Linux. It selects an installed Windows runtime when available. The audio process uses the interpreter of its Python client. The service has a foreground entry point on all three systems. The inference manager selects the native server executable for the current OS. Windows service registration requires Windows and pywin32. The service imports those native APIs only on Windows. The task engine uses cooperative action boundaries. Atomic effect admission across all platform actions and native input release require later verification. Broader native actions and complete native packaging remain dependencies for later phases.


### Prior phase 04 native Linux observations

The native policy check used Python 3.11.4 on Linux x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The service had CPU affinity for two cores and a 4 GiB address-space limit. The interpreter had requests, Click, and Rich. It had no psutil, prompt-toolkit, or Tk.

A constrained run of 94 tests passed before the final compatibility changes. A separate process used the normal service and CLI entry points. No model packs or native audio or desktop devices were in use.

| Measurement | Observation |
| --- | --- |
| Startup to authenticated status | 227.91 ms |
| Initial resident memory | 42,556 KiB |
| Idle CPU over 2.0 s | 0 ticks |
| Owned model child processes | 0 |
| Discard preview acknowledgement | 0.50 ms |
| Actual approval expiry check | 300.103 s, HTTP 409 |
| Peak resident memory after expiry | 44,564 KiB |
| Copied source and runtime files | 888,725 bytes |

The disk value includes the disposable source, test logs, and service data. It excludes installed dependencies and model packs. The service exited with code 0. The credential file was absent after shutdown. The protected file retained its original bytes after the expired approval.

Native Windows and macOS execution, desktop permission prompts, live model classification, accelerator fallback, ARM64, and acoustic performance remain unverified. Native input release and atomic filesystem effect admission remain later dependencies. The policy protects the API within the current user account. The model runtime requires its own access isolation in phase 06.


The policy suite before the compatibility repair passed 96 tests in each of three runs. It preserves the 76 earlier checks and adds 20 policy checks. Two runs used the two-core and 4 GiB limits. The runs used hash seeds 17, 31, and 83. The time zones were UTC, America/Toronto, and Europe/Paris. The last run used reverse test order and a 1 ms Python thread switch interval.

A final constrained standalone check reached authenticated status in 246.96 ms. The normal CLI directory query passed. The service exited with code 0 and removed its credential.

The reviewed edge-case runs measured text Stop acknowledgement at 1.41 ms, 0.57 ms, and 0.61 ms. These observations give no acoustic latency measurement. Python syntax and desktop XML checks passed. The Linux host has no WPF, Mono, .NET SDK, or PowerShell compiler.

### Prior phase 04 compatibility repair

The host CPU check requires the constant loopback health response. The repair permits this response without a credential. The service still requires credentials for task status, queries, approvals, and controls. An unrelated registry job could use an approval for an earlier job. The repair binds each registry permit to its exact job and generation.

All 98 tests passed in each of four runs with zero skips. The suite includes the 76 prior regression checks and 22 policy checks. The older fixture tests remain separate from the real policy evidence. Three runs used two CPU cores and a 4 GiB address-space limit. They used different hash seeds, time zones, test orders, and thread switch intervals. Python syntax and desktop XML checks passed.

The host CPU check passed without changes to its script. It used Python 3.11.4 on Linux x86-64 and kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The configuration selected one inference thread and zero GPU layers. The check restored five copied project files and compared their original bytes. The total check took 451.09 ms, with peak resident memory of 35,328 KiB.

A separate constrained process check used the normal service and CLI commands in a disposable copy. The service had no model packs. The CLI directory query passed. A file deletion required approval, a replay returned HTTP 409, and Undo restored the original file. All five project files matched their original bytes.

| Measurement | Observation |
| --- | --- |
| Startup to authenticated status | 254.08 ms |
| Initial resident memory | 42,736 KiB |
| Idle CPU over 2.0 s | 0 ticks at 100 ticks/s |
| Owned model child processes | 0 |
| Peak resident memory | 45,756 KiB |
| Copied project and runtime files | 1,018,274 bytes |
| Text Stop acknowledgement across four suite runs | 0.55–1.13 ms |

The process exited with code 0 and removed its API credential. The disk measurement excludes installed dependencies and model packs. The native Windows and macOS checks remain unverified. ARM64, GPU fallback, acoustic latency, live model execution, and native desktop permissions remain unverified. The 2-core and 4 GiB resource limits remain engineering targets.


## File recovery and crash checks

The CLI, WPF, and portable desktop use the same service recovery path. No model pack or accelerator is necessary. The journal records the original and output identities, paths, digests, job ID, and state.

| State | Meaning |
| --- | --- |
| `staging` | The service prepares data for the action. |
| `prepared` | The record exists before the public file effect. |
| `committed` | The service verifies the result. |
| `undoing` | The service starts an approved recovery action. |
| `undone` | The service verifies the recovery result. |
| `aborted` | The service finds no public file effect. |
| `uncertain` | The service cannot prove a complete effect or recovery. |

The service reconciles incomplete records from the actual file state. It blocks repeat effects on an uncertain path. An approved Undo can restore an exact displaced original when the public path is vacant. Other uncertain records require manual review.

New output uses a private stage on the target volume. For replacement and deletion, the stage retains the original file identity. The journal also retains a verified copy of the original. Ordinary Undo removes an unchanged new output or restores the retained original. Directory recovery checks directory identity and removes only empty directories.

The data limit is 1 GiB by default. The record limit is 4,096. The storage check includes retained file data and staged output. Output preparation can use more disk space before the final size check. If a process exits during preparation, a retained stage can require manual review. The service refuses publication when the size exceeds the limit.

At startup, the service removes eligible terminal records after the configured retention period. It preserves uncertain, active, legacy, and altered backups. The CLI displays the backup and stage paths. Use the instructions in the [user guide](../../USER_GUIDE.md) for manual recovery.

### Native smoke tests for recovery

Use Python 3.11 on each target system. Use a disposable copy of the project and keep the local model packs absent.

1. Run `python -B -m unittest discover -s tests -p test_recovery.py -v`.
2. Run `python -B -m unittest discover -s tests -v`.
3. Start the service with `python -B -m emberos.service`.
4. Use the CLI or native desktop to approve a copy or document write on a project copy.
5. Restart the service.
6. Run `emberos recover --job-id JOB_ID`. Approve the preview.
7. Compare the recovered files with their original bytes.
8. Record the OS, architecture, filesystem, test count, and any native failures.

The native atomic rename refuses a destination that exists. Linux uses `renameat2`, macOS uses `renamex_np`, and Windows uses `os.rename`. Cross-volume moves and filesystems without the necessary exclusive rename can fail. The service retains the journal for review. The native Windows and macOS permission paths require checks. ACL preservation for replacement files and power-loss durability require native evidence.

### Prior phase 05 native Linux observations

The final suite passed 128 tests in each of four runs, with zero skips. It retains all 98 earlier tests and adds 30 recovery and policy tests. Three runs used disposable project copies, two CPU cores, and a 4 GiB address-space limit. They used hash seeds 17, 31, and 83. The time zones were UTC, America/Toronto, and Europe/Paris. The last run used reverse test order and a 1 ms Python thread switch interval.

The new tests use actual project files, real loopback services, and real child process exits at journal boundaries. They cover partial effects, capacity limits, journal contention, stale approval, file conflicts, and exact job recovery. The older fixture-based tests remain in the suite.

A separate constrained process check used Python 3.11.4 on Linux x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The temporary copies used overlayfs. The configuration selected one inference thread and zero GPU layers. Two service starts used the normal CLI and service entry points. The check reused an API request ID after restart and verified distinct recovery job IDs.

The check compared six copied project files with their original bytes after exact job recovery. Linux checks used the actual exclusive rename. A separate check preserved both names from an incomplete legacy link operation. The service check also verified a 256 by 256 pixel PNG from the existing project icon. Both services exited with code 0 and removed their local API credentials.

| Measurement | Observation |
| --- | --- |
| Startup to authenticated status | 224.16 ms and 203.90 ms |
| Initial resident memory | 43,084 KiB and 43,096 KiB |
| Peak resident memory | 48,752 KiB and 43,744 KiB |
| Idle CPU over 2 seconds | 0 ticks for each service at 100 ticks/s |
| Model state and child processes | Stopped, 0 child processes |
| Approved file effects and recovery | 2.96–74.83 ms per approval |
| Text Stop acknowledgement across four suite runs | 0.54–1.10 ms |
| Recorded actions before recovery | 7 |
| Journal file data before recovery | 69,742 bytes |
| Copied project and runtime files | 1,109,076 bytes |

The disk value excludes installed dependencies and model packs. The two-core and 4 GiB limits remain engineering targets. Pillow was present. The PDF and DOCX libraries were absent. Native Windows and macOS behavior, ARM64, live models, GPU fallback, desktop permissions, acoustic latency, and native PDF, DOCX, and FFmpeg output remain unverified.

## Offline model packs

Windows, macOS, and Linux use the same catalog, model import, and runtime trust checks. Startup and manual program controls use no model weights. CPU execution is the default. The service uses no GPU detector during startup.

### Install from local media

Use a user-owned copy of EmberOS. Stop the local service before setup. Use Python 3.11 and a local wheel directory for the correct OS and CPU architecture.

**Windows**

Install Python 3.11 from local media or use the existing EmberOS interpreter. Use the native Python build for your computer. Supply an authorized wheel directory.

```powershell
.\setup.ps1 -OfflineWheels $env:EMBER_WHEELS -CpuOnly
```

The setup script uses the existing embedded Python or creates `env/venv`. Use `-PythonExecutable` to select an installed interpreter if Python is absent from PATH. It installs dependencies from local wheels. It does not elevate its permissions. Use the interpreter that setup selected for the commands below.

**macOS and Linux**

Install Python 3.11 with Tk from a local OS package or distribution. Run these commands from the project directory.

```sh
python3.11 -m venv env/venv
env/venv/bin/python -m pip install --no-index --only-binary=:all: --find-links "$EMBER_WHEELS" requests click rich prompt-toolkit psutil
```

The native Windows and macOS process checks require `psutil`. Windows also requires `pywin32` for its runtime file permissions and process limits. Linux uses its native process interfaces.

The source archive and Windows package definitions include the installed catalog and Python source. They exclude acquired model weights, runtime executables, and local trust approvals. Run setup with local wheels after package installation. Native installer tests remain pending.

### Publisher catalog

The version 1 catalog resides in `emberos/model_catalog.json`. It contains the publisher repository, immutable revision, filename, byte count, SHA-256, license, runtime, and role. The service reads this installed catalog. A model pack cannot supply its own trust metadata.

| Family | Publisher repository | Bytes | License | Required runtime |
|---|---|---:|---|---|
| `needle-3` | `Cactus-Compute/needle3` | 35,335,380 | Apache-2.0 | Cactus |
| `bonsai-1.7b` | `prism-ml/Bonsai-1.7B-gguf` | 248,302,272 | Apache-2.0 | llama.cpp with Q1_0 support |
| `smollm2-360m` | `HuggingFaceTB/SmolLM2-360M-Instruct-GGUF` | 386,404,992 | Apache-2.0 | llama.cpp |
| `qwen3-0.6b` | `Qwen/Qwen3-0.6B-GGUF` | 639,446,688 | Apache-2.0 | llama.cpp |
| `bonsai-2-2b` | `prism-ml/Ternary-Bonsai-2-2B-gguf` | 546,689,504 | Apache-2.0 | llama.cpp with Q2_0 support |
| `bitnet` | `microsoft/bitnet-b1.58-2B-4T-gguf` | 1,187,801,280 | MIT | BitNet |

The publisher repository and revision identify the source for each model. Retain the publisher license text, copyright notices, and attribution notices with the original release materials.

For Apache-2.0 redistribution, supply the license text and applicable NOTICE file. Retain applicable copyright, patent, trademark, and attribution notices. Identify modified files if you distribute modifications. Follow the license terms for trademarks and patents. For MIT redistribution, include the original copyright and permission notice with copies or substantial portions of the model.

The supplied catalog metadata contains license identifiers. Obtain the complete publisher notices with the corresponding immutable revisions. Keep runtime and native library licenses with their separate release materials. EmberOS distributes the catalog metadata without model weights or native runtime binaries.

### Import and verify model data

Use the selected Python interpreter from the project directory. On Windows, use `env\venv\Scripts\python.exe` or the existing embedded interpreter. On macOS and Linux, use `env/venv/bin/python`.

1. List the publisher catalog.
2. Obtain the exact catalog file on local media with its publisher license materials.
3. Verify the file against the catalog.
4. Import the file into the configured model pack directory.
5. Approve a compatible native release separately.

Set `EMBER_MODEL_FILE` to the exact file on the local media. Use its canonical path. Set `EMBER_MODEL_FAMILY` to its catalog family.

```powershell
$EmberPython = ".\env\python-embed\python.exe"
if (-not (Test-Path $EmberPython)) { $EmberPython = ".\env\venv\Scripts\python.exe" }
& $EmberPython -B -m emberos.model_packs catalog
& $EmberPython -B -m emberos.model_packs verify $env:EMBER_MODEL_FAMILY $env:EMBER_MODEL_FILE
& $EmberPython -B -m emberos.model_packs install $env:EMBER_MODEL_FAMILY $env:EMBER_MODEL_FILE
```

```sh
env/venv/bin/python -B -m emberos.model_packs catalog
env/venv/bin/python -B -m emberos.model_packs verify "$EMBER_MODEL_FAMILY" "$EMBER_MODEL_FILE"
env/venv/bin/python -B -m emberos.model_packs install "$EMBER_MODEL_FAMILY" "$EMBER_MODEL_FILE"
```

The import copies only the catalog file. It checks the filename, byte count, SHA-256, and file identity. It rejects symbolic links, hard links, and path traversal. GGUF files also require a valid header and bounded metadata. The verifier reports the actual GGUF architecture and file type.

The import publishes the verified copy as a read-only file. It uses the directory `models/packs/FAMILY` by default. The catalog supplies the filename. An existing valid import stays available. An invalid or writable import requires a fresh import to a vacant model pack directory.

Needle 3 uses the native `.cact` data format and the pinned Cactus 4.2.2 CPU library. Use the separate `install-cactus` command to import its local wheel. See the [Needle acceptance instructions](#phase-06-needle-evidence-and-offline-acceptance). A GGUF text runtime accepts text model packs only.

SmolLM2 and Qwen3 use standard llama.cpp text releases. Bonsai needs a release with explicit Q1_0 or Q2_0 support. BitNet needs a compatible BitNet release. The service also checks the configured legacy BitNet file against the same catalog. Its former executable search paths and unsigned packs confer no runtime trust.

### Approve a native CPU release

The release maintainer must verify the native runtime on the target OS, CPU instruction set, and exact catalog model. Use a CPU-only build without mandatory accelerator libraries. Use a baseline build for the supported CPU. Check the actual instruction requirements before approval.

The release must support the model architecture, tensor format, chat template, context, and server API. For Bonsai, confirm the corresponding quantization support explicitly. Check the actual model response and memory use. The source revision alone cannot establish native compatibility.

Obtain the native release, its license materials, and its verified `runtime.json` manifest through a trusted release process. Obtain the SHA-256 of that manifest through an independent trusted source. A digest from the same untrusted media cannot establish executable trust. No approved native release digest is supplied with EmberOS in this milestone.

The trusted release manifest uses the following fields.

| Field | Required value |
|---|---|
| `version` | Integer `1` |
| `runtime` | `llama.cpp`, `llama.cpp-q1_0`, `llama.cpp-q2_0`, or `bitnet` |
| `backend` | `cpu` or `cuda` |
| `revision` | Immutable runtime source commit (40 lowercase hexadecimal characters) |
| `os` | `windows`, `macos`, or `linux` |
| `arch` | `x86_64` or `arm64` |
| `files` | Object with flat native filenames and their exact `bytes` and `sha256` values |
| `models` | Object keyed by catalog family with exact model support records |

The server filename is `llama-server.exe` on Windows or `llama-server` on macOS and Linux. Include every required non-system native library in `files`. Use the correct native library suffix. The runtime must resolve its dependencies from its release directory or the trusted OS libraries.

Each model support record contains the following fields.

| Field | Required value |
|---|---|
| `sha256` | Exact model digest from the installed publisher catalog |
| `architecture` | Actual GGUF `general.architecture` value |
| `file_type` | Actual GGUF `general.file_type` integer or JSON `null` if absent |
| `memory_mib` | Verified upper estimate for the configured context and thread limits |
| `device_memory_mib` | Required device memory in MiB for CUDA releases only |

Use the output from the model verifier to identify the GGUF metadata. Obtain memory and compatibility evidence from a permitted native model run. File size alone cannot establish the required memory or model quality.

The native server must accept the model, loopback, context, thread, batch, slot, GPU layer, and API key file arguments. It must provide `/health` and `/v1/chat/completions`. It must reject unauthenticated completion requests. The release must use the server process for inference without child processes.

**Caution.** The runtime approval permits native code execution on your computer. Use only a release that you trust. Keep the independent manifest digest separate from the model pack.

1. Set `EMBER_RUNTIME_RELEASE` to the native release directory on local media.
2. Set `EMBER_RUNTIME_SHA256` to the independently trusted manifest digest.
3. Run the explicit approval command.
4. Check that the command succeeds before you start the service.

```powershell
& $EmberPython -B -m emberos.model_packs install-runtime $env:EMBER_RUNTIME_RELEASE --sha256 $env:EMBER_RUNTIME_SHA256
```

```sh
env/venv/bin/python -B -m emberos.model_packs install-runtime "$EMBER_RUNTIME_RELEASE" --sha256 "$EMBER_RUNTIME_SHA256"
```

The command verifies the manifest digest, OS, CPU architecture, executable format, file sizes, and file digests. It copies only the listed native files. It does not execute them. It records the approved digest in the private installation directory `data/model-runtimes`.

The service accepts only releases with an approval record in this directory. Language-driven file operations cannot change the approval files or installed catalog. The same OS user controls the local installation and its trust records.

The Windows setup also accepts local BitNet data and release files.

```powershell
.\setup.ps1 -OfflineWheels $env:EMBER_WHEELS -CpuOnly -InstallBitNet -BitNetModel $env:EMBER_MODEL_FILE -RuntimeDirectory $env:EMBER_RUNTIME_RELEASE -RuntimeSha256 $env:EMBER_RUNTIME_SHA256
```

The legacy `-RebuildBitNet` option reports the requirement for a separately verified native release. No setup command downloads weights or builds from an unpinned remote source.

### Configuration and resource limits

Set these fields in `config/default.json` or the `[llm]` section of `config/emberos.toml`.

| Field | Default and purpose |
|---|---|
| `model_family` | `auto` can select Needle for an independent bounded request. Text packs follow compatible pack size. |
| `model_pack_dir` | `models/packs` |
| `model_timeout_seconds` | 120 seconds for file checks, startup, and inference |
| `model_memory_mib` | 3,072 MiB for the model process |
| `context_size` | 4,096 tokens |
| `max_tokens` | 512 tokens for each reply |
| `threads` | Automatic. Use at most two available cores by default |
| `gpu_mode` and `gpu_layers` | `cpu` and `0` |

An explicit family restricts model selection. A custom BitNet path retains priority in automatic mode if its verified data and runtime fit. The service checks the actual available memory before startup.

For each completion, the service copies the verified files into a private directory on installation storage. It checks model identity, runtime approval, and file digests before launch. For text packs, it also checks that the GGUF metadata matches the approved release. Allow free disk space for one additional copy of the selected model and native release.

The service uses one native process and one inference slot. Linux applies an address-space limit to CPU execution. Windows uses a job object with one active process and a process memory limit. The service checks resident memory and child processes during inference. These checks have finite intervals.

Pause suspends the owned text process. A pause invalidates the Needle proposal and releases its worker. The deadline continues during Pause. Stop, completion, or failure releases the native process and its temporary files. An abrupt system or service termination can leave private launch copies. Remove abandoned `.launch-*` directories from `data/model-runtimes` only when all EmberOS processes have stopped.

The optional CUDA release has its own independent approval and memory evidence. To opt in, set `EMBEROS_ENABLE_CUDA=1`, `gpu_mode="cuda"`, and a positive `gpu_layers`. Keep the verified CPU release installed. The service checks the native device report and available device memory before it uses CUDA.

A failed text accelerator attempt can retry on the verified CPU runtime within the same deadline. The task and approval state stay valid. Only a complete assistant reply reaches the action policy.

Text inference uses an authenticated loopback connection to the owned child. The connected socket check precedes the transmission of the key or request. Needle uses a private pipe. Runtime environment variables cannot select a remote model or inject an unapproved library.

The embedding capability requires its own verified catalog and runtime. `EMBEROS_EMBEDDING_PATH` cannot activate an uncataloged model. SQLite memory remains available.

### Native smoke procedure for models

Run these checks on each OS with its native Python and local dependencies. Use copies of actual project files. Keep the model packs absent for the initial checks.

**Windows**

```powershell
env\venv\Scripts\python.exe -B -m unittest discover -s tests -p test_local_models.py -v
env\venv\Scripts\python.exe -B -m unittest discover -s tests -v
env\venv\Scripts\python.exe -B -m emberos.service
```

**macOS and Linux**

```sh
env/venv/bin/python -B -m unittest discover -s tests -p test_local_models.py -v
env/venv/bin/python -B -m unittest discover -s tests -v
env/venv/bin/python -B -m emberos.service
```

1. Use the same interpreter in a second terminal to run `-B -m emberos.cli status`.
2. Request a typed directory read on copies of project files.
3. Check that the service reports an unloaded model after the request.
4. Request text inference with no pack.
5. Check that the service reports the unavailable model.
6. Repeat with an authorized, verified CPU pack on a machine permitted to run models.
7. Check the actual reply, model child process, resource use, and task state.
8. Request Pause and Resume during a long inference request.
9. Request Stop during inference.
10. Check that the process exits and the service accepts a manual control.
11. Repeat the checks for each installed family and architecture.
12. Test optional acceleration only with authorized accelerator hardware.

Record startup, idle CPU, peak resident memory, disk use, inference latency, and the model process state. Record actual CPU and GPU backends. Check that the same approval cannot cause a repeated effect after a runtime failure.

### Prior phase 06 Linux observations

The test system ran Python 3.11.4 on Linux x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The temporary project used overlayfs. The process had two allowed CPU cores and a 4 GiB address-space limit. This limit does not establish a verified system RAM minimum.

The real service and CLI used copies of two project files. Both files retained their original bytes. No model packs, GPU runtime, microphone, or desktop device were in use. The service used two inference threads in its configuration and zero GPU layers.

| Measurement | Result |
|---|---:|
| Startup to authenticated status | 194.57 ms |
| Idle CPU over 2 seconds | 0 ticks at 100 ticks/s |
| Peak resident memory | 45,088 KiB |
| Direct directory CLI request | 251.87 ms |
| Unavailable model API request | 3.60 ms |
| Model child processes at idle and after both requests | 0 |
| Copy size with source, test data, and logs | 1,083,515 bytes |

The process exited with code 0. The service removed its API credential. Its memory maps contained no CUDA, Vulkan, Torch, or ONNX Runtime library from the check list. The disk value excludes installed dependencies and model packs.

The final suite has 142 tests, with zero skips. Fourteen new tests use actual project files and local process state. Python syntax passed for 53 sources. The XML parser passed for four desktop files. PowerShell was unavailable on the test system.

The model-free native tests use real loopback file servers. They check connected socket ownership, file digests, memory limits, pause, resume, cancellation, and time limits. These tests do not exercise a model server. The prior fixture-based model tests remain part of the regression suite.

| Capability | Windows | macOS | Linux |
|---|---|---|---|
| CPU configuration and model-free startup | Native check pending | Native check pending | Real service and CLI passed on x86-64 |
| Local file checks and native process controls | Native check pending | Native check pending | Real file and loopback process checks passed |
| BitNet inference | Unverified | Unverified | No pack or runtime in the test copy |
| Needle 3 inference at that milestone | Disabled | Disabled | No verified Cactus runtime or proposal API at that milestone |
| Bonsai 1.7B and Bonsai 2 2B inference | Unverified | Unverified | No compatible native release in the test copy |
| SmolLM2 360M and Qwen3 0.6B inference | Unverified | Unverified | No pack or runtime in the test copy |
| CUDA probe, offload, and CPU retry | Unverified | Unverified | No accelerator use authorized |
| ARM64 CPU execution | Unverified | Unverified | No native ARM64 check |
| Model inference latency and peak memory | Unverified | Unverified | No live model execution authorized |

Native Windows key ACLs, native macOS listener permissions, model format compatibility, live generation cancellation, and abrupt service exit with a loaded model remain unverified. Acoustic latency and native desktop behavior remain unverified.


### Publisher catalog milestone evidence

The current tests use Python 3.11.4 on Linux x86-64 with kernel `5.14.0-741.37.1.el9_9.0.1.x86_64`. The test filesystem uses overlayfs. The allowed CPU IDs are 0 and 1. The address-space limit is 4,294,967,296 bytes. This is an engineering target for resource use.

A separate disposable project copy used the normal service and CLI. The two copied project files retained their original SHA-256 digests. No model weights or approved native releases were available. The configuration used two inference threads and zero GPU layers.

| Measurement | Result |
|---|---:|
| Startup to authenticated status | 184.12 ms |
| Idle CPU over 2 seconds | 0 ticks at 100 ticks/s |
| Peak resident memory | 44,820 KiB |
| Direct directory CLI request | 224.10 ms |
| Unavailable model API request | 3.68 ms |
| Model child processes at idle and after both requests | 0 |
| Project copy with service data and logs | 1,066,058 bytes |

The unavailable request returned the local model error. The service exited with code 0 and removed its credential. Its memory maps had zero matches for the checked CUDA, Vulkan, Torch, ONNX Runtime, and DirectML library names. The disk value excludes installed dependencies and acquired models.

The constrained full suite passed 160 tests in each of three runs. Each run had zero skips. The runs used hash seeds 17, 91, and 57. The time zones were UTC, America/Toronto, and Pacific/Auckland. The third run reversed the test order and used a 1 ms thread switch interval. Seventeen catalog tests checked real project resources. Two previous transport fixtures now use real loopback process checks. The syntax checks passed for 57 Python sources and five XML files. The 63 WiX source paths passed the static check. PowerShell and native installer execution remain unverified.

The catalog and import tests reject project documents as weights or native executables. They check independent manifest digests, unsafe paths, byte counts, and changed files. The positive weight import and live model paths require the exact publisher files and separately approved native releases.

| Current capability | Windows | macOS | Linux |
|---|---|---|---|
| Offline setup and package inclusion | Static source check | Native check pending | Source catalog checks passed |
| Catalog discovery and invalid file rejection | Native check pending | Native check pending | Real local file checks passed |
| Independent runtime trust | Native check pending | Native check pending | Unapproved and incompatible release rejection passed |
| CPU default and model-free resource use | Native check pending | Native check pending | Real service and CLI passed on x86-64 |
| SmolLM2 and Qwen3 CPU inference | Unverified | Unverified | No weights or approved runtime |
| Bonsai and BitNet CPU inference | Unverified | Unverified | No weights or approved runtime |
| Needle 3 proposals at that milestone | Disabled | Disabled | No verified Cactus runtime or proposal API at that milestone |

Native installer execution, positive model import, GGUF metadata from actual publisher weights, and live model generation remain unverified. ARM64, accelerator retry, acoustic latency, and native desktop permissions also remain unverified. The next dependency is a separate approved CPU runtime release with native model and memory evidence.

## Phase 06-language evidence

The language API now requires verified local inference. The registry supplies the available capability groups and schemas. The policy validates the complete typed proposal before it permits a preview or an effect.

The service uses a separate authenticated program interface for manual operations. Approval requires the exact preview token, request ID, and generation. New requests invalidate old previews. The CLI, Tk client, and WPF client use these controls.

The interpreter permits at most eight steps and three completion requests per interpretation. The completion requests share the configured model deadline. Document analysis uses bounded reads of the selected files. An unavailable model leaves the task controls available.

The three final Linux test runs each passed 177 tests with zero skips. The runs used hash seeds 17, 31, and 83. The time zones were UTC, America/Toronto, and Europe/Paris. The third run used reverse order and a 1 ms Python thread switch interval.

The suite retains earlier fixture-based controls as regression checks. The separate service check used actual project copies, the authenticated loopback API, and the CLI. It verified a RAM request and a directory read. It also checked stale approval, deletion, replay rejection, recovery, and the original bytes.

| Final Linux measurement | Observation |
| --- | --- |
| Python and architecture | 3.11.4, x86-64 |
| Kernel | `5.14.0-741.37.1.el9_9.0.1.x86_64` |
| Allowed CPU cores and address-space limit | 2 cores, 4 GiB |
| Startup to authenticated status | 163.97 ms |
| Initial resident memory | 38,192 KiB |
| Peak resident memory | 40,776 KiB |
| Idle CPU over 2 seconds | 0 ticks at 100 ticks/s |
| Unavailable language request | 2.65 ms |
| Copied source, configuration, and test data | 567,809 bytes |
| Idle model state and child processes | Stopped, 0 children |
| Checked accelerator libraries in process mappings | 0 |
| Service exit code | 0 |

The disk measurement excludes installed dependencies, model packs, and other project resources. The test interpreter had no psutil, Tk, or prompt-toolkit package. The Linux CPU and RAM diagnostics used native information. The service exited normally and removed its API credential.

Native Windows and macOS execution, ARM64, installed app launch, desktop permissions, acoustic latency, live model proposals, GPU recovery, and native packages remain unverified. The active executor keeps a spoken request paused until the user can submit it. A verified model and a permitted native test environment are necessary for the next checks.

Earlier observations of direct language dispatch apply to the prior phases. The current system uses the shared interpreter and explicit program controls.

## Phase 06-needle evidence and offline acceptance

Needle 3 can propose one typed action with the pinned Cactus 4.2.2 CPU library. It uses a private pipe. The text runtime accepts GGUF packs. The Cactus worker accepts the exact catalog file in native .cact format.

Each Needle proposal requires a preview and an exact user approval. This rule also applies to reads and system metrics. The preview shows the capability description and effective arguments. For example, the CPU capability supplies current data only. The registry, target, permission, and task identity checks remain active at approval and dispatch.

### Release provenance

Use the trusted [runtime manifest](../../emberos/needle_runtimes.json). The manifest contains six OS and CPU architecture pins. Each pin includes the wheel name, wheel byte count, wheel SHA-256, library member, library byte count, and library SHA-256.

| Item | Trusted value |
|---|---|
| Cactus publisher | Cactus-Compute/cactus |
| Cactus revision | 7a7cdaecce37d83bea9060a1b8be81daba02c00c |
| Cactus release | 4.2.2 |
| Publisher release manifest | releases/4.2.2/manifest.json |
| Publisher manifest SHA-256 | bf121e6c66e933b0a310d39e36606509aff1e1aa4ff63aa7544683ee32b5e1a7 |
| EmberOS manifest SHA-256 | d603cff92d5e910a6e4fda6f6abe2c0859e4f42fbf97d7b72a0f7ea31dda6d67 |
| Installed worker SHA-256 | a6aeee87b2c0c2857eb4f043db801080f95eefa2d6fa0e63041ecbbe7b41d58c |
| Needle publisher | Cactus-Compute/needle3 |
| Needle revision | c95d25b4efa1e9601e785d92438e4ade0dbddbf8 |
| Needle weight file | needle3.cact |
| Needle weight SHA-256 | c9d915eca282ed42d1a09b143b592adb4cc6744ffe2d294adf5cfc5548170c38 |
| Needle license | Apache-2.0 |

The host verified the six wheel and library digests from the publisher revision. The current tree preserves all six pins. It adds the publisher manifest digest and release version to its local manifest. The installed worker has a separate source digest.

### Offline preparation on authorized hardware

Use a disposable project copy and the native 64-bit Python 3.11 interpreter. The available wheel pins target Windows, Linux, and macOS 11 or later on x86-64 and ARM64. Use the correct wheel for the interpreter architecture.

Windows requires the local pywin32 and psutil packages. macOS requires the local psutil package. Linux requires the native process interfaces in the supported kernel and Python. Use the normal offline dependencies for the shared service.

1. Obtain the pinned wheel, the catalog weight file, and the publisher license materials from authorized local media.
2. Set `EMBER_NEEDLE_FILE` to the canonical path of the weight file.
3. Set `EMBER_CACTUS_WHEEL` to the canonical path of the wheel.
4. Run the catalog verifier and both import commands with the local interpreter.

Windows, with the native virtual environment

~~~powershell
$EmberPython = ".\env\venv\Scripts\python.exe"
if (Test-Path ".\env\python-embed\python.exe") { $EmberPython = ".\env\python-embed\python.exe" }
& $EmberPython -B -m emberos.model_packs verify needle-3 $env:EMBER_NEEDLE_FILE
& $EmberPython -B -m emberos.model_packs install needle-3 $env:EMBER_NEEDLE_FILE
& $EmberPython -B -m emberos.model_packs install-cactus $env:EMBER_CACTUS_WHEEL
~~~

macOS and Linux

~~~sh
env/venv/bin/python -B -m emberos.model_packs verify needle-3 "$EMBER_NEEDLE_FILE"
env/venv/bin/python -B -m emberos.model_packs install needle-3 "$EMBER_NEEDLE_FILE"
env/venv/bin/python -B -m emberos.model_packs install-cactus "$EMBER_CACTUS_WHEEL"
~~~

The Cactus import stores the verified wheel as read-only data. The service extracts only the exact native member. It executes the installed EmberOS worker with Python isolation flags. The worker uses no wheel Python code or tool callbacks.

5. Set the following values in the disposable copy of `config/emberos.toml`.

~~~toml
[llm]
model_family = "needle-3"
gpu_mode = "cpu"
gpu_layers = 0
threads = 2
model_memory_mib = 768
model_timeout_seconds = 120
~~~

In automatic mode, the service can select the installed Needle pack for an independent short request. An explicit family or custom BitNet path retains its configured selection. A local text model supplies conversation context, document analysis, answers, and complex plans. Needle alone requires a new service process for each independent request. The database retains earlier records.

If context is necessary, the service reports the text model requirement. A failed or uncertain Needle result never causes another model attempt.

Needle permits up to 2,048 UTF-8 bytes per request and 256 live capabilities. The worker ranks the live descriptions with local embeddings. It offers at most six schemas and accepts one validated call. It limits the native output to 192 tokens.

The Cactus process has a maximum budget of 768 MiB, subject to the configured limit and actual available memory. The preflight budget is an engineering limit. The minimum RAM requirement remains unverified.

The worker uses a private directory before it opens the native library. Linux and Windows limit CPU affinity to at most two allowed CPUs. POSIX limits CPU time. Linux also limits the address space. Windows applies a job memory and process limit before the pipe frame.

macOS uses resident memory checks and the CPU time limit. The macOS checks have finite intervals because the OS reserves large virtual address ranges for system libraries.

A pause invalidates the pending Needle proposal. The native worker exits before the service waits at the pause boundary. Stop and task identity checks apply before the pipe frame and before preview publication. After abrupt service exit, private `.needle-*` directories can remain in the Cactus pack directory. Remove abandoned launch copies only after all EmberOS processes stop.

### Optional native acceptance

Perform these checks on each authorized native platform. Use actual project documents and a disposable task database. Keep the computer offline. Keep the model files outside Git.

1. Run the full unit suite with the native interpreter.
2. Start the service with `-B -m emberos.service`.
3. Run `-B -m emberos.cli status` in a second terminal.
4. Use the typed operation interface to add a task for a copied project document.
5. Approve the exact preview through the CLI.
6. Stop the foreground service.
7. Start a new service process with the same disposable database.
8. Request a list of the existing tasks in ordinary language.
9. Check the proposed capability, actual scope, argument values, and approval state.
10. Approve only a correct preview.
11. Compare the settled result with the actual task database through the typed operation interface.
12. Start a new service process before each independent Needle request.
13. Try a genuine ambiguous request, an exclusion, and a request for historical CPU data.
14. Reject any incorrect or out-of-scope preview.
15. Record the actual proposal or clarification for each request.
16. Test Pause and Stop during an active model inference request.
17. Check that the native process exits and the service still accepts manual operations.
18. Test a stale approval after a real target or capability change.
19. Record the actual OS, Python version, architecture, CPU affinity, available RAM, and runtime pins.
20. Measure startup, inference latency, peak service and child RSS, idle CPU, idle model state, and local disk use.
21. Repeat on x86-64 and ARM64 when the hardware is available.

Use the real local model for these checks. Record missing or incompatible media as a capability gap. Native speech tests require authorized project audio from local media and a permitted native environment. Leave the user microphone closed. The shared login node has no authorization for live model execution.

### Host prototype observations

The host ran a separate Cactus 4.2.2 prototype on a Linux x86-64 compute node. The prototype used two CPU threads, a 768 MiB process budget, 48 live capabilities, and a six-schema offer.

| Host prototype request | Observed result | Latency |
|---|---|---:|
| Task list | Preview, show_all=false | 1.367 s |
| Ambiguous desktop folder | Clarification | 2.502 s |
| Recent CPU load | cpu_info preview for current data | 1.679 s |

Peak child RSS across these requests was 112,436 KiB. A separate adapter run stopped after a test event at 0.35 s. The host made no tool effect, external API call, GPU inference, or speech test. These observations apply to the prototype only.

### Current tree checks

The new tests use actual project files, live schemas, a disposable database, and real process state. They exercise the typed boundary independently of model inference. The prior fixture-based regressions remain in the full suite. The full suite contains 198 tests, with 21 new Needle checks.

The final two Linux runs each passed 198 tests with zero skips. The runs used hash seeds 31 and 83. The time zones were America/Toronto and Europe/Berlin. The test processes had two allowed CPUs and an address-space cap of at most 4 GiB. Python syntax passed for 60 sources. XML checks passed for five files.

PowerShell and the native WPF compiler were unavailable.

A Linux service check used Python 3.11.4 on x86-64, kernel 5.14.0-741.37.1.el9_9.0.1.x86_64. The service had two allowed CPUs and a 4,294,967,296-byte address-space limit. No model pack was present.

| Model-free service observation | Result |
|---|---:|
| Startup to authenticated status | 174.47 ms |
| Peak resident memory | 39,432 KiB |
| Idle CPU over 2 seconds | 0 ticks |
| Explicit Needle request with absent pack | 3.92 ms |
| Service state, logs, and credential bytes | 132,090 bytes |
| Model pack bytes | 0 bytes |
| Idle model children | 0 |

The real CLI reported the absent Needle pack. The install-cactus command rejected a project document with the pinned wheel filename. The typed task operation required approval and returned the actual task after consent. The service released its credential on exit. Its loaded module map contained no GPU library from the checked CUDA, NVIDIA, Vulkan, Torch CUDA, and OpenCL names.

| Capability | Windows | macOS | Linux x86-64 |
|---|---|---|---|
| Release pins and installed source | Static check | Static check | Pin and source checks passed |
| Offline import rejection | Native check pending | Native check pending | Real wrong-media checks passed |
| Live schemas and forced preview | Native check pending | Native check pending | Typed control checks passed |
| Process gate and Stop | Native check pending | Native check pending | Real file process checks passed |
| Parent exit and descendant cleanup | Native job check pending | Native pipe check pending | Real Linux process checks passed |
| CPU and memory preflight | Native check pending | Native check pending | Model-free resource and rejection checks passed |
| Positive wheel and weight import | Unverified | Unverified | No authorized model media |
| Cactus native inference and full schema compatibility | Unverified | Unverified | Host prototype evidence only |
| Native desktop and acoustic latency | Unverified | Unverified | No native desktop or audio test |
| ARM64 and frozen interpreter behavior | Unverified | Unverified | No native execution evidence |
| Accelerator recovery | Unverified | Unverified | No accelerator use authorized |

The remaining dependency is a permitted native test environment with the verified wheel and weight file. Current-tree inference accuracy, CPU instruction compatibility, native library dependencies, actual model memory, and inference latency require that evidence. The earlier service limitation for interpretation of speech during an active paused job also remains.


## Phase 06-dialogue evidence and native acceptance

The CLI, Tk client, and WPF client use the shared language interpreter. The authenticated API permits one dialogue for an identified task pause. A request must include the task ID, task generation, pause generation, and dialogue ID. The service waits up to 5 seconds for a confirmed pause.

The dialogue can propose a task control or a revision. The user must use the trusted task controls. A revision disables Resume for the old queue. Select Stop. Wait for the task to stop. Select Review revision. The service checks the revision token, capabilities, arguments, and targets again. Approve the new preview separately. The revision token expires after 300 seconds.

The text planner can request an observation through the current read schemas. Each request permits up to two observation rounds. Private reads require approval. The planner receives the complete request again with the settled observations. Failed, incomplete, and request-only outcomes have distinct history records. The history records the exact completed moves after a partial stop.

Voice transcripts and subsequent dialogue records use bounded RAM for the rest of the session. The service retains up to 24 volatile records, with a limit of 1 MiB per record. A voice turn retains the exact pause generation. Stop and Resume invalidate obsolete language results. Silence leaves the task paused.

### Linux checks

Three final runs each passed 211 tests with zero skips. The suite includes 13 new tests. Each run used a separate copy of tracked project files. The tests used two CPU cores and a 4 GiB address-space limit.

| Hash seed | Time zone | Order | Result |
| --- | --- | --- | --- |
| 31 | America/Toronto | Standard | 211 passed in 7.929 s |
| 83 | Europe/Berlin | Standard | 211 passed in 8.139 s |
| 57 | Pacific/Auckland | Reverse, 1 ms thread switch interval | 211 passed in 8.566 s |

The WiX manifest has the current language sources. All 65 repository source paths in the WiX manifest passed the check. The 60 Python syntax checks and 5 XML checks passed.

The earlier fixture-based tests remain in the suite for regression coverage. The new boundary checks use real project copies, current schemas, actual journal records, a real loopback service, and a real CLI process. The revision checks use typed operations. Live model classification remains unverified.

The separate service check used Python 3.11.4 on Linux x86-64, kernel 5.14.0-741.37.1.el9_9.0.1.x86_64. The service had two allowed CPU cores, two configured inference threads, and a 4,294,967,296-byte address-space limit. The model pack directory was absent.

| Model-free service observation | Result |
| --- | ---: |
| Startup to authenticated status | 174.15 ms |
| Initial resident memory | 38,416 KiB |
| Peak resident memory | 41,904 KiB |
| Idle CPU over 2 seconds | 0 ticks at 100 ticks/s |
| Unavailable text request through status and query API | 6.66 ms |
| Tracked copy before this evidence update | 1,092,599 bytes |
| Service data, logs, and credential bytes | 198,651 bytes |
| Model pack bytes | 0 bytes |
| Idle model state | Stopped |
| Service child processes | 0 |
| Checked GPU library names present | 0 |
| Service exit code | 0 |

The service verified a CLI request with no model, an approved read, actual read evidence, an approved copy, stale approval rejection, and recovery. The copied source retained its original bytes. The service removed its credential on exit.

The three constrained tests measured paused dialogue acknowledgements of 0.72, 0.72, and 0.75 ms. Manual Stop acknowledgements took 0.57, 0.53, and 0.59 ms. These measurements use the local HTTP control boundary. Acoustic onset, transcription, and output silence latency remain unverified.

| Capability | Windows | macOS | Linux x86-64 |
| --- | --- | --- | --- |
| Dialogue and revision API | Shared source check | Shared source check | Real loopback checks passed |
| Desktop dialogue and review controls | WPF source and XML checks | Tk source check | Tk source check |
| CLI and model-free CPU service | Native check pending | Native check pending | Real CLI and service passed |
| Voice pause and generation checks | Native check pending | Native check pending | Real loopback controls passed |
| Text and Needle inference | Model execution pending | Model execution pending | Model execution pending |
| Native capture, playback, and accessibility | Native check pending | Native check pending | Native check pending |

The login node had no Tk package or WPF compiler. Native Windows, macOS, and Linux desktop checks, ARM64, actual acoustic latency, and accelerator recovery remain unverified.

### Native acceptance procedure

Use an authorized CPU test computer and disposable project copies. Keep the user's real desktop, microphone, and personal files outside the test scope.

1. Run the full suite with the installed Python 3.11 interpreter.
2. Start the service without model packs.
3. Check the CPU defaults.
4. Check the CLI, desktop, and manual controls on each OS.
5. Import a verified text pack from approved local media on the permitted computer.
6. Submit a real user request for the copied project data.
7. Record the model's clarification, exclusion, negation, and correction behavior.
8. Check each proposed operation, target identity, dependency, and approval.
9. Interrupt an active task with authorized audio.
10. Check the pause before transcription.
11. Check the revised preview after Stop.
12. Verify each approved effect.
13. Record actual startup, CPU, memory, disk, inference, and acoustic measurements.

Run the native checks on Windows, macOS, and Linux with x86-64 and ARM64 configurations when available. Use the platform permission prompts. Record denied permissions and unavailable capabilities. The next dependency is authorized native execution with the verified text and speech packs.


## Phase 07-desktop evidence and native acceptance

The WPF and Tk clients use the same authenticated task state. The service permits four concurrent task observers. Each wait returns an event or a current snapshot within 10 seconds. The event contains task identity, state, pause generation, and progress. It contains no task paths or user text.

The compact control shows the current action, state, microphone state, Pause, Stop, and Details. The progress bar uses verified outcomes and the actual total for the current batch. A static dot shows activity if the total is unknown. The main panel shows the reported outcomes and exceptions. History contains the actual results.

The WPF control uses a 420 by 72 DIP target and a 22 DIP corner radius. Its surface has 86% opacity when Windows permits transparency. It uses a solid surface for high contrast, remote sessions, and disabled transparency. The executable requests per-monitor DPI support and runs as the current user.

The Tk control uses an opaque surface. It uses the native work area when available. On Wayland or when work-area data is unavailable, the compositor manages the window. Move the control with its mark or the native window frame. Each client saves only its control coordinates in the local runtime directory.

The soft-blue icon uses the original flame and alpha channel. The Windows build creates its icon in the ignored build directory. The tray and Tk client use the same color conversion in RAM. The build includes the compact XAML, native manifest, and portable source.

Stop uses the task ID and generation after the service accepts a task. Before acceptance, Stop cancels the exact submission ID. The service refuses a later request with that ID. Pause and Resume use the observed pause generation. A dialogue reply must match its four identifiers and the current pause. Speech onset clears the old reply. The microphone shows its release state until the audio process confirms release or exit.

Select Details to open the main panel. Select Review preview to retrieve the exact current proposal. The approval ID and task generation must match. The compact control has no approval controls. History shows up to 20 recent records across conversations within a 1 MiB content limit. Undo requests a new recovery preview. New conversation creates a separate local context when the service is idle. It invalidates the old preview and keeps prior records. Desktop text requests include the observed generation.

### Offline entry points

Use the service and desktop from the same project installation. Use a CPU-capable Python 3.11 environment. Install Tk from an authorized local package for the portable client. Install Pillow and pystray from local media for tray access. Use an installed native tray backend. The portable menu remains available when the tray backend is unavailable.

On macOS and Linux, open separate terminals.

~~~sh
env/venv/bin/python -B -m emberos.service
env/venv/bin/python -B -m emberos.gui
env/venv/bin/python -B -m emberos.tray
~~~

Use the local setup and speech pack instructions in this guide. On Windows, use **desktop/launch.cmd** for WPF or a Tk-capable interpreter with **-m emberos.gui**. Select Task control from the tray or press F6 in the main panel. The portable client also accepts **--compact**. The service remains local and uses CPU defaults.

### Linux regression evidence

Three final runs passed 219 tests with zero skips. The suite includes eight new tests. It extends the existing real file-boundary and API authorization checks. Each run used separate copies of project files with the phase changes. Each run used two CPU cores and a 4 GiB address-space limit.

| Hash seed | Time zone | Order | Result |
| --- | --- | --- | --- |
| 31 | America/Toronto | Standard | 219 passed in 8.794 s |
| 83 | Europe/Berlin | Standard | 219 passed in 8.577 s |
| 57 | Pacific/Auckland | Reverse, 1 ms thread switch interval | 219 passed in 8.780 s |

All 61 Python syntax checks, seven XML checks, and 69 WiX source-path checks passed. The new checks exercise real loopback services, exact previews, independent conversations, bounded event waits, early Stop, and stale pause generations. The file checks compare restored project bytes. The geometry arithmetic and XAML checks are static evidence. The private Xvfb display reported 1280 by 1024 pixels and Tk 8.6.12. The installed wish runtime accepted geometry with a negative horizontal coordinate. This check did not start the Python desktop.

An earlier service measurement in this phase used Linux x86-64, kernel 5.14.0-741.37.1.el9_9.0.1.x86_64, and Python 3.11.4. The process used CPU cores 0 and 1, two configured inference threads, and a 4,294,967,296-byte address-space limit. The copy had no model packs.

| Model-free service observation | Result |
| --- | ---: |
| Startup to authenticated status | 198.60 ms |
| Initial resident memory | 38,708 KiB |
| Peak resident memory | 40,032 KiB |
| Idle CPU with one event wait over 2 seconds | 0 ticks at 100 ticks/s |
| Idle service threads with one event wait | 2 |
| Event wake after typed RAM request | 2.75 ms |
| Stop before submission acknowledgement | 1.46 ms |
| Project copy before startup | 1,201,361 bytes |
| Added service data and log bytes | 66,540 bytes |
| Idle model state | Stopped |
| Service child processes | 0 |
| Service exit code | 0 |
| Credential files after exit | 0 |

The final regression runs measured manual Stop acknowledgements of 0.59, 0.60, and 0.60 ms. Paused dialogue acknowledgement took 0.71, 0.77, and 0.75 ms. These checks measure the local HTTP control boundary. The login node has no Python Tk package, WPF compiler, or pystray package. Native desktop startup, desktop memory use, focus, and acoustic latency remain unverified.

| Capability | Windows | macOS | Linux x86-64 |
| --- | --- | --- | --- |
| Compact control, progress, approval view and history | WPF source and XML checks passed | Tk source check passed | Tk source and real loopback checks passed |
| Native monitor placement, transparency and accessibility | Pending | Pending | Pending |
| Tray or menu access | Source check passed. Native check pending. | Source check passed. Native check pending. | Source check passed. Native check pending. |
| Stop, pause, new conversation and recovery | Native check pending | Native check pending | Real loopback and file checks passed |
| Native capture, voice packs and model comprehension | Pending | Pending | Pending |
| ARM64 and accelerator recovery | Pending | Pending | Pending |

The registry still disables exact-window observation, focus, screen capture, and automated window input. The next native observation and execution phases must exclude all EmberOS windows. They must recheck the target and suspend effects under the compact control.

### Native acceptance procedure

Use an authorized test computer for each OS. Use disposable project copies and the CPU defaults. Keep personal files, accounts, and the real microphone outside automated tests. Use authorized recordings for acoustic measurements.

1. Run the full Python 3.11 suite.
2. Start the service without model packs.
3. Open WPF on Windows and Tk on each OS.
4. Check the local flame, text contrast, focus ring, and status colors.
5. Open a folder preview from a disposable project copy.
6. Check the exact source and destination paths in the main panel.
7. Cancel the preview and compare the original bytes.
8. Approve a new preview.
9. Check the compact control during file moves.
10. Minimize and restore the main panel.
11. Open the compact control from F6 and the tray or menu.
12. Check two monitors at 100%, 150%, and 200% scale.
13. Move the control between monitors.
14. Restart the client and check the saved coordinates.
15. Disconnect one monitor and check the visible work area.
16. Check the distance from the taskbar or Dock.
17. Check light and dark desktop backgrounds.
18. Check that clicks outside the visible control reach the desktop.
19. Check that state changes leave focus with the current application.
20. Check Stop, Pause, and Details with the keyboard.
21. Press Escape once.
22. Press Escape twice and check the stopped state.
23. Check high contrast, disabled transparency, remote sessions, and reduced motion.
24. Check Narrator on Windows, VoiceOver on macOS, and Orca on Linux.
25. Check the managed control and permission denial on Wayland.
26. Check that closing details does not cancel the task.
27. Check that the stopped task remains recoverable in History.
28. Select Undo and approve the exact recovery preview.
29. Compare the restored bytes.
30. Select New conversation and check that the old approval expires.
31. Repeat the voice, Stop, and revision checks with authorized local packs.
32. Record startup, idle CPU, peak memory, disk size, and acoustic latency.

Check x86-64 and ARM64 on each available OS. Record the OS, scale, monitor geometry, CPU, and memory for each native run. Native behavior, actual model comprehension, and accelerator recovery require separate evidence.
