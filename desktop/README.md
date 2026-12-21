# EmberOS desktop chat

EmberOS has a WPF client for Windows and a portable Tk client for Windows, macOS, and Linux. Both clients use the shared local agent API. The agent holds one pending confirmation. Keep one client open for approval.

## Windows shortcuts

In an existing working installation, double-click **desktop\install-shortcuts.cmd** once as the intended Windows user. Then double-click **EmberOS** on the Desktop or select it from Start. No PowerShell, SDK, or administrator access is required for these shortcuts. The project directory must be writable to build the two executables. New full setups also run the installer unless given -SkipShortcuts. Double-click **desktop\remove-shortcuts.cmd** to remove this installation's two links without removing files or stopping processes. Shortcut creation and removal run in the compiled C# host using Windows Shell; they do not import pywin32 into the embedded Python.

The installer uses the Windows .NET Framework compiler through **desktop\launch.cmd /build-only**, including the original WPF resources and explicit C# 5 language mode. The project file also supports developer SDK builds. An SDK is optional.

The icon uses the local agent API if already ready. It waits for a starting Windows service or standalone backend. Otherwise it starts **env\python-embed\python.exe** as the signed-in user, without a console. A connection timeout is checked against the local TCP listener table before it is treated as an occupied port. The launcher uses the Windows mutex API through ctypes, not pywin32. It does not elevate, start, stop, or change the Windows service. Leave an already-running startup to finish before opening another backend manually. The service and manual commands do not participate in the icon's lock.

**Closing chat leaves the backend running**, including one launched by the icon. A small message explains this after the WPF window closes. This avoids interrupting file operations and makes reopening faster. The backend continues to use memory. For a persistent managed installation, the existing Windows service provides service lifecycle controls, but registration normally requires an administrator and its user profile can differ from Explorer. The shortcut is for an interactive single-user demo. Do not run the chat as administrator.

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

### Evidence and gaps

| Capability | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Shared task control and preview cancellation | Native test pending | Native test pending | Real loopback checks passed |
| File recovery | Native test pending | Native test pending | Restored project file bytes matched |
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

The shared platform module selects the current Python interpreter on macOS and Linux. It selects an installed Windows runtime when available. The audio process uses the interpreter of its Python client. The service has a foreground entry point on all three systems. The inference manager selects the native server executable for the current OS. Windows service registration requires Windows and pywin32. The service imports those native APIs only on Windows. The task engine uses cooperative action boundaries. Atomic effect admission across all platform actions and native input release require later verification. Per-user API access checks, broader platform actions, and complete native packaging remain dependencies for later phases.
