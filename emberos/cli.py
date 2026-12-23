"""CLI interface for EmberOS — Rich-styled REPL with prompt-toolkit."""

from dataclasses import asdict
import json
import os
import sys
import threading
from uuid import uuid4
import time
from pathlib import Path
from urllib.parse import urlsplit

import click
import requests
from emberos.local_access import api_base, api_get, api_post, api_language, local_session, local_request

from emberos.config import load_config
from emberos.platform_runtime import runtime_python

ROOT_DIR = Path(__file__).resolve().parent.parent

# ── Ember colour palette ──────────────────────────────────────────
EMBER_SKY         = "#82c9ff"
EMBER_TEXT        = "#f3f8ff"
EMBER_DIM         = "#b9cde9"
EMBER_SUCCESS     = "#4caf50"
EMBER_WARNING     = "#f4e28a"
EMBER_ERROR       = "#f44336"
EMBER_INFO        = "#64b5f6"
CLI_COMMAND = "python -B -m emberos.cli"


# ── Helpers ───────────────────────────────────────────────────────

def _display(value):
    """Show untrusted text without terminal control characters."""
    return "".join(char if char in "\n\t" or char.isprintable()
                   else f"\\u{ord(char):04x}" for char in str(value))


def _runtime_python() -> Path:
    return runtime_python(ROOT_DIR)


def _control_action(action: str, base: str, request_id=None) -> dict:
    try:
        if urlsplit(base).hostname != "127.0.0.1":
            return {"error": "Task controls require the local loopback service."}
        with local_session() as session:
            session.trust_env = False
            status = local_request("GET", f"{base}/task-status", session=session, timeout=3)
            status.raise_for_status()
            task = status.json()
            target = task if task["busy"] else task["last_task"]
            if not request_id or not target or target["request_id"] != request_id:
                return {"error": "No matching task."}
            if not task["busy"]:
                if action != "interrupt" or not task["has_preview"]:
                    return {"error": "The task ended."}
                action = "discard_preview"
            fields = {"action": action, "request_id": request_id,
                      "generation": target["generation"], "service_epoch": task["service_epoch"]}
            if action in ("pause", "resume"):
                fields["pause_generation"] = task["pause_generation"]
            resp = local_request("POST", f"{base}/control", session=session, json=fields, timeout=5)
            return resp.json() if resp.status_code == 200 else {"error": resp.text}
    except requests.ConnectionError:
        return {"error": "Cannot connect to EmberOS service."}
    except Exception as e:
        return {"error": str(e)}


# ── Click CLI commands ────────────────────────────────────────────

@click.group()
def cli():
    """EmberOS local assistant."""
    pass


@cli.command()
def start():
    """Start the current user's foreground local service."""
    import subprocess
    try:
        subprocess.run([str(_runtime_python()), "-m", "emberos.service"],
                       cwd=ROOT_DIR, check=True)
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        raise click.ClickException("The foreground service failed.") from exc


@cli.command()
def stop():
    """Stop a registered Windows service. For foreground use, press Ctrl+C."""
    import subprocess
    if os.name != "nt":
        raise click.ClickException("Press Ctrl+C in the terminal that started the service.")
    svc = load_config().service_name
    result = subprocess.run(["sc.exe", "stop", svc], capture_output=True, text=True)
    if result.returncode == 0:
        click.echo(f"Service '{svc}' stopped.")
    else:
        click.echo(f"Failed to stop service: {result.stderr.strip() or result.stdout.strip()}")


@cli.command()
def status():
    """Show service, runtime, and hardware status (rich panel)."""
    from rich.console import Console
    console = Console()
    _show_status(console, api_base())


@cli.command("task-control")
@click.argument("action", type=click.Choice(["pause", "resume", "interrupt"]))
@click.argument("request_id")
def task_control(action, request_id):
    """Control the task ID from the status command."""
    result = _control_action(action, api_base(), request_id)
    if "error" in result:
        raise click.ClickException(result["error"])
    click.echo(result["status"])


def _confirm_voice_draft():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return False
    return click.confirm("Send the displayed draft for local interpretation?", default=False)


