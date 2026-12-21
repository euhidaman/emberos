# EmberOS desktop chat

EmberOS has a WPF client for Windows and a portable Tk client for Windows, macOS, and Linux. Both clients use the shared local agent API. The agent holds one pending confirmation. Keep one client open for approval.

## Windows shortcuts

In an existing working installation, double-click **desktop\install-shortcuts.cmd** once as the intended Windows user. Then double-click **EmberOS** on the Desktop or select it from Start. No PowerShell, SDK, or administrator access is required for these shortcuts. The project directory must be writable to build the two executables. New full setups also run the installer unless given -SkipShortcuts. Double-click **desktop\remove-shortcuts.cmd** to remove this installation's two links without removing files or stopping processes. Shortcut creation and removal run in the compiled C# host using Windows Shell; they do not import pywin32 into the embedded Python.

The installer uses the Windows .NET Framework compiler through **desktop\launch.cmd /build-only**, including the original WPF resources and explicit C# 5 language mode. The project file also supports developer SDK builds. An SDK is optional.

The icon verifies the local agent API if it is ready. It waits for a backend that is in its startup period. Otherwise it starts **env\python-embed\python.exe** as the signed-in user, without a console. A connection timeout is checked against the local TCP listener table before it is treated as an occupied port. The launcher uses the Windows mutex API through ctypes, not pywin32. It does not elevate, start, stop, or change the Windows service. Leave an already-running startup to finish before opening another backend manually. The service and manual commands do not participate in the icon's lock.

**Closing chat leaves the backend running**, including one launched by the icon. A small message explains this after the WPF window closes. This avoids interrupting file operations and makes reopening faster. The backend continues to use memory. Use the backend under the signed-in Windows account. A managed Windows service requires the same account and a loaded user profile. System service accounts cannot provide the interactive user API. Use the foreground service or the shortcut for routine use.

Launcher diagnostics, including the first port probe and the exact Python executable used to spawn the backend, are in **%LOCALAPPDATA%\EmberOS\logs\launcher.log**. Backend startup output is in **%LOCALAPPDATA%\EmberOS\logs\backend-startup.log**. Service and model logs remain under **logs** in the project. The manual Windows test procedure is in WINDOWS-VERIFY.md.

For the original client-only path, start the backend yourself and run **desktop\launch.cmd**. This remains the path verified with the 20261210 update on real Windows.

## What to check on screen

1. Open the client. Check rounded edges, readable text, and the dark background on your Windows theme. The client requests Mica when DWM supports it and otherwise uses a soft-blue gradient. Drag the title bar, resize, maximize, restore, minimize, restore from the taskbar, then close and reopen. Check at your usual display scaling.
2. Choose **Check RAM**. The status should pulse while waiting and return to **Ready** after a reply. Check the color and wrapping of both chat bubbles.
3. Choose **Choose folder…**. Test Up, double-check the selected path, enter a path with spaces, and try an unavailable path. Cancel should close the picker without sending a request. **Use this folder** should request a preview.
4. In the preview, check every source and destination, type icons, long path wrapping, and the two buttons. Confirm and Cancel must only act on the current preview. Scroll up to check older previews have no active buttons.
5. Choose **Undo…**. Review the prompt and confirm. If the service is stopped, a query should show a readable error and re-enable input. The Tk fallback still launches with the existing Tk-capable runtime. Its unsupported minimize button was removed.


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

Text commands remain available if a voice pack is absent. The client reports an unavailable voice capability if a required package, pack, or device fails.

### Voice controls

1. Select **Talk**, **Listen**, or **Read & listen**.
2. Wait until the microphone status says **Microphone on**.
3. Speak one request.
4. Select **Mute microphone** to cancel the request if necessary.
5. Review the recognized speech and result.

Select **Cancel voice request** during setup or recognition. The microphone closes before recognition starts. The recognizer receives PCM in 100 ms blocks through the streaming API. The read-only transcript appears in the WPF and portable clients. A new voice request or text query clears this view. Audio data and transcripts stay in memory. If you send a text draft, the standard chat history rules apply.

Use these local phrases.

| Phrase | Effect |
| --- | --- |
| Stop, cancel task, cancel preview | Cancel the active task or the current preview. |
| Pause, wait | Keep the task paused at an action boundary. |
| Continue, resume | Request resume for the same task. Use Talk or Resume if the concurrent reply contains either command. |
| Stop talking, silence | Flush speech output and release the pause that this voice request owns. |
| Explain, status | Show the current task state. |
| Correct, exclude PDFs, prioritize documents | Cancel the old task or preview and ask for the full revised request. |
| Give me control | Stop the task and release input at the action boundary. |
| Undo | Put the undo request in the message box for review. |

Select **Read reply** for local speech output of up to 400 characters. Select **Silence** to stop that output. Select **Talk** to interrupt speech output and start a voice request. Press Escape twice to mute audio and request Stop. The Stop button remains visible. The audio process exits if it cannot release a native device.

Review dictated text before you send it. Use the approval controls for file effects. Empty speech and spoken approval phrases do not authorize effects. Send the full revised request to get a new preview after a correction.

