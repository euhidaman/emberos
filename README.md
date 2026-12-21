# EmberOS

<p align="left">
  <img src="https://img.shields.io/badge/AI-Local%20First-4caf50?style=flat-square" alt="Local AI">
  <img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" alt="License: MIT">
</p>

**A Local Agentic Intelligence Layer for your Operating System**

EmberOS is a local-first desktop assistant for Windows, macOS, and Linux. The current branch extends the Windows prototype. The assistant uses local models and deterministic tools for file tasks, system queries, and desktop actions. See the capability table in the desktop guide for verified features and gaps.

## Platform targets

Windows, macOS, and Linux are product targets. The assistant must work on a CPU-only computer without model packs for its deterministic tasks. The Python service, CLI, and task controls have a shared runtime. WPF remains a Windows option.

The optional voice process has push-to-talk, speech-onset pause, local speech output, and an echo cancellation adapter. The desktop clients show the microphone state and recognized speech. See the [desktop guide](desktop/README.md#optional-local-voice) for local voice packs, portable entry points, native smoke tests, and current evidence. The native desktop and audio checks remain incomplete.

## Offline inference

The service starts with no model process. Direct file and task commands use no weights. A request that needs inference selects a compatible local pack. The runtime releases the model after each completion.

CPU execution is the default. The default limit is two inference threads, a context of 4,096 tokens, and 512 output tokens. The model process has a 3,072 MiB memory limit and a 120-second request limit. The service checks available memory before it starts a model.

The publisher catalog supports SmolLM2 360M, Qwen3 0.6B, Bonsai 1.7B, Bonsai 2 2B, BitNet, and Needle 3 data. Each model needs a separately approved native runtime. Needle 3 stays disabled until EmberOS has a verified native Cactus runtime and proposal API. Live inference remains unverified.

Use local Python wheels and model files for offline setup on each OS. Windows setup also accepts local BitNet data and a separately approved runtime release. See the [offline model pack instructions](desktop/README.md#offline-model-packs).

## Local access and approvals

Start the service under your user account. The loopback health check returns a fixed liveness response. All other API routes require the current user's credential. The clients verify the local listener before they send a credential or a query.

The service binds to IPv4 loopback. The API credential changes each time the service starts. On Windows, DPAPI protects the credential for the current user. On macOS and Linux, the runtime directory and credential file have user-only permissions.

The service uses one action policy for direct requests, manifest intents, and JSON tool proposals. The policy checks tool names, arguments, and resolved targets. Destructive, privileged, or external actions require an exact preview and approval. A preview expires after 300 seconds. The old confirmation cannot authorize a different plan. A model can propose actions only. Arbitrary shell commands are prohibited.

The CLI and desktop clients retain Stop independently of the model. File effects use the shared recovery journal. See the [policy smoke checks and evidence](desktop/README.md#local-policy-and-api-access).

## File recovery

The file journal protects moves, renames, deletes, copies, file writes, and document output. It also covers new directories and supported archive and media output. The service uses the same journal on Windows, macOS, and Linux.

1. Enter `undo` to preview the last job.
2. Enter `undo job JOB_ID` to preview a specific job. Use `:snapshots` in the CLI to find recent job IDs.
3. Select `undo file N` in the preview to recover one entry.
4. Approve the exact preview. Use the current approval token when the CLI requests it.

Undo compares file identities and contents. It preserves files with edits, replacement files, and pre-existing directories. The service restores a displaced original only to a vacant path. A conflict can require manual recovery.

The journal resides in `data/backups`. Private stage directories with names of the form `.emberos-ACTION_ID` retain originals on their source volumes. Keep the journal and these directories until recovery is complete.

The default backup limit is 1 GiB of file data and 4,096 records. Set `snapshot_max_bytes` in the `[agent]` section of `config/emberos.toml` to change the byte limit. The default retention period for completed recovery records is seven days. The service retains active, uncertain, and legacy backups for review.

See the [recovery tests and limits](desktop/README.md#file-recovery-and-crash-checks) for native observations and gaps.

## ✨ Key Features

- **Local inference:** The assistant uses a local runtime. A browser request requires approval.
- **⚡ Super-efficient Runtime:** Built alongside `llama.cpp` and `bitnet.cpp` loading tools to execute small footprint models like the 1.58-bit model configurations.
- **Desktop integration:** The policy checks native capabilities before dispatch. Platform verification continues.
- **File recovery:** Use Undo to recover journaled moves, deletes, copies, file writes, and document output.
- **🧠 Continuous Memory:** Keep track of personal facts and persistent preferences spanning throughout conversational sessions via native snapshot storage.
- **🎨 Rich Multi-Modal Interface:** Utilize either the robust native terminal REPL or the convenient desktop GUI.

## 🚀 Quick Start

### Prerequisites

Use Python 3.11 on Windows, macOS, or Linux. Install the CPU dependencies from an authorized offline wheel directory. Use Tk for the portable desktop. WPF remains available on Windows.

### Install the local dependencies

On macOS or Linux, create a local Python environment.

```sh
python3.11 -m venv env/venv
env/venv/bin/python -m pip install --no-index --only-binary=:all: --find-links "$EMBEROS_WHEELS" requests click rich prompt-toolkit psutil
```

On Windows, install Python 3.11 from local media or use the existing EmberOS interpreter. Run the setup command with the local wheel directory.

```powershell
.\setup.ps1 -OfflineWheels $env:EMBER_WHEELS -CpuOnly
```

See the [desktop guide](desktop/README.md#local-packs) for speech dependencies.

### Start the local service

Use the selected Python interpreter in the project directory.

```sh
python -B -m emberos.service
```

Open a second terminal. Submit a direct query or start the portable client.

```sh
python -B -m emberos.cli query "list tasks"
python -B -m emberos.gui
```

On Windows, run `desktop\launch.cmd` for WPF after the service starts. Use `launch.ps1` for the per-user tray.

No model pack is necessary for direct file and task commands. Use the CPU defaults. Check the [capability table](desktop/README.md#evidence-and-gaps) for native gaps.

## 🎮 Interfaces

Current start up information in my development mode -->

```cmd
env\python-embed\python.exe -m emberos.service
```

Once the backend is live, command your agent easily using either GUI or CLI options:

**Launch the CLI Terminal REPL:**
```powershell
.\emberos.bat repl
```

**Launch the Graphical Desktop UI:**
```powershell
.\emberos.bat gui
```

## 🤖 Example Prompts

EmberOS fundamentally responds to practical, every-day scenarios:
- *"Find all PDFs in my Downloads folder"*
- *"Organize my desktop by creating folders for Images and Documents"*
- *"How much memory is currently available globally?"*
- *"Remember to review README.md"*
- *"Launch Spotify and open Chrome"*

## 📖 External Documentation
- Read the **[User Guide](USER_GUIDE.md)** for exhaustive details on CLI features, troubleshooting, and architectural flows.

## 🏗️ Core Architecture
- **EmberOS service:** Maintains task state and the local model runtime under the current user account.
- **CLI/GUI Clients**: Use the authenticated local API on each supported platform.
- **Memory File Systems**: Resides natively inside `data\vectors` and basic snapshots inside `data\backups\`.

---

*EmberOS — Private. Local. Efficient.*