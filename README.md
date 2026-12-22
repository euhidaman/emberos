# EmberOS

**A Local AI Agentic Layer for your Operating System**

EmberOS is a desktop assistant for Windows, macOS, and Linux. It uses local models to propose actions from the tools available on your computer. The [desktop guide](desktop/README.md) lists the features and test results for each platform.

## Platform targets

Windows, macOS, and Linux are product targets. The assistant uses CPU execution by default. Manual controls and diagnostics work without model packs. The Python service, CLI, and task controls have a shared runtime. WPF remains a Windows option.

The main panel and compact task control share the service task state. Use Pause, Stop, and Details in the soft-blue control. Use the main panel for approval, History, New conversation, and Undo. See the [desktop acceptance procedure](desktop/README.md#phase-07-desktop-evidence-and-native-acceptance) for the current platform gaps.

The optional voice process has push-to-talk, speech-onset pause, local speech output, and an echo cancellation adapter. The desktop clients show the microphone state and recognized speech. See the [desktop guide](desktop/README.md#optional-local-voice) for local voice packs, portable entry points, native smoke tests, and current evidence. The native desktop and audio checks remain incomplete.

## Offline inference

The service starts with no model process. Each text or speech request requires a verified local model. The runtime selects a compatible pack and releases it after each completion.

CPU execution is the default. The default limit is two inference threads, a context of 4,096 tokens, and 512 output tokens. The model process has a 3,072 MiB memory limit and a 120-second request limit. The service checks available memory before it starts a model.

The publisher catalog supports SmolLM2 360M, Qwen3 0.6B, Bonsai 1.7B, Bonsai 2 2B, BitNet, and Needle 3 data. Each model needs a separately approved native runtime. Needle 3 uses the pinned Cactus 4.2.2 CPU library for one-action proposals. Each proposal requires exact user approval. A local text model supplies answers, documents, and conversation context. A Linux CPU test exposed errors in tool selection. Review each proposed action and its arguments before you approve it.

Use local Python wheels and model files for offline setup on each OS. Windows setup also accepts local BitNet data and a separately approved runtime release. See the [offline model pack instructions](desktop/README.md#offline-model-packs).

## Local access and approvals

Start the service under your user account. The loopback health check returns a fixed liveness response. All other API routes require the current user's credential. The clients verify the local listener before they send a credential or a query.

The service binds to IPv4 loopback. The API credential changes each time the service starts. On Windows, DPAPI protects the credential for the current user. On macOS and Linux, the runtime directory and credential file have user-only permissions.

The interpreter receives the complete request and available capability groups. It obtains schemas from the active registry. The model can request more schemas, answer, ask a question, or propose typed steps.

The policy checks the entire plan, including arguments, dependencies, and current target identities. All effects and private reads require an exact preview and approval. A preview expires after 300 seconds. Only an authenticated approval event for that preview can authorize the action.

The chat input accepts ordinary language. Use separate program controls for manual operations, approval, Pause, Stop, and Undo. Arbitrary shell execution is prohibited.

The CLI and desktop clients retain Stop independently of the model. File effects use the shared recovery journal. See the [policy smoke checks and evidence](desktop/README.md#local-policy-and-api-access).

## File recovery

The file journal protects moves, renames, deletes, copies, file writes, and document output. It also covers new directories and supported archive and media output. The service uses the same journal on Windows, macOS, and Linux.

1. Select Undo in the desktop client or run `emberos recover`.
2. To recover a specific job, get its ID with `emberos snapshots`.
3. Run `emberos recover --job-id JOB_ID`.
4. To recover one entry, select its record number in the preview.
5. Approve the exact preview with the visible controls or the displayed CLI command.

Undo compares file identities and contents. It preserves files with edits, replacement files, and pre-existing directories. The service restores a displaced original only to a vacant path. A conflict can require manual recovery.

The journal resides in `data/backups`. Private stage directories with names of the form `.emberos-ACTION_ID` retain originals on their source volumes. Keep the journal and these directories until recovery is complete.

The default backup limit is 1 GiB of file data and 4,096 records. Set `snapshot_max_bytes` in the `[agent]` section of `config/emberos.toml` to change the byte limit. The default retention period for completed recovery records is seven days. The service retains active, uncertain, and legacy backups for review.

See the [recovery tests and limits](desktop/README.md#file-recovery-and-crash-checks) for native observations and gaps.

## ✨ Key Features

- **Local inference:** The assistant uses a local runtime. A browser request requires approval.
- **Local runtimes:** Use approved CPU builds of llama.cpp and BitNet with compatible model packs.
- **Desktop integration:** The policy checks native capabilities before dispatch. Platform verification continues.
- **File recovery:** Use Undo to recover journaled moves, deletes, copies, file writes, and document output.
- **Local memory:** Review session records and save notes through the local service.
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

Open a second terminal. Submit a language request or start the portable client.

```sh
python -B -m emberos.cli query "list tasks"
python -B -m emberos.gui
```

On Windows, run `desktop\launch.cmd` for WPF after the service starts. Use `launch.ps1` for the per-user tray. On macOS and Linux, use the EmberOS menu. Start the tray with **python -B -m emberos.tray** when the native tray backend is available.

Use the CPU defaults. Manual program controls work when the model is unavailable. Check the [capability table](desktop/README.md#evidence-and-gaps) for native gaps.

## Interfaces

Use `python -B -m emberos.cli --help` to list the program controls. Use the same interpreter for setup, the service, and the client.

The CLI `repl` and `query` commands accept language. Use `operation` for explicit typed arguments, `approval` for a reviewed preview, and `task-control` for an active task. Use `tools` to inspect available schemas. See the [user guide](USER_GUIDE.md).

## 📖 External Documentation
- Read the **[User Guide](USER_GUIDE.md)** for exhaustive details on CLI features, troubleshooting, and architectural flows.

## 🏗️ Core Architecture
- **EmberOS service:** Maintains task state and the local model runtime under the current user account.
- **CLI/GUI Clients**: Use the authenticated local API on each supported platform.
- **Local memory:** SQLite retains conversation records and notes. The recovery journal resides in `data/backups`.

---

*EmberOS — Private. Local. Efficient.*