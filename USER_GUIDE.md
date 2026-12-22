# EmberOS user guide

Use the [installation instructions](README.md#quick-start) to start the service and your client. Use the current user's account for routine use. Press Ctrl+C in the service terminal to stop the foreground service.

In this guide, `python` refers to the selected Python 3.11 interpreter. On Windows, use `emberos.bat` in place of `python -B -m emberos.cli`.

## Text and speech requests

Type or dictate the complete request. Include the target and any conditions. A verified local model interprets the request with the available capability schemas.

Use the [offline model pack instructions](docs/offline-models.md) to add inference. Manual controls remain available if the model is absent, busy, or incompatible.

Use `python -B -m emberos.cli query "YOUR REQUEST"` for one request. Run `python -B -m emberos.cli repl` for a conversation. With redirected standard input, the REPL reads one request per line.

Select New conversation in the main desktop panel to start an independent request when the service is idle. The CLI has the same control.

```sh
python -B -m emberos.cli new-conversation
```

This control cancels the previous preview and keeps prior records. Use the [voice guide](desktop/README.md#optional-local-voice) for speech.

## Control a task

- Select Pause or Stop in the desktop client.
- Press Escape twice to request Stop.
- Select Resume to continue a paused task.
- Select Mute microphone to cancel a voice request.

Run the CLI status command to find the active request ID. Use the exact ID in the task control command.

```sh
python -B -m emberos.cli status
python -B -m emberos.cli task-control pause REQUEST_ID
python -B -m emberos.cli task-control resume REQUEST_ID
python -B -m emberos.cli task-control interrupt REQUEST_ID
```

Silence or unavailable inference leaves a task paused. Use `dialogue REQUEST_ID TEXT` to submit a follow-up to a paused task. Review a proposed revision after Stop. Approve its new preview separately.

## Review actions

**Caution.** Linux CPU tests with Needle 3 exposed tool selection errors. Check each proposed action and its arguments before approval.

The review panel shows the exact operation and target. An approval expires after 300 seconds. A new request cancels an older preview.

1. Read the preview.
2. Check each target and argument.
3. Select Confirm or Cancel preview.

The CLI displays the corresponding approval commands. Use the current approval ID, request ID, and generation. Text in chat cannot approve an action.

The CLI `operation` command accepts typed arguments as a JSON object in its separate program interface. Run `python -B -m emberos.cli tools` to inspect the current schemas. All operations pass through the shared policy.

## File recovery

The journal records approved file effects, including moves, deletes, copies, writes, and supported archive and media output.

1. Select Undo in the desktop or run `python -B -m emberos.cli recover`.
2. Review the job ID and the exact paths.
3. Select a record number if you must recover one entry.
4. Approve the new preview.

Run `python -B -m emberos.cli snapshots` to find earlier job IDs. Run `python -B -m emberos.cli recover --job-id JOB_ID` to request an exact job. The CLI displays a command to select one recovery record.

Undo checks file identities and contents. It preserves changed files, replacement files, and pre-existing directories. The service restores a displaced original only to a vacant path.

If recovery reports a conflict, keep the current file and its backup. Use the file manager to copy the retained original to a vacant path.

Keep the journal in `data/backups` and private stage directories of the form `.emberos-ACTION_ID` until recovery is complete. The stage retains originals on their source volumes.

The default backup limit is 1 GiB of file data and 4,096 records. Set `snapshot_max_bytes` in the `[agent]` section of `config/emberos.toml` to change the byte limit. The default retention period for completed records is seven days. The service retains active, uncertain, and legacy backups for review.

## Local records and privacy

| Location | Contents |
| --- | --- |
| `config/` | Local configuration |
| `data/ember.db` | Conversation records, notes, and tasks |
| `data/cli_history` | Interactive CLI history |
| `data/backups/` | Recovery journal |
| `data/model-runtimes/` | Native runtime approvals and private launch copies |
| `logs/` | Local diagnostic records |
| `models/packs/` | Verified model packs |

The service stores text history locally. Voice transcripts and their dialogue records use bounded session memory. Raw speech stays in memory. Text you enter manually follows the text history rules.

Run `python -B -m emberos.cli history` for recent records in the current conversation. Select History in the desktop for recent records across conversations. Run `python -B -m emberos.cli config` for loaded configuration values.

The service uses authenticated IPv4 loopback. The OS account is the API principal. Other applications under that account can use its credential. The credential changes on each service start. DPAPI protects it on Windows. POSIX systems require user-only access to its directory and file.

| Platform | Runtime directory |
| --- | --- |
| Windows | `%LOCALAPPDATA%/EmberOS/runtime` |
| macOS | `~/Library/Application Support/EmberOS/runtime` |
| Linux | `$XDG_RUNTIME_DIR/emberos` or `~/.local/state/emberos/runtime` |

Set `EMBEROS_RUNTIME_DIR` to use a different user-owned directory. Use the same value for the service and each client.

## Troubleshooting

Use the normal OS permission prompts. A missing native adapter makes its capability unavailable. The service performs no passive desktop or clipboard observation at startup. See the [capability table](docs/verification.md#evidence-and-gaps).

If the desktop fails to open, check the service status in the CLI. If a model request fails, check the local pack and native runtime. Use Stop to cancel an active task.

The legacy `install`, `uninstall`, and `stop` CLI commands apply to a registered Windows service. Use the foreground service for routine use on all three systems.