Use the CLI for one push-to-talk request. Add `--listen` to request pause at speech onset. Press Ctrl+C to mute. Review the text draft before you use the query command.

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
3. Verify that the text query and task controls remain available.
4. Select the local speech packs.
5. Request a preview for a disposable folder.
6. Select Talk during an active task.
7. Check the pause state before the microphone opens.
8. Speak Stop or press Escape twice.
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
21. Speak a pause command.
22. Check that the task pauses before recognition.
23. Select Listen with a preview open.
24. Speak an ambiguous correction.
25. Check that the old preview cannot receive approval.
26. Enter the full revised request.
27. Check the exact revised preview before approval.
28. Check the read-only transcript.
29. Select Read & listen without SpeexDSP.
30. Check the unavailable state and use Talk.
31. Select Read & listen with a compatible SpeexDSP library.
32. Interrupt the reply with Stop.
33. Check that playback stops and capture stays open until the request ends.
34. Check that reply echo cannot resume a paused task.
35. Mute during reply output and check that both devices release.

Use actual monotonic timestamps and authorized audio for latency measurements. Report the speech onset to pause time, detection to silence time, and spoken Stop to acknowledgement time separately. The initial goals are 150 ms to pause and 30 ms to silence.

## Local policy and API access

The service uses IPv4 loopback. An unauthenticated `GET /health` returns only `{"status": "ok"}`. All other API routes require the current user's credential. Clients check the listener proof before they send credentials or queries. The service rejects browser origins and non-loopback Host headers.

The service stores a new credential for each listener. The current OS account is the principal for the API. Other applications under that account can use the credential. The service removes the credential file during a normal shutdown.

| Platform | Runtime directory |
| --- | --- |
| Windows | `%LOCALAPPDATA%/EmberOS/runtime` |
| macOS | `~/Library/Application Support/EmberOS/runtime` |
| Linux | `$XDG_RUNTIME_DIR/emberos` if available, or `~/.local/state/emberos/runtime` |

An explicit `EMBEROS_RUNTIME_DIR` selects a user-owned directory. Use the same value for each client and the service. DPAPI protects the Windows credential. On POSIX systems, the directory must have mode 0700 and the credential file must have mode 0600.

The action policy checks the actual registry and manifest. Each JSON proposal must contain the tool name and its arguments. A model reply cannot approve its own proposal. A destructive, privileged, or external action requires a single-use preview with a 300-second deadline.

Each registry permit identifies one job and its generation. The pending preview identifies its original job. After the user approves the preview, the service issues permits for the approval request. A file preview identifies the selected paths and their observed state. The policy rejects a changed target, a canceled preview, or a replayed approval. For a task removal, the preview lists the exact task IDs. A later task cannot enter that removal plan.

Model text cannot run a shell. Native termination by process name and window closure require a future native identity adapter. Windows-only native tools report an unavailable capability on other systems. The service performs no passive desktop or clipboard observation at startup.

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

1. Request a directory list for the disposable copy.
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
| Direct, manifest, and JSON policy | Native check pending | Native check pending | Real direct and registry dispatch passed. Manifest handler selection passed without a live model. |
| Shared task control and preview cancellation | Native test pending | Native test pending | Real loopback checks passed |
| File recovery | Native test pending | Native test pending | Real file effects, process exits, and exact job recovery passed |
| Voice process and absent packs | Native test pending | Native test pending | Actual Python process and CLI checks passed |
| Desktop voice controls | XAML resource check passed. WPF runtime unverified. | Tk runtime unverified | Tk runtime unverified |
| CPU capture, output, and rate conversion | Unverified | Unverified | Unverified |
| CPU Sherpa-ONNX and Piper packs | Unverified | Unverified | Unverified |
| Acoustic echo cancellation | Native audio unverified | Native audio unverified | Native filter lifecycle passed. Acoustic effect unverified. |
| ARM64 execution | Unverified | Unverified | Unverified |
| Native permission checks | Unverified | Unverified | Unverified |
| Tray or menu access | Native test pending | Planned | Planned |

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


### Phase 04 native Linux observations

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

### Phase 04 compatibility repair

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

At startup, the service removes eligible terminal records after the configured retention period. It preserves uncertain, active, legacy, and altered backups. The CLI displays the backup and stage paths. Use the instructions in the [user guide](../USER_GUIDE.md) for manual recovery.

### Native smoke tests for recovery

Use Python 3.11 on each target system. Use a disposable copy of the project and keep the local model packs absent.

1. Run `python -B -m unittest discover -s tests -p test_recovery.py -v`.
2. Run `python -B -m unittest discover -s tests -v`.
3. Start the service with `python -B -m emberos.service`.
4. Use the CLI or native desktop to approve a copy or document write on a project copy.
5. Restart the service.
6. Enter `undo job JOB_ID` and approve the preview.
7. Compare the recovered files with their original bytes.
8. Record the OS, architecture, filesystem, test count, and any native failures.

The native atomic rename refuses a destination that exists. Linux uses `renameat2`, macOS uses `renamex_np`, and Windows uses `os.rename`. Cross-volume moves and filesystems without the necessary exclusive rename can fail. The service retains the journal for review. The native Windows and macOS permission paths require checks. ACL preservation for replacement files and power-loss durability require native evidence.

### Phase 05 native Linux observations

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