@cli.command("talk")
@click.option("--request-id", default=None, help="Optional ID of the task to control.")
@click.option("--listen", is_flag=True, help="Request pause only after speech onset.")
def talk(request_id, listen):
    """Use one local voice request. Press Ctrl+C to mute."""
    from emberos.voice_client import VoiceProcess

    address = urlsplit(api_base())
    if address.hostname != "127.0.0.1" or address.port is None:
        raise click.ClickException("Voice requires the local loopback service.")
    done = threading.Event()
    failed = threading.Event()
    generation = 1
    transcript_result = {}

    def show(process, event):
        if event is None:
            if not done.is_set():
                click.echo("Voice unavailable. Check the local installation.")
                failed.set()
                done.set()
        elif event.get("generation") == generation:
            click.echo(_display(event["message"]))
            if event.get("event") == "unavailable":
                failed.set()
            if event.get("transcript"):
                click.echo(_display(event["transcript"]))
            if event.get("draft") and event["draft"] != event.get("transcript"):
                click.echo(_display(event["draft"]))
            if event["mode"] == "idle":
                if event.get("event") == "result" and event.get("draft"):
                    transcript_result.update(event)
                done.set()

    try:
        response = api_get(f"{api_base()}/task-status", timeout=3)
        response.raise_for_status()
        observed = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise click.ClickException("Cannot check the task. Check the local service.") from exc
    voice = VoiceProcess(address.port, show)
    try:
        action = "listen_onset" if listen else "listen"
        voice.send({"action": action, "generation": generation, "request_id": request_id,
                    "service_epoch": observed["service_epoch"], "task_generation": observed["generation"],
                    "pause_generation": observed["pause_generation"]})
        done.wait()
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    except KeyboardInterrupt:
        generation += 1
        done.clear()
        try:
            voice.send({"action": "mute", "generation": generation})
            done.wait(3)
        except (RuntimeError, KeyboardInterrupt):
            pass
    finally:
        voice.close()
    if failed.is_set():
        raise click.exceptions.Exit(1)
    if transcript_result and transcript_result.get("generation") == generation:
        if not _confirm_voice_draft():
            click.echo("Draft not sent.")
            return
        try:
            task = api_get(f"{api_base()}/task-status", timeout=3).json()
            expected = transcript_result["observed_generation"]
            epoch = transcript_result["service_epoch"]
            if task.get("generation") != expected or task.get("service_epoch") != epoch:
                raise click.ClickException("The voice request expired.")
            if task.get("busy"):
                if (task.get("request_id") != transcript_result["request_id"]
                        or task.get("pause_generation") != transcript_result.get("pause_generation")):
                    raise click.ClickException("The voice pause expired.")
                _typed_request("dialogue", {"input": transcript_result["draft"], "voice": True,
                                            "request_id": task["request_id"], "generation": expected,
                                            "pause_generation": task["pause_generation"],
                                            "dialogue_id": uuid4().hex, "service_epoch": epoch})
            else:
                if transcript_result.get("pause_generation") is not None:
                    raise click.ClickException("The voice pause expired.")
                _typed_request("query", {"input": transcript_result["draft"], "voice": True,
                                         "expected_generation": expected, "service_epoch": epoch})
        except (requests.RequestException, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc


def _show_review(data):
    if data.get("revision_id"):
        click.echo(f'Use {CLI_COMMAND} task-control interrupt {data["request_id"]}')
        click.echo(f'Then use {CLI_COMMAND} revision {data["revision_id"]} {data["request_id"]} {data["generation"]}')
    if data.get("pending_confirmation") is True:
        args = f'{data["approval_id"]} {data["request_id"]} {data["generation"]}'
        click.echo(f"Approve with {CLI_COMMAND} approval approve {args}")
        click.echo(f"Cancel with {CLI_COMMAND} approval cancel {args}")
        if data.get("record_count"):
            click.echo(f"Select a recovery record with {CLI_COMMAND} approval select {args} --file-index N")


def _typed_request(endpoint, payload):
    try:
        response = api_post(f"{api_base()}/{endpoint}", json=payload, timeout=300)
        data = response.json()
        if response.status_code != 200:
            raise click.ClickException(data.get("error", "Request failed."))
        click.echo(_display(data["response"]))
        _show_review(data)
    except (requests.RequestException, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command("new-conversation")
def new_conversation_cmd():
    """Start a new conversation when the service is idle."""
    base = api_base()
    try:
        status = api_get(f"{base}/task-status", timeout=3)
        status.raise_for_status()
        task = status.json()
        response = api_post(f"{base}/new-conversation",
                            json={"generation": task["generation"],
                                  "service_epoch": task["service_epoch"]}, timeout=5)
        data = response.json()
        if response.status_code != 200:
            raise click.ClickException(data.get("error", "Conversation control failed."))
        click.echo("New conversation started.")
    except (requests.RequestException, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command("dialogue")
@click.argument("request_id")
@click.argument("text")
def dialogue_cmd(request_id, text):
    """Interpret a follow-up for the specified paused task."""
    try:
        task = api_get(f"{api_base()}/task-status", timeout=3).json()
        if task.get("request_id") != request_id or task.get("task_state") not in ("pausing", "paused"):
            raise click.ClickException("No matching paused task.")
        _typed_request("dialogue", {"input": text, "request_id": request_id,
                                    "generation": task["generation"],
                                    "pause_generation": task["pause_generation"],
                                    "dialogue_id": uuid4().hex, "service_epoch": task["service_epoch"]})
    except (requests.RequestException, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command("revision")
@click.argument("revision_id")
@click.argument("task_request_id")
@click.argument("task_generation", type=click.IntRange(min=1))
def revision_cmd(revision_id, task_request_id, task_generation):
    """Request a new preview of a revision after the original task stops."""
    _typed_request("revision", {"revision_id": revision_id, "task_request_id": task_request_id,
                                 "task_generation": task_generation})


@cli.command("approval")
@click.argument("decision", type=click.Choice(["approve", "cancel", "select"]))
@click.argument("approval_id")
@click.argument("preview_request_id")
@click.argument("preview_generation", type=click.IntRange(min=1))
@click.option("--file-index", type=click.IntRange(min=1))
def approval_cmd(decision, approval_id, preview_request_id, preview_generation, file_index):
    """Send an exact decision for a displayed preview."""
    data = {"decision": decision, "approval_id": approval_id,
            "preview_request_id": preview_request_id, "preview_generation": preview_generation}
    if file_index is not None:
        data["file_index"] = file_index
    _typed_request("approval", data)


@cli.command("recover")
@click.option("--job-id")
@click.option("--file-index", type=click.IntRange(min=1))
def recover_cmd(job_id, file_index):
    """Request a recovery preview."""
    params = {key: value for key, value in {"job_id": job_id, "file_index": file_index}.items()
              if value is not None}
    _typed_request("operations", {"steps": [
        {"id": "1", "depends_on": [], "tool": "undo", "params": params}]})


@cli.command("operation")
@click.argument("tool")
@click.argument("arguments", default="{}")
def operation_cmd(tool, arguments):
    """Send typed arguments through the program interface."""
    from emberos.policy import parse_json
    try:
        params = parse_json(arguments)
        if not isinstance(params, dict):
            raise ValueError("Arguments must be a JSON object.")
    except (ValueError, RecursionError) as exc:
        raise click.ClickException(str(exc)) from exc
    _typed_request("operations", {"steps": [
        {"id": "1", "depends_on": [], "tool": tool, "params": params}]})


@cli.command("desktop-scope")
@click.argument("action", type=click.Choice(["list", "grant", "crop", "revoke", "actions", "review_action"]))
@click.argument("identity", required=False)
@click.option("--image", type=click.Path(dir_okay=False))
@click.option("--bounds", type=click.Tuple([int, int, int, int]))
@click.option("--non-private", is_flag=True, help="Confirm that this scope contains no private data.")
@click.option("--reviewed", is_flag=True, help="Confirm manual review of an uncertain desktop action.")
def desktop_scope_cmd(action, identity, image, bounds, non_private, reviewed):
    """Manage desktop scopes and review desktop action records."""
    if action == "review_action":
        if not identity or not reviewed or non_private or image is not None or bounds is not None:
            raise click.UsageError("Specify the exact record ID and confirm --reviewed.")
        payload = {"action": action, "record_id": identity, "reviewed": True}
    elif reviewed:
        raise click.UsageError("Use --reviewed with review_action.")
    elif action == "grant":
        if not identity or not non_private or image is not None or bounds is not None:
            raise click.UsageError("Specify the exact window ID and confirm --non-private.")
        payload = {"action": action, "window_id": identity, "non_private": True}
    elif action == "crop":
        if identity is not None or not image or bounds is None or not non_private:
            raise click.UsageError("Specify --image, --bounds X Y WIDTH HEIGHT and --non-private.")
        payload = {"action": action, "path": image, "bounds": list(bounds), "non_private": True}
    else:
        if identity is not None or non_private or image is not None or bounds is not None:
            raise click.UsageError("This control takes no scope arguments.")
        payload = {"action": action}
    try:
        response = api_post(f"{api_base()}/desktop-scope", json=payload, timeout=20)
        data = response.json()
        if response.status_code != 200:
            raise click.ClickException(data.get("error", "Desktop scope failed."))
        click.echo(json.dumps(data.get("scope", data), indent=2, ensure_ascii=True))
    except (requests.RequestException, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command("tools")
def tools_cmd():
    """List currently available capability schemas."""
    try:
        response = api_get(f"{api_base()}/capabilities", timeout=10)
        response.raise_for_status()
        click.echo(json.dumps(response.json(), indent=2))
    except (requests.RequestException, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command("history")
def history_cmd():
    """Show recent records from the current service session."""
    try:
        response = api_get(f"{api_base()}/history", timeout=10)
        response.raise_for_status()
        for row in response.json()["records"]:
            click.echo(_display(f'{row["role"]}: {row["content"]}'))
    except (requests.RequestException, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.group("memory")
def memory_cmd():
    """Control local conversation and note records."""


MEMORY_SOURCE = click.Choice(["conversations", "notes"])


def _memory_request(action, *, endpoint="memory", **fields):
    try:
        response = api_post(f"{api_base()}/{endpoint}", json={"action": action, **fields}, timeout=60)
        data = response.json()
        key = "suggestion" if endpoint == "suggestions" else "memory"
        if response.status_code != 200 or key not in data:
            message = data.get("error", data.get("response", "Local record control failed."))
            raise click.ClickException(_display(message))
        return data[key]
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise click.ClickException("The local record control is unavailable.") from exc


def _memory_show(action, **fields):
    click.echo(json.dumps(_memory_request(action, **fields), ensure_ascii=True, indent=2))


@memory_cmd.command("status")
def memory_status():
    """Show source consent, retention and record counts."""
    _memory_show("status")


@memory_cmd.command("consent")
@click.argument("source", type=MEMORY_SOURCE)
@click.option("--enable/--disable", default=None)
def memory_consent(source, enable):
    """Grant or revoke consent for one source."""
    if enable is None:
        raise click.UsageError("Specify --enable or --disable.")
    _memory_show("consent", source=source, enabled=enable)


@memory_cmd.command("retention")
@click.argument("source", type=MEMORY_SOURCE)
@click.argument("days", type=click.IntRange(0, 36500))
@click.option("--yes", is_flag=True, help="Confirm removal of expired records and legacy memory copies.")
def memory_retention(source, days, yes):
    """Set the age limit in days. Zero keeps records until removal."""
    if not yes:
        raise click.UsageError("Confirm the retention change with --yes.")
    _memory_show("retention", source=source, days=days, confirmed=True)


@memory_cmd.command("search")
@click.argument("source", type=MEMORY_SOURCE)
@click.argument("query")
@click.option("--limit", type=click.IntRange(1, 50), default=10)
def memory_search(source, query, limit):
    """Search a consented source for a literal text phrase."""
    _memory_show("search", source=source, query=query, limit=limit)


@memory_cmd.command("inspect")
@click.argument("source", type=MEMORY_SOURCE)
@click.option("--after", type=click.IntRange(0), default=0)
@click.option("--limit", type=click.IntRange(1, 50), default=20)
@click.option("--revision", type=click.IntRange(0), default=None)
def memory_inspect(source, after, limit, revision):
    """Inspect one page of retained records, even after consent ends."""
    _memory_show("inspect", source=source, after=after, limit=limit, revision=revision)


@memory_cmd.command("export")
@click.argument("source", type=MEMORY_SOURCE)
@click.argument("destination", type=click.Path(dir_okay=False, path_type=Path))
def memory_export(source, destination):
    """Export retained records to a new JSON Lines file."""
    from emberos.memory import export_memory_pages
    try:
        count = export_memory_pages(
            lambda after, revision: _memory_request("inspect", source=source, after=after,
                                                    limit=50, revision=revision), destination)
    except (OSError, click.ClickException, KeyError, TypeError, ValueError) as exc:
        raise click.ClickException("Export failed. Check source status and the destination.") from exc
    click.echo(f"Exported {count} records.")


@memory_cmd.command("remove")
@click.argument("source", type=click.Choice(["conversations", "notes", "all"]))
@click.option("--yes", is_flag=True, help="Confirm removal of records and legacy memory copies.")
def memory_remove(source, yes):
    """Remove a source and its derived memory copies."""
    if not yes:
        raise click.UsageError("Confirm removal with --yes.")
    _memory_show("remove", source=source, confirmed=True)


@memory_cmd.command("note-preview")
@click.argument("note_id", type=click.IntRange(1))
@click.option("--file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def memory_note_preview(note_id, file):
    """Read title, content and tags from a selected JSON file or standard input."""
    try:
        if file is None:
            raw = click.get_text_stream("stdin").read(1024 * 1024 + 1)
        else:
            with file.open("rb") as reader:
                raw = reader.read(1024 * 1024 + 1).decode("utf-8-sig")
        if len(raw.encode("utf-8")) > 1024 * 1024:
            raise ValueError()
        from emberos.policy import parse_json
        data = parse_json(raw)
        if not isinstance(data, dict) or set(data) != {"title", "content", "tags"}:
            raise ValueError()
    except (OSError, ValueError) as exc:
        raise click.UsageError("Supply a JSON object with title, content and tags.") from exc
    _memory_show("note-preview", note_id=note_id, **data)


@memory_cmd.command("note-apply")
@click.argument("update_id")
@click.option("--yes", is_flag=True, help="Confirm the exact reviewed note update.")
def memory_note_apply(update_id, yes):
    """Apply a current note review once."""
    if not yes:
        raise click.UsageError("Confirm the note update with --yes.")
    _memory_show("note-apply", update_id=update_id, confirmed=True)


@memory_cmd.command("note-cancel")
def memory_note_cancel():
    """Discard the temporary note review."""
    _memory_show("note-cancel")


@memory_cmd.command("note-recovery")
def memory_note_recovery():
    """Review the latest recoverable note replacement."""
    _memory_show("note-recovery")


@memory_cmd.command("note-restore")
@click.argument("recovery_id")
@click.option("--yes", is_flag=True, help="Confirm the exact note recovery review.")
def memory_note_restore(recovery_id, yes):
    """Restore the reviewed previous note once."""
    if not yes:
        raise click.UsageError("Confirm the note recovery with --yes.")
    _memory_show("note-restore", recovery_id=recovery_id, confirmed=True)


@cli.group("suggestions")
def suggestions_cmd():
    """Control one optional idle suggestion."""


@suggestions_cmd.command("schedule")
@click.argument("record_id", type=click.IntRange(1))
@click.option("--source", type=MEMORY_SOURCE, default="notes", show_default=True)
@click.option("--request", default="", help="Optional local request for the selected record.")
@click.option("--yes", is_flag=True, help="Allow one local proposal from this record.")
def suggestion_schedule(record_id, source, request, yes):
    """Schedule one proposal for a saved record."""
    if not yes:
        raise click.UsageError("Confirm the selected record with --yes.")
    _memory_show("schedule", endpoint="suggestions", source=source, record_id=record_id,
                 request=request, confirmed=True)


@suggestions_cmd.command("status")
def suggestion_status():
    """Review the current suggestion and its exact steps."""
    _memory_show("status", endpoint="suggestions")


@suggestions_cmd.command("accept")
@click.argument("suggestion_id")
@click.option("--yes", is_flag=True, help="Confirm the exact reviewed suggestion.")
def suggestion_accept(suggestion_id, yes):
    """Accept a current suggestion once."""
    if not yes:
        raise click.UsageError("Confirm the suggestion with --yes.")
    _memory_show("accept", endpoint="suggestions", suggestion_id=suggestion_id, confirmed=True)


@suggestions_cmd.command("cancel")
@click.argument("suggestion_id")
def suggestion_cancel(suggestion_id):
    """Cancel the selected suggestion."""
    _memory_show("cancel", endpoint="suggestions", suggestion_id=suggestion_id)


@cli.command("snapshots")
def snapshots_cmd():
    """Show local recovery records."""
    from rich.console import Console
    _show_snapshots(Console())


@cli.command("config")
@click.argument("filter_text", default="")
def config_cmd(filter_text):
    """Show loaded configuration and CPU defaults."""
    from rich.console import Console
    _show_config(Console(), filter_text)


@cli.command("query")
@click.argument("text")
def query_cmd(text):
    """Send a single query to the EmberOS agent."""
    from rich.console import Console
    from rich.panel import Panel
    console = Console()
    base = api_base()
    try:
        resp = api_language(base, text, timeout=600)
        if resp.status_code == 200:
            data = resp.json()
            answer = data.get("response", "(no response)")
            from rich.text import Text
            color = EMBER_ERROR if data.get("task_state") == "failed" else EMBER_SUCCESS
            console.print(Panel(Text(_display(answer)), border_style=color, padding=(0, 1)))
            _show_review(data)
        else:
            console.print(Panel(f"HTTP {resp.status_code}: {resp.text}",
                                title="Error", border_style=EMBER_ERROR))
    except requests.ConnectionError:
        console.print(f"[{EMBER_ERROR}]Cannot connect to EmberOS service. Is it running?[/{EMBER_ERROR}]")
    except Exception as e:
        console.print(f"[{EMBER_ERROR}]{e}[/{EMBER_ERROR}]")


@cli.command()
def logs():
    """Tail the EmberOS log file."""
    log_file = ROOT_DIR / "logs" / "emberos.log"
    if not log_file.exists():
        click.echo("Log file not found yet.")
        return
    click.echo(f"Tailing {log_file} (Ctrl+C to stop)")
    click.echo("=" * 60)
    try:
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            for line in f.readlines()[-50:]:
                click.echo(line, nl=False)
            while True:
                line = f.readline()
                if line:
                    click.echo(line, nl=False)
                else:
                    time.sleep(0.5)
    except KeyboardInterrupt:
        click.echo("\n(stopped)")


@cli.command()
def install():
    """Register the optional Windows service."""
    if os.name != "nt":
        raise click.ClickException("Use the foreground service on this platform.")
    import subprocess
    runtime_py = _runtime_python()
    if not runtime_py.exists():
        click.echo(f"Python runtime not found at {runtime_py}. See the setup instructions in README.md.")
        return
    result = subprocess.run(
        [str(runtime_py), "-m", "emberos.service", "install"],
        capture_output=True, text=True, cwd=str(ROOT_DIR),
    )
    click.echo(result.stdout)
    if result.stderr:
        click.echo(result.stderr)


@cli.command()
def uninstall():
    """Unregister the optional Windows service."""
    if os.name != "nt":
        raise click.ClickException("Use the foreground service on this platform.")
    import subprocess
    runtime_py = _runtime_python()
    if not runtime_py.exists():
        click.echo(f"Python runtime not found at {runtime_py}. See the setup instructions in README.md.")
        return
    result = subprocess.run(
        [str(runtime_py), "-m", "emberos.service", "remove"],
        capture_output=True, text=True, cwd=str(ROOT_DIR),
    )
    click.echo(result.stdout)
    if result.stderr:
        click.echo(result.stderr)


@cli.command()
def repl():
    """Start the interactive Rich REPL (default mode)."""
    _repl_loop()


# ── Rich REPL ─────────────────────────────────────────────────────

def _print_banner(console, connected: bool, status_data: dict):
    """Print the EmberOS startup banner."""
    from rich.text import Text
    from rich.panel import Panel

    # Compact, readable ASCII art
    art = (
        "███████╗███╗   ███╗██████╗ ███████╗██████╗        ██████╗  ██████╗\n"
        "██╔════╝████╗ ████║██╔══██╗██╔════╝██╔══██╗      ██╔═══██╗██╔════╝\n"
        "█████╗  ██╔████╔██║██████╔╝█████╗  ██████╔╝█████╗██║   ██║███████╗\n"
        "██╔══╝  ██║╚██╔╝██║██╔══██╗██╔══╝  ██╔══██╗╚════╝██║   ██║╚════██║\n"
        "███████╗██║ ╚═╝ ██║██████╔╝███████╗██║  ██║      ╚██████╔╝██████║\n"
        "╚══════╝╚═╝     ╚═╝╚═════╝ ╚══════╝╚═╝  ╚═╝       ╚═════╝ ╚═════╝"
    )

    console.print()
    console.print(Text(art, style=f"bold {EMBER_INFO}"))

    # Status line
    if connected:
        model   = status_data.get("model", "local")
        dot     = f"[{EMBER_SUCCESS}]●[/{EMBER_SUCCESS}]"
        info    = (f"  {dot} [{EMBER_SUCCESS}]Connected[/{EMBER_SUCCESS}]"
                   f"  [{EMBER_DIM}]Model:[/{EMBER_DIM}] {model}")
    else:
        dot  = f"[{EMBER_ERROR}]●[/{EMBER_ERROR}]"
        info = (f"  {dot} [{EMBER_ERROR}]Offline[/{EMBER_ERROR}]"
                f"  [{EMBER_DIM}](service not running — start with:[/{EMBER_DIM}]"
                f" [bold]{CLI_COMMAND} start[/bold][{EMBER_DIM}])[/{EMBER_DIM}]")

    console.print(f"  [bold {EMBER_SKY}]Local AI Assistant[/bold {EMBER_SKY}]  —  v1.0")
    console.print(info)
    console.print(f"  [{EMBER_DIM}]Use another terminal for {CLI_COMMAND} --help and task controls. Press Ctrl+D to exit.[/{EMBER_DIM}]")
    console.print()


def _show_status(console, base: str):
    """Show rich status panel."""
    from rich.table import Table
    from rich.panel import Panel

    def _row(table, key, val, ok=None):
        if ok is True:
            val_str = f"[{EMBER_SUCCESS}]{val}[/{EMBER_SUCCESS}]"
        elif ok is False:
            val_str = f"[{EMBER_WARNING}]{val}[/{EMBER_WARNING}]"
        else:
            val_str = str(val)
        table.add_row(f"[{EMBER_DIM}]{key}[/{EMBER_DIM}]", val_str)

    try:
        resp = api_get(f"{base}/status", timeout=5)
        if resp.status_code == 200:
            d = resp.json()
            t = Table(show_header=False, box=None, padding=(0, 2))
            t.add_column("key",   style=EMBER_DIM, min_width=22)
            t.add_column("value", min_width=30)

            svc = d.get("service", "?")
            _row(t, "Service",        svc,  ok=(svc == "running"))
            runtime = d.get("runtime_server", "?")
            _row(t, "Local runtime", runtime, ok=(runtime in ("running", "stopped")))
            _row(t, "Requested GPU mode", d.get("gpu_mode", "?"))
            family = d.get("active_model_family", d.get("model"))
            _row(t, "Model",          family or "Unloaded")
            _row(t, "Model selection", d.get("configured_model_family", "?"))
            if d.get("active_model_runtime"):
                _row(t, "Model runtime", d["active_model_runtime"])
            if d.get("active_model_backend"):
                _row(t, "Runtime backend", d["active_model_backend"])
            _row(t, "Task state",     d.get("task_state", "?"))
            _row(t, "Task ID",        d.get("request_id") or "None")
            _row(t, "Generation",     d.get("generation", "?"))
            if d.get("active_model_runtime") == "cactus":
                _row(t, "Inference transport", "Private pipe")
            else:
                _row(t, "Inference port", d.get("server_port", "?"))
            mem = d.get("memory_entries", 0)
            _row(t, "Memory entries", mem)
            snaps = d.get("has_snapshots", False)
            _row(t, "Snapshots",
                 f"Available. Use {CLI_COMMAND} recover." if snaps else "None",
                 ok=snaps if snaps else None)

            hw_path = ROOT_DIR / "config" / "hardware.json"
            if hw_path.exists():
                with open(hw_path, encoding="utf-8") as f:
                    hw = json.load(f)
                t.add_row("", "")
                _row(t, "CPU arch",   hw.get("cpu_arch", "?"))
                _row(t, "CPU cores",
                     f"{hw.get('cpu_cores','?')} physical / {hw.get('cpu_threads','?')} logical")
                _row(t, "RAM",        f"{hw.get('ram_gb','?')} GB")
                gpu_name = hw.get("gpu_name", "")
                if gpu_name:
                    vram = hw.get("gpu_vram_mb", 0)
                    _row(t, "GPU",  f"{gpu_name}  ({vram} MB VRAM)")
                if hw.get("cuda_version"):
                    _row(t, "CUDA", hw["cuda_version"])

            console.print(Panel(t, title=f"[bold {EMBER_SKY}]EmberOS Status[/bold {EMBER_SKY}]",
                                border_style=EMBER_SKY, padding=(0, 1)))
        else:
            console.print(Panel(f"HTTP {resp.status_code}: {resp.text}",
                                title="Status Error", border_style=EMBER_ERROR))

    except requests.ConnectionError:
        body = (f"[{EMBER_ERROR}]Service not running[/{EMBER_ERROR}]\n\n"
                f"Start with:  [bold]{CLI_COMMAND} start[/bold]\n"
                f"Or directly: [bold]{_runtime_python()} -m emberos.service[/bold]")
        hw_path = ROOT_DIR / "config" / "hardware.json"
        if hw_path.exists():
            with open(hw_path, encoding="utf-8") as f:
                hw = json.load(f)
            body += (f"\n\n[{EMBER_DIM}]Hardware:[/{EMBER_DIM}]  "
                     f"{hw.get('cpu_arch','?')}  ·  {hw.get('ram_gb','?')} GB RAM"
                     f"  ·  {hw.get('gpu_name','no GPU')}")
        console.print(Panel(body, title=f"[bold {EMBER_SKY}]EmberOS Status[/bold {EMBER_SKY}]",
                            border_style=EMBER_ERROR, padding=(0, 1)))

    except Exception as e:
        console.print(f"[{EMBER_ERROR}]Status error: {e}[/{EMBER_ERROR}]")


def _show_snapshots(console):
    """List file snapshots available for rollback."""
    from rich.table import Table
    from rich.panel import Panel
    from datetime import datetime

    try:
        from emberos.snapshot import SnapshotManager
        mgr   = SnapshotManager()
        snaps = mgr.list_snapshots()
    except Exception as e:
        console.print(f"[{EMBER_ERROR}]Cannot read snapshots: {e}[/{EMBER_ERROR}]")
        return

    if not snaps:
        console.print(f"[{EMBER_DIM}]No snapshots available.[/{EMBER_DIM}]")
        return

    t = Table(
        title=f"[bold {EMBER_SKY}]File Snapshots[/bold {EMBER_SKY}]",
        border_style=EMBER_SKY,
        header_style=f"bold {EMBER_SKY}",
        show_lines=True,
    )
    from rich.text import Text
    t.add_column("Job / action ID", style=EMBER_DIM)
    t.add_column("File or directory")
    t.add_column("Operation / state", style=EMBER_INFO)
    t.add_column("Time", style=EMBER_DIM)

    for snap in snaps[:15]:
        ts_raw = snap.get("timestamp", "")
        try:
            dt = datetime.fromisoformat(ts_raw)
            ts = dt.strftime("%Y-%m-%d  %H:%M:%S")
        except (TypeError, ValueError):
            ts = str(ts_raw)
        ident = snap.get("id", "")
        job = snap.get("job_id", "Legacy")
        path = snap.get("original_path", "?")
        state = snap.get("state", "manual recovery")
        path += "\n" + mgr.recovery_location(snap)
        t.add_row(Text(f"{job}\n{ident}"), Text(path),
                  Text(f"{snap.get('operation', '?')}\n{state}"), ts)

    console.print(t)
    console.print(f"  [{EMBER_DIM}]Use {CLI_COMMAND} recover --job-id JOB_ID for an exact preview.[/{EMBER_DIM}]")


def _show_config(console, arg: str = ""):
    """Display current configuration."""
    from rich.table import Table

    data = asdict(load_config())

    t = Table(
        title=f"[bold {EMBER_SKY}]EmberOS Configuration[/bold {EMBER_SKY}]",
        border_style=EMBER_SKY,
        header_style=f"bold {EMBER_SKY}",
        show_lines=False,
    )
    t.add_column("Setting", style=f"bold {EMBER_INFO}", min_width=28)
    t.add_column("Value")

    SKIP = {"system_prompt"}
    for k, v in data.items():
        if k in SKIP:
            continue
        if arg and arg.lower() not in k.lower():
            continue
        t.add_row(k, str(v))

    console.print(t)
    console.print(f"  [{EMBER_DIM}]Values from local configuration and CPU defaults.[/{EMBER_DIM}]")


def _do_query(console, base: str, user_input: str):
    """Send a natural language query with a spinner, display styled response."""
    from rich.progress import Progress, SpinnerColumn, TextColumn
    from rich.panel import Panel

    result: dict = {}

    def _fetch():
        try:
            resp = api_language(base, user_input, timeout=600)
            if resp.status_code == 200:
                result["ok"] = resp.json()
            else:
                result["err"] = f"HTTP {resp.status_code}: {resp.text}"
        except requests.ConnectionError:
            result["err"] = (
                "Cannot connect to EmberOS service.\n"
                f"Start it with:  [bold]{CLI_COMMAND} start[/bold]"
            )
        except Exception as e:
            result["err"] = str(e)

    thread = threading.Thread(target=_fetch, daemon=True)
    thread.start()

    with Progress(
        SpinnerColumn(style=EMBER_SKY),
        TextColumn(f"[{EMBER_DIM}]EmberOS is thinking…[/{EMBER_DIM}]"),
        console=console,
        transient=True,
    ) as progress:
        progress.add_task("thinking", total=None)
        while thread.is_alive():
            thread.join(timeout=0.1)

    if "err" in result:
        console.print(Panel(
            result["err"],
            title=f"[bold {EMBER_ERROR}]Error[/bold {EMBER_ERROR}]",
            border_style=EMBER_ERROR,
            padding=(0, 1),
        ))
        return

    data = result["ok"]
    from rich.text import Text
    color = EMBER_ERROR if data.get("task_state") == "failed" else EMBER_SUCCESS
    console.print(Panel(Text(_display(data.get("response", "(no response)"))),
                        title="EmberOS", border_style=color))
    _show_review(data)


def _pipe_loop(base: str):
    """Non-interactive pipe mode: read lines from stdin, print responses."""
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            resp = api_language(base, text, timeout=300)
            if resp.status_code == 200:
                data = resp.json()
                print(_display(data.get("response", "")), flush=True)
                _show_review(data)
            else:
                print(f"[Error {resp.status_code}] {resp.text}", file=sys.stderr, flush=True)
        except requests.ConnectionError:
            print("Cannot connect to EmberOS service.", file=sys.stderr, flush=True)
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr, flush=True)


def _repl_loop():
    """Rich interactive REPL with prompt-toolkit history and auto-suggest."""
    from rich.console import Console
    from rich.panel import Panel

    base   = api_base()
    is_tty = sys.stdin.isatty()

    if not is_tty:
        _pipe_loop(base)
        return

    console = Console()

    # Check connection and gather status
    connected   = False
    status_data = {}
    try:
        resp = api_get(f"{base}/status", timeout=3)
        if resp.status_code == 200:
            connected   = True
            status_data = resp.json()
    except Exception:
        pass

    _print_banner(console, connected, status_data)

    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import DummyHistory
        from prompt_toolkit.styles import Style as PTStyle
    except ImportError:
        console.print("Line editing is unavailable. Basic input is active.")
        read_input = input
    else:
        session = PromptSession(
            history=DummyHistory(),
            style=PTStyle.from_dict({"prompt": f"{EMBER_SKY} bold"}),
        )
        read_input = session.prompt

    while True:
        try:
            user_input = read_input("ember> ").strip()
        except KeyboardInterrupt:
            console.print(f"\n  [{EMBER_DIM}]Press Ctrl+D to exit.[/{EMBER_DIM}]")
            continue
        except EOFError:
            break

        if not user_input:
            continue

        # ── Natural language query ────────────────────────────
        _do_query(console, base, user_input)

    # Goodbye
    console.print()
    console.print(Panel(
        f"[{EMBER_DIM}]Thank you for using EmberOS.  Goodbye![/{EMBER_DIM}]",
        border_style=EMBER_SKY,
        padding=(0, 2),
    ))
    console.print()


# ── Entry point ───────────────────────────────────────────────────

def main():
    """Default entry: REPL when called without args, Click CLI otherwise."""
    if len(sys.argv) == 1:
        _repl_loop()
    else:
        cli()


if __name__ == "__main__":
    main()
