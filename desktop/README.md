# EmberOS desktop and voice

EmberOS has a portable Tk client for Windows, macOS, and Linux. Windows also has a WPF client. Both clients use the shared local service and task state.

See the [quick start](../README.md#quick-start) and [offline package guide](../docs/packaging.md) for installation and launch commands.

## Compact task control

Press **F7** in the portable desktop to open the [side panel](../USER_GUIDE.md#side-panel).
Use `python -B -m emberos.gui --panel` to open it directly.

Start the local service. Run `python -B -m emberos.gui --compact` to open the portable launcher. The Windows desktop client also accepts `--compact`.

Select the blue flame to enter a request. Press F6 in the main window to open the task control. Select **Details** to open the full window. The desktop can restrict placement and transparency. The default position is near the top center of the available work area.

Type a request or select **Talk** for local voice input. The microphone stays off until you activate it. Select **Mute** to end capture. Review the draft before you select **Send**. Select **Read reply** to hear a response when local speech output is available. Voice input and output require local speech components and device access.

Use **Pause** or **Stop** to control an active task. Press Escape twice to request Stop. Select **Details** to review a proposed operation. The compact control cannot approve an operation. Stop also cancels a pending preview.

Select History for recent results and exceptions. Select Undo for recovery. Select New conversation when the service is idle to start a separate local context.

## Local memory

1. Select History in the expanded desktop.
2. Select Local memory.
3. Select Conversations or Notes.
4. Select Enable consent to permit storage for the selected source.

The panel shows the number of retained and searchable records. Use Search or Inspect to view source references and text. Select Export to create a new JSON Lines file. Use Apply retention or Remove source to control retained data. Confirm removal before the service changes data.

The panel requires an idle service. Consent, retention, and removal start a new conversation and clear prior views. Use the [note review commands](../USER_GUIDE.md#replace-a-note) to replace a saved note with an exact review. See the [privacy controls](../USER_GUIDE.md#local-records-and-privacy) for legacy cleanup and source limits.

## Share a window

EmberOS can read the native accessibility controls of one window that you share. It requires a separate approval for each observation. The window list contains app names, process IDs, roles, and bounds. Window titles and document text stay private.

1. Open the main panel.
2. Select Share window in WPF or in the EmberOS menu of the portable client.
3. Select one distinct window.
4. Confirm that the window contains no private data.
5. Select Share selected window.
6. Enter your request or use the typed observation command in the [user guide](../USER_GUIDE.md#desktop-scope).
7. Review the exact scope in the approval panel.

The bounds give the horizontal position, vertical position, width, and height in pixels or native screen points. If two windows have identical visible identities, change a window size or close the duplicate. Refresh the window list.

The window list expires after 60 seconds. A grant expires after 300 seconds. An observation expires after 60 seconds. Select Revoke scope to revoke the grant. Stop and Pause revoke an active task's grant. Speech onset requests Pause or discards an idle preview. Discard preview and New conversation also revoke the grant.

Use the local native packages for your OS. The native observer loads its optional accessibility packages only after an explicit window-list request.

| OS | Native access | Local dependencies |
| --- | --- | --- |
| Windows | UI Automation | `comtypes`, `pywin32`, `psutil` |
| macOS | Accessibility | `pyobjc-framework-Quartz`, `pyobjc-framework-Cocoa`, `psutil` |
| Linux | AT-SPI | PyGObject, the AT-SPI 2.0 typelib, and a local accessibility session bus |

Install the packages from local media for your Python version and CPU architecture. Use an interactive Windows session. On macOS, allow Accessibility access for the local Python process in System Settings. The native permission prompt can appear when you request the window list. macOS placement clearance requires an existing screen permission grant.

On Linux, use the native AT-SPI service. X11 uses the local X11 library and the native window stack for overlap checks. Desktop actions require one X11 screen, XRes 1.2 and XInput 2.2 notifications. The server must confirm the window owner. Release the pointer buttons before approval. If another window covers the target, clear the obstruction and request a new observation. Wayland supplies window-relative accessibility bounds when the application supports them. Global placement remains unverified on Wayland. Use the normal compositor permission controls.

On macOS, desktop actions also require permission for Input Monitoring and screen placement. Use System Settings to grant these permissions to the authorized local Python process. Check the observation result if a permission is unavailable.

EmberOS excludes its own windows and rejects a shared window if the traversal finds a protected field. It reads selected control labels and state. It omits text values, text ranges, and window captions. An observation operates on accessibility metadata. Supported checkboxes also supply their boolean state. Each request has an 8-second native limit and a 384 MiB resident-memory limit. The traversal has limits of 256 nodes, 24 levels, and 32 returned controls. Treat an omitted control as unknown.

Use the [offline OCR guide](../docs/offline-models.md#cpu-ocr-packs) for text in an explicitly shared image crop. A verified OCR release is necessary. Optional vision remains unavailable until a verified compatible pack exists.

## Execute a desktop action

The native execution capability supports enabled two-state checkboxes. The service offers the action after a complete observation with verified placement and native input support. It requires a separate approval for the exact control, current state, and requested state.

1. Move EmberOS controls clear of the shared window.
2. Request a fresh observation.
3. Request the checkbox change through the local model or the typed CLI.
4. Review the exact control and requested state.
5. Approve the action.

Stop, Pause, speech onset, and native input can interrupt the action. The service records an uncertain result if it cannot verify the effect. The native adapter performs one action at most. A new action requires a new observation and approval.

Select Desktop actions in WPF or Review desktop actions in the portable client to view the local records. Check the actual application state before you select the confirmation box for an uncertain result. The manual review clears the block on desktop effects. Share the window again. File Undo cannot recover a native application effect.

## Windows shortcuts

Run `.\desktop\install-shortcuts.cmd` as the intended Windows user. Setup also creates the shortcuts unless you specify `-SkipShortcuts`. Open EmberOS from the Desktop or Start menu.

The shortcut reuses the authenticated local API or starts the installed Python service. It supports the embedded interpreter and the virtual environment. It uses the Windows .NET Framework compiler for WPF. The direct WPF launch uses the same configured API port as the service. An SDK is optional.

Closing the chat leaves the backend active. Run `.\desktop\remove-shortcuts.cmd` to remove the shortcuts that setup creates. Run this command before you uninstall an installed copy. The installer removes its own Start menu entries. The shortcut removal command keeps your local data. See the [package upgrade and removal procedure](../docs/packaging.md#upgrade-and-removal).

Launcher diagnostics reside in `%LOCALAPPDATA%/EmberOS/logs/launcher.log`. Backend startup output resides in `%LOCALAPPDATA%/EmberOS/logs/backend-startup.log`. Use the foreground service if you need a terminal to stop it.

## Tray and menu

Use the EmberOS menu in the portable client. For optional tray access, use the local Pillow and pystray wheels. Base setup includes Pillow. Use the native tray backend for your OS.

On macOS and Linux, activate the same Python environment as the service.

```sh
python -m pip install --isolated --disable-pip-version-check --no-index --only-binary=:all: --find-links "$EMBER_WHEELS" Pillow pystray
python -B -m emberos.tray
```

On Windows, run `.\scripts\windows\launch.ps1` to start or reuse the local service and request tray access. Select Task control from the tray to open the compact control. Select Stop task to request cancellation.

## Optional local voice

The voice process uses local CPU speech recognition and output. It starts when you select a voice control. The service opens no audio device.

- Select Talk for push-to-talk. It requests pause before it opens the microphone.
- Select Listen to request pause when the detector finds a strong speech onset.
- Select Read & listen for speech during reply output. It requires the local SpeexDSP echo filter.
- Select Mute microphone to cancel capture or recognition.
- Select Read reply for speech output. Select Silence to stop output.

Check the task state for confirmation of a pause.
If the service, task or pause changes before activation, select the voice control again. Mute and Stop cancel the current voice turn.

The microphone waits up to 10 seconds for speech. The next 10 seconds include speech and the final quiet interval.
The detector keeps up to 300 ms of audio before the first speech frame.
It waits for at least 900 ms of quiet before recognition. A longer pause can end a request.
A short burst of noise can still interrupt a reply or pause a task.
An open preview or reply playback also requires a strong onset.
Before a required strong onset, the detector can keep up to 900 ms of tentative speech.

If the input stops early or reaches the limit, the client discards the audio. Check the task state.
Select Talk for a new request. Use a shorter request if you reached the limit.

Use Talk if echo cancellation is unavailable. Use the OS microphone permission prompt. Respect a denial of permission. Silence leaves an interrupted task paused.

### Local packs

Use Python 3.11. Use a Python installation with Tk for the portable desktop. Use the local PortAudio library for the audio adapters. Select CPU wheels and packs for the architecture and OS of your computer.

The default recognition adapter uses the Sherpa-ONNX streaming transducer API. The speech adapter uses the Piper 1.2 API and the CPU provider of ONNX Runtime. Each adapter requests one inference thread. Each voice request loads its model when necessary and releases the model after the request.

Install the base dependencies first. See the [quick start](../README.md#quick-start). Set `EMBER_WHEELS` to the directory of local voice wheels.

Run this command with the selected Python interpreter.

```sh
python -m pip install --isolated --disable-pip-version-check --no-index --only-binary=:all: --find-links "$EMBER_WHEELS" sounddevice sherpa-onnx "piper-tts==1.2.0"
```

On Windows, use the selected interpreter path and `$env:EMBER_WHEELS` in PowerShell.

The wheel directory must contain the dependencies for the selected platform. The audio adapters do not fetch packages or models. Check the availability of CPU wheels for x86-64 and ARM64 before installation.

Use trusted local ASR and TTS files. Verify their publisher license and file digests independently before use. The default speech adapters check file presence. A trusted speech catalog and automatic digest checks remain pending.

Copy the compatible ASR and TTS files to local directories. Use a 16 kHz streaming transducer with 80 feature dimensions. Keep the original Piper configuration that matches the voice. Use regular local files without links. The configuration limit is 4 MiB. The supported voice sample rate is 8,000 to 48,000 Hz.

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

Review the recognized speech. The shared local interpreter uses the current task context. A correction can require a new preview. Stop the old task before you review that revision.

Speech onset invalidates the observed approval. Use the manual controls if inference is unavailable. Press Escape twice to request Stop and mute audio.

Use one local voice request from the CLI.

```sh
python -B -m emberos.cli talk
python -B -m emberos.cli talk --listen --request-id REQUEST_ID
```

Press Ctrl+C to mute. The CLI uses the shared dialogue path for a paused task. Review the recognized text in the terminal. Confirm only if you want to send that draft for local interpretation. The default answer is No. The CLI cannot send a voice draft without an interactive terminal. Each action still requires its own permission check.

### Speech languages

Setup asks for preferred speech languages in order. Enter codes such as `fr-CA, en, es`. Leave the field empty to keep the current choice.
The Windows wizard asks when you select setup now. For a deferred installation, the prompt appears when you run interactive setup.
The portable setup asks in a terminal. Unattended setup keeps the current choice unless you supply a list.

Use `--languages fr-CA,en,es` with portable setup or `-Languages "fr-CA,en,es"` with the PowerShell script.
To change the list later, run `python -B -m emberos.voice_languages` in the installed environment.
The list stays in `config/voice-languages.json` on the device. The list affects TinyASR speech input only.
The default transducer and speech output use the languages of their own packs.

TinyASR checks your preferences against the local pack before it opens the microphone.
It tries each exact code first, then its base language. A base code can select the first available variant.
If no preference matches, the microphone stays off and the client lists the available codes.
With no preferences, the recognizer uses the manifest language. Each turn uses one language.

### Optional TinyASR pack

TinyASR can transcribe complete voice turns on one CPU thread. It uses the same microphone controls and approval rules as the default recognizer.
See the [CPU results](../benchmarks/README.md#speech-recognition). The app does not download any files.

**Caution.** The library runs native code. Use a trusted build for your OS and CPU. Keep the pack in a private directory. Never accept a digest from an untrusted pack.

1. Install PortAudio and the local `sounddevice` wheel. TinyASR does not need the Sherpa wheel.
2. Build the [pinned source](https://github.com/dkaraush/tinyasr/tree/c2e03f26442ab2e4b9e14c3919a85eede2f86d84) with Rust 1.95 and the command below.
3. Copy the library from `target/release` to a separate pack directory.
4. Verify and decompress the [model and detector](https://huggingface.co/TelegramMessenger/TinyASR/tree/0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239/models).
5. Save them as `model.tzf` and `silero_vad.onnx`.
6. Create `asr.json` in the pack directory with the format below.
7. Replace each placeholder with the lowercase SHA-256 digest of the verified local file.
8. Set `EMBEROS_TINYASR_SHA256` in the launch environment to the SHA-256 digest of the approved manifest.
9. Set `voice_asr_backend` to `"tinyasr"` under `[voice]` in `config/emberos.toml`.
10. Set `voice_asr_path` in the same section to the pack directory.
11. Restart the desktop client.

```sh
cargo rustc --release --lib --features c-api --offline --crate-type cdylib
```

The manifest uses the native library name. Use `tinyasr.dll` on Windows, `libtinyasr.dylib` on macOS or `libtinyasr.so` on Linux.
The language code must match a language in the model. The example uses the English option in `en-ru-uk.tzf.gz`.

```json
{
  "language": "en",
  "files": {
    "libtinyasr.so": "<library digest>",
    "model.tzf": "<model digest>",
    "silero_vad.onnx": "<detector digest>"
  }
}
```

To restore the default recognizer, set `voice_asr_backend` to `"sherpa"` and restore the transducer directory.

## Phase 07-desktop evidence and native acceptance

See the [capability table and native checks](../docs/verification.md#evidence-and-gaps). Native window placement, focus, accessibility, audio, and ARM64 tests remain pending.

See the [user guide](../USER_GUIDE.md) for approval, privacy, and recovery.
