# EmberOS user guide

Use the [installation instructions](README.md#quick-start) to start the service and your client. Use the current user's account for routine use. Press Ctrl+C in the service terminal to stop the foreground service.

In this guide, `python` refers to the selected Python 3.11 interpreter. On Windows, use `.\scripts\windows\emberos.bat` in place of `python -B -m emberos.cli`.

## Side panel

The portable desktop has a side panel on Windows, macOS and Linux.
The Windows WPF client has separate controls.

1. Start the local service.
2. Open the portable desktop.
3. Press **F7** or select **View → Side panel**.

To start directly in the panel, run `python -B -m emberos.gui --panel`.
On Windows, use `.\scripts\windows\emberos.bat gui --panel`.
Select **Full view** to return to the main window.

### Ask a question

1. Type your question. For example, “How much RAM is free?”
2. Select **Send**.
3. Check the proposed action.
4. Select **Confirm** if the action matches your question.
5. Select **Cancel** if the action is wrong.

A typed question needs a compatible local model. Select **New chat** before each new request with a single-request model.
Select **Talk** to open the voice controls in the main window.

### Check the computer

Select **Check computer** to measure memory, drive space and processor use.
The panel samples processor use for one second. On a shared computer, the figures describe the host.
The check does not close apps or free memory. It needs no model.

### Group related files

1. Select **Group files**.
2. Choose a local folder.
3. Check the proposed groups.
4. Scroll down to check the full source and destination paths.
5. Select **Confirm** to move the files or **Cancel** to leave them in place.

EmberOS compares word use in UTF-8 text and Markdown files with the extensions `.txt`, `.md` and `.markdown`.
It checks only the selected folder. The limits are 4,096 entries, 64 eligible documents and 64 KiB per document.
The CPU compares every pair in each group. Similar words can give a false match.
Numbered folder names keep words from your documents out of the names.
EmberOS skips unsupported files and files without a match. This control needs no model.

### Undo a change

1. Select **Undo**.
2. Check the list of changes.
3. Select **Confirm** to undo the listed changes.

To choose one record, select **Full view** before you confirm. If a conflict occurs, check the result for each file.

## Text and speech requests

Ask in your own words. For example, try “What is on my list for today?” or “Can you read this file for me?”
Use **Choose file** to add a file location to your draft. You can edit the draft before you send it.
**Attach files** gives a local chat model access to document contents when you send the request.

For example, ask “Can you rename this video to trip.mp4?” in the main window.
Select the words “this video” and choose **Choose file**. The file location replaces the selected words.
You can also put the cursor where you want the file location. Check your draft before you select **Send**.
Check the file location and new name before you select **Confirm**. Select **Cancel preview** if the proposal is wrong.
A local chat model can ask a follow-up question. The single-request model needs a new conversation for each task.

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

A pause can outlast the original request connection. If the client shows an unknown outcome, check the task state before another request. Stop targets the active service task first. If a task has no result yet, Stop can also cancel its submission. A service restart invalidates old previews.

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
| `data/ember.db` | Conversation records, notes, note recovery, tasks, consent, and search indexes |
| `data/cli_history` | Legacy CLI history |
| `data/vectors/` | Legacy vector index |
| `data/backups/` | Recovery journal |
| `data/model-runtimes/` | Native runtime approvals and private launch copies |
| `logs/` | Local diagnostic records |
| `models/packs/` | Verified model packs |

Consent is off by default for text conversations and saved notes. Select History, then Local memory in the desktop. Use the same source controls on Windows, macOS, and Linux. The CLI also provides all memory controls.

```sh
python -B -m emberos.cli memory status
python -B -m emberos.cli memory consent conversations --enable
python -B -m emberos.cli memory consent notes --enable
```

Text conversation consent permits the service to save future text records. Voice, tool results, documents, and dialogue with private task data use bounded session memory. A session with a detected secret also stays in RAM. The service retains at most 24 volatile records, with a 1 MiB limit per record.

The privacy filter checks for recognizable credentials, private keys, email addresses, payment card numbers, and some labeled identifiers. It cannot identify every sensitive record. The CLI uses no persistent input history. Clipboard history stays off. The service needs no model for the memory controls.

Each note save and replacement requires a separate review. With consent, the local model can propose `note_save`, `note_query`, `note_update`, or `conversation_search`. The authenticated CLI can also request these typed operations. The service checks the source again before an effect.

### Search and inspection

Search uses literal phrase matches in SQLite FTS5. The search returns the source, record ID, date, and session ID or note title. SQLite tokenizes the phrase. Use a query of at most 1,024 bytes and a result limit from 1 to 50.

```sh
python -B -m emberos.cli memory search notes EmberOS
python -B -m emberos.cli memory inspect conversations
python -B -m emberos.cli memory export notes notes.jsonl
```

Inspect retained records when the service is idle. Finish or cancel an open review before search, inspection, or export. Legacy records remain available for inspection after an upgrade. Consent enables the index for eligible records. Large records and records with detected secrets stay outside the index.

Use the `next` and `revision` values from an inspection page for the next page. Supply them with `--after` and `--revision`. Export reads one source revision and creates a new JSON Lines file. If the source changes, export fails and removes the incomplete file. Select a private export location outside the code repository.

The persistent record limit is 128 KiB. Most inspection pages have a 512 KiB limit. A page can contain one legacy record of up to 16 MiB. Use the local SQLite database for a larger legacy record. Install a Python build with SQLite FTS5 if search is unavailable. Manual controls and session memory remain available. Optional embeddings are disabled. Use the separate Suggestions control to permit one idle proposal.

### Retention and removal

Set the retention period in days. Zero retains records until removal or the configured record limit. The default limits are 10,000 conversation records and 10,000 saved notes. Legacy notes above the limit remain available until removal. The service uses UTC record dates. A replacement note gets a new date. The service applies the age limit at startup and when a source is in use.

```sh
python -B -m emberos.cli memory retention conversations 30 --yes
python -B -m emberos.cli memory consent conversations --disable
python -B -m emberos.cli memory remove notes --yes
python -B -m emberos.cli memory remove all --yes
```

Revocation removes the search index and ends new persistence for the source. Inspection and export remain available. Consent, retention, and removal start a new conversation and invalidate earlier reviews. Positive retention and removal also clear shared legacy memory copies because their source records can overlap.

Removal deletes the selected source records and their search indexes. Note removal also deletes the prior note used for recovery. It clears session memory, pending note reviews, and the desktop history view. Use `remove all` to remove mixed records from both sources. The service clears unused SQLite pages and the WAL. It also removes recognized legacy vector files and clears legacy CLI history and app logs.

File recovery records, explicit tasks, and user export files have their own lifetimes. Physical media erasure and OS backup removal require the user's storage controls. An unrecognized legacy vector directory remains pending until the user reviews the path. Run `memory status` to retry pending cleanup. An external SQLite reader can also delay cleanup. Close the reader and check status again.

### Replace a note

1. Inspect saved notes and identify the note ID.
2. Prepare a JSON file with text strings for `title` and `content`, and an array of text strings for `tags`.
3. Replace NOTE_ID in the command with the exact note ID.
4. Run the preview command.

```sh
python -B -m emberos.cli memory note-preview NOTE_ID --file replacement.json
```

5. Inspect the current note and the proposed replacement.
6. Replace UPDATE_ID with the exact ID from the preview.
7. Confirm the replacement.

```sh
python -B -m emberos.cli memory note-apply UPDATE_ID --yes
```

Use `memory note-cancel` to discard the preview. The service keeps one preview in RAM for up to 300 seconds. The service compares the note and source revision in one SQLite transaction before replacement. A concurrent change requires a new review.

The note store keeps one prior eligible note in the same database after an approved replacement. The replacement and prior record commit in one transaction. The prior record retains its original date. A new note source revision, retention expiry, or note consent withdrawal clears this recovery record.

1. Select Review note recovery in Local memory.
2. Review the current note and the prior note.
3. Select Restore note and confirm the exact review.

The same controls are available from the CLI.

```sh
python -B -m emberos.cli memory note-recovery
python -B -m emberos.cli memory note-restore RECOVERY_ID --yes
```

Use a new recovery review after a service restart. The recovery record persists across a restart. The review ID expires after 300 seconds. Restoration checks both note versions before replacement. Inspection and export include the prior record with `record_type` set to `note_recovery`.

### Optional suggestions

The service starts without scheduled suggestions. Each schedule permits one proposal from a selected saved note or ordinary saved conversation record. Source consent and a verified local text model are necessary. A request can contain your own purpose for the suggestion.

1. Inspect the consented memory source and identify its record ID.
2. Open Suggestions in the desktop.
3. Select the source and enter the record ID.
4. Enter an optional request.
5. Select Schedule suggestion and confirm the source.
6. Leave the service and desktop idle.
7. Open Suggestions and select Review suggestion.
8. Read the source reference, expiration time, draft, and exact steps.
9. Select Accept suggestion or Cancel suggestion.

The CLI has the same controls. Replace RECORD_ID and SUGGESTION_ID with the IDs from inspection and review.

```sh
python -B -m emberos.cli suggestions schedule RECORD_ID --source notes --yes
python -B -m emberos.cli suggestions status
python -B -m emberos.cli suggestions accept SUGGESTION_ID --yes
python -B -m emberos.cli suggestions cancel SUGGESTION_ID
```

Use `--source conversations` for a saved text record. Use `--request` to supply optional text. The service offers the exact selected note for replacement. Conversation suggestions return reviewable text or a question. Message drafts remain unsent. You can copy the draft from the review.

The service and desktop must be idle for 60 seconds before the model can start. The service requires external power or a computer without a battery. It requires at least 256 MiB of available memory and CPU use of at most 50 percent for other work. The model also has its normal verified memory, thread, context, and time limits.

Windows uses the current input session. macOS requires the local `pyobjc-framework-Quartz` package and Input Monitoring permission for idle state. Use authorized offline wheels. Use the native prompt or System Settings to grant permission. Linux uses the native X11 Screen Saver library or the local session manager for idle state. Wayland uses the session manager's native idle hint. A missing idle or resource measurement suspends the schedule.

The service checks again every 10 seconds while a schedule waits. A schedule expires after 15 minutes. The service checks idle, consent, and resources every 2 seconds during inference. A failed check stops the proposal. Schedule a new proposal after the failure. The service keeps a ready suggestion in RAM for at most 300 seconds. A new service task, new conversation, correction, or consent change cancels the schedule or review. A service restart clears all suggestions.

The service checks the saved record before it shows a suggestion. If another writer delays cleanup, the service still rejects expired records. If the service cannot verify the source, it cancels the suggestion. The next memory operation retries cleanup.

The model can propose only a replacement for the selected note or draft text. The service checks the source, revision, current permission, and exact approval before a replacement. A duplicate or expired acceptance fails. The foreground controls take priority over the background task. Stop remains available during inference.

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

In PowerShell, use the environment variable with `$env:EMBER_WINDOW_ID`. The Windows launcher `.\scripts\windows\emberos.bat` accepts the same CLI arguments. The typed read works without a language model. Language requests still require a verified local model.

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
