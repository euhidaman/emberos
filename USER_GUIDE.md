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

## Desktop scope

Share only a window that contains no private data. Use Share window in the main desktop client or use the CLI. The service starts without a desktop grant.

1. Run the window-list command.

```sh
python -B -m emberos.cli desktop-scope list
```

2. Set EMBER_WINDOW_ID to the exact window ID from the list.
3. Confirm the window contains no private data.
4. Run the grant command.

```sh
python -B -m emberos.cli desktop-scope grant "$EMBER_WINDOW_ID" --non-private
```

5. Request the observation.

```sh
python -B -m emberos.cli operation observe_desktop
```

6. Review the exact window identity.
7. Run the approval command that the operation displays.
8. Revoke the scope when you finish.

```sh
python -B -m emberos.cli desktop-scope revoke
```

In PowerShell, use the environment variable with `$env:EMBER_WINDOW_ID`. The Windows launcher `emberos.bat` accepts the same CLI arguments. The typed read works without a language model. Language requests still require a verified local model.

Use the [desktop guide](desktop/README.md#share-a-window) for native permissions and scope selection. Use the [OCR guide](docs/offline-models.md#cpu-ocr-packs) for an explicitly selected image crop. Revoke the grant with the manual control. Stop and Pause revoke an active task's grant. Discard preview and New conversation also revoke it.

### Desktop checkbox actions

An approved observation can make the typed operation `set_desktop_checkbox` available. Use the observation ID and the control ID of an enabled checkbox. Use a fresh observation for each action.

1. Set `EMBER_OBSERVATION_ID` and `EMBER_CONTROL_ID` to the IDs from the approved observation.
2. Request the necessary boolean state with the typed operation.

```sh
python -B -m emberos.cli operation set_desktop_checkbox "{\"observation_id\":\"$EMBER_OBSERVATION_ID\",\"control_id\":\"$EMBER_CONTROL_ID\",\"checked\":true}"
```

In PowerShell, use the environment variables for the same IDs.

```powershell
$arguments = @{observation_id=$env:EMBER_OBSERVATION_ID; control_id=$env:EMBER_CONTROL_ID; checked=$true} | ConvertTo-Json -Compress
python -B -m emberos.cli operation set_desktop_checkbox $arguments
```

3. Review the exact control and requested state.
4. Approve the operation with the approval command.
5. Check the result in the application.

You can also request the change in ordinary language with a verified local model. Use Stop when necessary. The service permits one native effect for each approval.

### Review an uncertain desktop action

1. Open Desktop actions in WPF or Review desktop actions in the portable client.
2. Select the uncertain record.
3. Check the actual state in the application.
4. Confirm the manual review.
5. Share the window again.

The CLI provides the same controls.

```sh
python -B -m emberos.cli desktop-scope actions
```

Set `EMBER_RECORD_ID` to the exact uncertain record ID after you check the result.

```sh
python -B -m emberos.cli desktop-scope review_action "$EMBER_RECORD_ID" --reviewed
```

Use `$env:EMBER_RECORD_ID` in PowerShell. A manual review records your confirmation. It does not repeat the effect. The service requires a new observation and approval before another native action.

## Troubleshooting

Use the normal OS permission prompts. A missing native adapter makes its capability unavailable. The service performs no passive desktop or clipboard observation at startup. See the [capability table](docs/verification.md#evidence-and-gaps).

If the desktop fails to open, check the service status in the CLI. If a model request fails, check the local pack and native runtime. Use Stop to cancel an active task.

The legacy `install`, `uninstall`, and `stop` CLI commands apply to a registered Windows service. Use the foreground service for routine use on all three systems.
