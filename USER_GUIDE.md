# EmberOS user guide

EmberOS is a local desktop assistant for Windows, macOS, and Linux. The assistant uses approved local models and typed operations. CPU execution is the default. See the [desktop guide](desktop/README.md#evidence-and-gaps) for tested capabilities and native gaps.

## Start the assistant

Use the selected Python 3.11 interpreter from the project directory.

1. Install the local CPU dependencies. See the [offline setup instructions](desktop/README.md#offline-model-packs).
2. Start the service with `python -B -m emberos.service`.
3. Start the portable desktop with `python -B -m emberos.gui`.
4. On Windows, use `desktop\launch.cmd` if you prefer WPF.

Open another terminal for program controls. Run `python -B -m emberos.cli --help`. Press Ctrl+C in the service terminal to stop the service.

## Text and speech requests

Type or dictate the complete request. Include the target and any conditions. The local model interprets the request with the available capability schemas. The model can ask for clarification or propose actions for review.

The model must be compatible with an approved local runtime. If it is unavailable, the service reports that state. Manual controls remain available.

Select Talk for a voice request. Select Listen to request pause at speech onset. Use the OS permission prompts for the microphone. Review the transcript. If an earlier task remains active, stop it before you send the transcript. See the [optional voice guide](desktop/README.md#optional-local-voice).

## Control a task

- Select Pause or Stop in the desktop client.
- Press Escape twice to request Stop.
- Select Resume to continue a paused task.
- Select Mute microphone to cancel a voice request.

Use `emberos status` to find the active task ID. Use `emberos task-control pause TASK_ID`, `emberos task-control resume TASK_ID`, or `emberos task-control interrupt TASK_ID` in another terminal.

Silence or unavailable inference leaves a task paused. Use the visible manual controls.

## Review actions

The review panel shows the exact operation and target. A new request cancels an older preview. An approval expires after 300 seconds.

1. Read the preview.
2. Check each target.
3. Select Confirm or Cancel preview.

The CLI displays the corresponding approval commands. Use the current token, request ID, and generation. Text in chat cannot approve an action.

The `operation` CLI command accepts typed arguments as a JSON object in its separate program interface. Use `emberos tools` to inspect the current schemas. All operations pass through the same policy.

## Recover files

The journal records approved file effects. Recovery checks file identities and preserves conflicts for manual review.

1. Select Undo in the desktop or run `emberos recover`.
2. Review the job ID and the exact paths.
3. Select a record number if you must recover one entry.
4. Approve the new preview.

Run `emberos snapshots` to find earlier job IDs. Run `emberos recover --job-id JOB_ID` to request an exact job. The CLI displays a command to select one recovery record.

If recovery reports a conflict, keep the current file and its backup. Use the file manager to copy the retained original to a vacant path. See the [file recovery instructions](README.md#file-recovery).

## Local records

| Location | Contents |
| --- | --- |
| `config/` | Local configuration |
| `data/ember.db` | Conversation records, notes, and tasks |
| `data/backups/` | Recovery journal |
| `logs/` | Local diagnostic records |
| `models/packs/` | Verified model packs |

Run `emberos history` for recent records in the current service session. Run `emberos config` for the local configuration. Keep recovery records and private stage directories until recovery is complete.

## Native support

The installed application catalog and desktop permissions depend on the active OS. A missing native adapter makes its capability unavailable. Use the normal OS permission prompts. Use only verified model packs. See the [capability table](desktop/README.md#evidence-and-gaps) for evidence.

If the desktop fails to open, check service status in the CLI. If a model request fails, check the local pack and runtime. Use Stop to cancel an active task.
