# EmberOS desktop and voice

EmberOS has a portable Tk client for Windows, macOS, and Linux. Windows also has a WPF client. Both clients use the shared local service and task state.

See the [quick start](../README.md#quick-start) for installation and launch commands.

## Compact task control

The compact control appears during an active task. Select Pause, Stop, or Details. Press F6 in the main panel to open the control. Press Escape twice to request Stop.

Move the control with its flame mark or the native window frame. The client saves its location locally. WPF uses a translucent surface when Windows permits it. Tk uses an opaque surface. On Wayland, the compositor manages the window.

Select Details for the main panel. Review the exact preview there. The compact control has no approval buttons. The progress track shows verified outcomes when the total is available. A static dot appears when the total is unknown.

Select History for recent results and exceptions. Select Undo for recovery. Select New conversation when the service is idle to start a separate local context.

## Windows shortcuts

Run `desktop\install-shortcuts.cmd` as the intended Windows user. Setup also creates the shortcuts unless you specify `-SkipShortcuts`. Open EmberOS from the Desktop or Start menu.

The shortcut reuses the authenticated local API or starts the installed Python service. It supports the embedded interpreter and the virtual environment. It uses the Windows .NET Framework compiler for WPF. The direct WPF launch uses the same configured API port as the service. An SDK is optional.

Closing the chat leaves the backend active. Run `desktop\remove-shortcuts.cmd` to remove the shortcuts. The command keeps your local data.

Launcher diagnostics reside in `%LOCALAPPDATA%/EmberOS/logs/launcher.log`. Backend startup output resides in `%LOCALAPPDATA%/EmberOS/logs/backend-startup.log`. Use the foreground service if you need a terminal to stop it.

## Tray and menu

Use the EmberOS menu in the portable client. For optional tray access, install Pillow and pystray from the local wheel directory. Use the native tray backend for your OS.

On macOS and Linux, activate the same Python environment as the service.

```sh
python -m pip install --isolated --disable-pip-version-check --no-index --only-binary=:all: --find-links "$EMBER_WHEELS" Pillow pystray
python -B -m emberos.tray
```

On Windows, run `launch.ps1` to start or reuse the local service and request tray access. Select Task control from the tray to open the compact control. Select Stop task to request cancellation.

## Optional local voice

The voice process uses local CPU speech recognition and output. It starts when you select a voice control. The service opens no audio device.

- Select Talk for push-to-talk. It requests pause before it opens the microphone.
- Select Listen to request pause at detected speech onset.
- Select Read & listen for speech during reply output. It requires the local SpeexDSP echo filter.
- Select Mute microphone to cancel capture or recognition.
- Select Read reply for speech output. Select Silence to stop output.

Use Talk if echo cancellation is unavailable. Use the OS microphone permission prompt. Respect a denial of permission. Silence leaves an interrupted task paused.

### Local packs

Use Python 3.11. Use a Python installation with Tk for the portable desktop. Use the local PortAudio library for the audio adapters. Select CPU wheels and packs for the architecture and OS of your computer.

The recognition adapter uses the Sherpa-ONNX streaming transducer API. The speech adapter uses the Piper 1.2 API and the CPU provider of ONNX Runtime. Each adapter requests one inference thread. Each voice request loads its model when necessary and releases the model after the request.

Install the base dependencies first. See the [quick start](../README.md#quick-start). Set `EMBER_WHEELS` to the directory of local voice wheels.

Run this command with the selected Python interpreter.

```sh
python -m pip install --isolated --disable-pip-version-check --no-index --only-binary=:all: --find-links "$EMBER_WHEELS" sounddevice sherpa-onnx "piper-tts==1.2.0"
```

On Windows, use the selected interpreter path and `$env:EMBER_WHEELS` in PowerShell.

The wheel directory must contain the dependencies for the selected platform. The audio adapters do not fetch packages or models. Check the availability of CPU wheels for x86-64 and ARM64 before installation.

Use trusted local ASR and TTS files. Verify their publisher license and file digests independently before use. The speech adapters check file presence. A trusted speech catalog and automatic digest checks remain pending.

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

Review the recognized speech. The shared local interpreter uses the current task context. A correction can require a new preview. Stop the old task before you review that revision.

Speech onset invalidates the observed approval. Use the manual controls if inference is unavailable. Press Escape twice to request Stop and mute audio.

Use one local voice request from the CLI.

```sh
python -B -m emberos.cli talk
python -B -m emberos.cli talk --listen --request-id REQUEST_ID
```

Press Ctrl+C to mute. The CLI uses the shared dialogue path for a paused task. Review the recognized text and result.

## Phase 07-desktop evidence and native acceptance

See the [capability table and native checks](../docs/verification.md#evidence-and-gaps). Native window placement, focus, accessibility, audio, and ARM64 tests remain pending.

See the [user guide](../USER_GUIDE.md) for approval, privacy, and recovery.
