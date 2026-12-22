"""Shared local service and optional Windows service entry point."""

import json
import logging
import logging.handlers
import sqlite3
import sys
import threading
import time
from uuid import uuid4
from http.server import BaseHTTPRequestHandler
from emberos.request_control import AgentServer
from emberos.policy import APPROVAL_SECONDS, Approval, parse_json, LOCAL_PRINCIPAL
from pathlib import Path

# Resolve root before anything else
ROOT_DIR = Path(__file__).resolve().parent.parent

# Setup logging early
def _setup_logging():
    log_dir = ROOT_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "emberos.log"

    handler = logging.handlers.RotatingFileHandler(
        str(log_file), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    ))
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)

    # Also log to stdout when not running as service
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root_logger.addHandler(console)

logger = logging.getLogger("emberos.service")


class AgentAPIHandler(BaseHTTPRequestHandler):
    """Minimal HTTP API handler for the agent service."""

    protocol_version = "HTTP/1.1"

    @property
    def agent(self):
        return self.server.agent

    def _exclusive(self, handler, ident=None, *, interruptible=True,
                   expected_generation=None, preview=None, revision=None, require_no_preview=False,
                   accept_suggestion=None, preserve_note_review=False):
        job = self.server.start_job(ident, interruptible=interruptible,
                                    expected_generation=expected_generation, preview=preview,
                                    revision=revision, require_no_preview=require_no_preview,
                                    accept_suggestion=accept_suggestion)
        if job is None:
            if accept_suggestion is not None:
                message = "The suggestion expired or another task is active. Review the suggestion again."
            elif require_no_preview:
                message = "Finish or cancel the active task or review before this control."
            else:
                message = "A task or dialogue is active, or the review or task identity expired."
            self._send_json(409, {"error": message})
            return
        try:
            if not preserve_note_review and self.agent is not None:
                self.agent.notes_mgr.cancel_update()
            code, data = handler()
        except Exception:
            logger.error("The local task failed.")
            self.agent.pending_confirmation = None

            self.server.approval_id = None
            code, data = 500, {"error": "Task failed."}
        code, data = self.server.finish_job(job, code, data)
        self._send_json(code, data)

    def log_message(self, format, *args):
        # Request paths and values are user data.
        return

    def _local_headers(self):
        # Reject browser origins and DNS rebinding before the request body.
        host = self.headers.get_all("Host", [])
        expected_host = f"127.0.0.1:{self.server.server_port}"
        valid_hosts = [[expected_host]]
        if self.server.server_port == 80:
            valid_hosts.append(["127.0.0.1"])
        return host in valid_hosts and self.headers.get("Origin") is None

    def _authorized(self):
        authorization = self.headers.get_all("Authorization", [])
        access = self.server.access
        if (not self._local_headers() or access is None or len(authorization) != 1
                or not access.accepts(authorization[0])):
            self._send_json(403, {"error": "Local API access denied."})
            return False
        return True

    def _prove_identity(self):
        nonce = self.headers.get_all("X-Ember-Nonce", [])
        proof = self.headers.get_all("X-Ember-Proof", [])
        access = self.server.access
        if (not self._local_headers() or access is None or len(nonce) != 1 or len(proof) != 1
                or self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Content-Length", "0") != "0"):
            self._send_json(403, {"error": "Local API access denied."})
            return
        answer = access.prove(nonce[0], proof[0])
        if answer is None:
            self._send_json(403, {"error": "Local API access denied."})
            return
        self._send_json(200, {"status": "ok"}, proof=answer)

    def handle_expect_100(self):
        if not self._authorized():
            return False
        lengths = self.headers.get_all("Content-Length", [])
        try:
            if (len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None
                    or not 0 < int(lengths[0]) <= 1024 * 1024):
                raise ValueError()
        except ValueError:
            self._send_json(400, {"error": "Invalid request size."})
            return False
        self.send_response_only(100)
        self.end_headers()
        return True

    def do_POST(self):
        if not self._authorized():
            return
        if self.path == "/query":
            self._handle_query()
        elif self.path == "/operations":
            self._handle_operations()
        elif self.path == "/desktop-scope":
            self._handle_desktop_scope()
        elif self.path == "/memory":
            self._handle_memory()
        elif self.path == "/suggestions":
            self._handle_suggestions()
        elif self.path == "/dialogue":
            self._handle_dialogue()
        elif self.path == "/revision":
            self._handle_revision()
        elif self.path == "/task-events":
            self._handle_task_events()
        elif self.path == "/new-conversation":
            self._handle_new_conversation()
        elif self.path == "/cancel-submission":
            self._handle_cancel_submission()
        elif self.path == "/approval":
            self._handle_approval()
        elif self.path == "/restart":
            data = self._read_request() if self.headers.get("Content-Length", "0") != "0" else {}
            if data is not None:
                if set(data) - {"request_id", "service_epoch"}:
                    self._send_json(400, {"error": "Invalid restart fields."})
                elif self._check_service_epoch(data):
                    self._exclusive(self._handle_restart, data.get("request_id"), interruptible=False)
        elif self.path == "/status":
            self._handle_status()
        elif self.path == "/control":
            self._handle_control()
        else:
            self._send_json(404, {"error": "Not found"})

    def do_GET(self):
        if self.path == "/health":
            if self.headers.get("X-Ember-Nonce") is not None:
                self._prove_identity()
                return
            if (self.headers.get("Authorization") is None
                    and self.headers.get("X-Ember-Proof") is None):
                # Liveness exposes a constant only. Clients must still prove
                # listener identity before sending credentials or queries.
                if (not self._local_headers()
                        or self.headers.get("Transfer-Encoding") is not None
                        or self.headers.get_all("Content-Length", []) not in ([], ["0"])):
                    self._send_json(403, {"error": "Local API access denied."})
                else:
                    self._send_json(200, {"status": "ok"})
                return
        if not self._authorized():
            return
        if self.path == "/status":
            self._handle_status()
        elif self.path == "/history":
            if self.server.task_status()["busy"]:
                self._send_json(409, {"error": "A task is active."})
            else:
                self._send_json(200, {"records": self.agent.conv_store.get_recent(self.agent.session_id, n=20)})
        elif self.path == "/desktop-history":
            self._desktop_history()
        elif self.path == "/preview":
            preview = self.server.preview_status()
            if preview is None:
                self._send_json(409, {"error": "No current preview."})
            else:
                self._send_json(200, preview)
        elif self.path == "/capabilities":
            self._send_json(200, {"capabilities": self.agent.tools.list_tools()})
        elif self.path == "/task-status":
            self._send_json(200, self.server.task_status())
        elif self.path == "/health":
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "Not found"})

    def _read_request(self):
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None:
                raise ValueError()
            length = int(lengths[0])
            if not 0 < length <= 1024 * 1024:
                raise ValueError()
            data = parse_json(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
            for key in ("request_id", "approval_id", "preview_request_id", "task_request_id",
                        "dialogue_id", "revision_id"):
                ident = data.get(key)
                if ident is not None and (not isinstance(ident, str) or not 1 <= len(ident) <= 80):
                    raise ValueError()
            return data
        except (ValueError, RecursionError):
            self._send_json(400, {"error": "Invalid request."})
            return None

    def _check_service_epoch(self, data, *, required=False):
        epoch = data.get("service_epoch")
        if epoch is None and not required:
            return True
        if not isinstance(epoch, str) or len(epoch) != 32:
            self._send_json(400, {"error": "The request requires a valid service identity."})
            return False
        if epoch != self.server.service_epoch:
            self._send_json(409, {"error": "The service changed. Request a new task status."})
            return False
        return True

    def _valid_text(self, data):
        user_input = data.get("input", "")
        attached_files = data.get("attached_files", [])
        return (isinstance(user_input, str) and len(user_input) <= 65536
                and isinstance(attached_files, list) and len(attached_files) <= 32
                and all(isinstance(path, str) and 0 < len(path) <= 4096 for path in attached_files)
                and bool(user_input.strip() or attached_files)
                and type(data.get("voice", False)) is bool)

    def _handle_query(self):
        data = self._read_request()
        if data is None:
            return
        if set(data) - {"input", "attached_files", "request_id", "expected_generation", "voice", "service_epoch"}:
            self._send_json(400, {"error": "Unknown query field."})
            return
        generation = data.get("expected_generation")
        if generation is not None and (type(generation) is not int or generation < 0):
            self._send_json(400, {"error": "Invalid task generation."})
            return
        if not self._valid_text(data):
            self._send_json(400, {"error": "Invalid or missing input."})
            return
        if data.get("voice") and generation is None:
            self._send_json(400, {"error": "A voice request requires its observed generation."})
            return
        if not self._check_service_epoch(data, required=data.get("voice", False)):
            return
        self._exclusive(lambda: self._query(data), data.get("request_id"),
                        expected_generation=generation)

    def _query(self, data):
        user_input = data.get("input", "")
        attached_files = data.get("attached_files", [])
        if not self.agent:
            return 503, {"error": "Agent not initialized."}
        self._invalidate_preview()
        job = self.agent.job_token
        job.request_context = {"input": user_input, "attached_files": attached_files}
        job.language_generation = job.pause_generation
        if job.checkpoint():
            return 200, {"response": "Stopped.", "pending_confirmation": False}
        if attached_files and data.get("voice"):
            response = self.agent.analyze_attachments(attached_files, user_input, voice=True)
        elif attached_files:
            response = self.agent.analyze_attachments(attached_files, user_input)
        elif data.get("voice"):
            response = self.agent.run_once(user_input, voice=True)
        else:
            response = self.agent.run_once(user_input)
        return 200, self._result(response)

    def _handle_dialogue(self):
        data = self._read_request()
        if data is None:
            return
        required = {"request_id", "generation", "pause_generation", "dialogue_id", "input"}
        if (not required <= set(data) or set(data) - (required | {"voice", "attached_files", "service_epoch"})
                or not data["request_id"] or not data["dialogue_id"]
                or type(data["generation"]) is not int or data["generation"] < 1
                or type(data["pause_generation"]) is not int or data["pause_generation"] < 1
                or not self._valid_text(data)):
            self._send_json(400, {"error": "Invalid dialogue fields."})
            return
        if not self._check_service_epoch(data, required=data.get("voice", False)):
            return
        ticket = self.server.start_dialogue(data["request_id"], data["generation"],
                                            data["pause_generation"], data["dialogue_id"])
        if ticket is None:
            self._send_json(409, {"error": "The task pause changed, is unconfirmed, or has an active dialogue."})
            return
        try:
            if not ticket[0].wait_for_pause(ticket[1], 5):
                raise InterruptedError("The task pause is not confirmed.")
            result = self.agent.interpret_dialogue(
                ticket[0], data["input"], lambda: self.server.dialogue_obsolete(ticket),
                attachments=data.get("attached_files", ()))
            voice = self.agent.dialogue_privacy(data.get("voice", False))
            if "revision" in result:
                result["revision"]["voice"] = voice
            result = self.server.settle_dialogue(ticket, result)
            if result is None:
                code, result = 409, {"error": "The dialogue expired. Check the task state."}
            else:
                self.agent.record_dialogue(data["input"], result, voice=voice,
                                           context=ticket[0].dialogue_context(),
                                           attachments=data.get("attached_files", ()))
                code = 200
        except InterruptedError:
            code, result = 409, {"error": "The dialogue expired or the pause is unconfirmed. Check the task state."}
        except Exception:
            code, result = 500, {"error": "The dialogue failed. Check the task state."}
        finally:
            self.server.finish_dialogue(ticket)
        self._send_json(code, result)

    def _handle_task_events(self):
        data = self._read_request()
        if data is None:
            return
        if (set(data) != {"epoch", "after"} or not isinstance(data["epoch"], str)
                or len(data["epoch"]) > 80 or type(data["after"]) is not int
                or data["after"] < -1):
            self._send_json(400, {"error": "Invalid task event cursor."})
            return
        event = self.server.task_event(data["epoch"], data["after"])
        if event is None:
            self._send_json(429, {"error": "Too many task viewers."})
        else:
            self._send_json(200, event)

    def _handle_cancel_submission(self):
        data = self._read_request()
        if data is None:
            return
        ident = data.get("request_id")
        if (set(data) - {"request_id", "service_epoch"} or not isinstance(ident, str) or len(ident) != 32
                or any(char not in "0123456789abcdef" for char in ident)):
            self._send_json(400, {"error": "Invalid submission identity."})
            return
        if not self._check_service_epoch(data):
            return
        result = self.server.cancel_submission(ident)
        if result is None:
            self._send_json(409, {"error": "The submission is no longer current."})
        else:
            self._send_json(200, {**result, "service_epoch": self.server.service_epoch})

    def _handle_new_conversation(self):
        data = self._read_request()
        if data is None:
            return
        if (set(data) - {"generation", "service_epoch"} or type(data.get("generation")) is not int
                or data["generation"] < 0):
            self._send_json(400, {"error": "Invalid conversation control."})
            return
        if not self._check_service_epoch(data):
            return
        result = self.server.new_conversation(data["generation"])
        if result is None:
            self._send_json(409, {"error": "The task changed or a dialogue is active."})
        else:
            self._send_json(200, result)

    def _desktop_history(self):
        # Preserve complete records within a bounded response. History never
        # grants approval. Recovery still requires a new typed preview.
        records = []
        remaining = 1024 * 1024
        omitted = 0
        for row in reversed(self.agent.conv_store.get_recent(None, n=20)):
            record = {key: row[key] for key in ("source", "id", "session_id", "timestamp", "role", "content")}
            record["persistent"] = row["id"] > 0
            size = len(json.dumps(record, ensure_ascii=True))
            if size > remaining:
                omitted += 1
                continue
            remaining -= size
            records.append(record)
        self._send_json(200, {"records": list(reversed(records)), "omitted": omitted})

    def _handle_memory(self):
        """Authenticated program controls for consent and private records."""
        data = self._read_request()
        if data is None:
            return
        action = data.get("action")
        source = data.get("source")
        fields = set(data)
        exact = source in ("conversations", "notes")
        valid = (
            action == "status" and fields == {"action"}
            or action == "consent" and exact and fields == {"action", "source", "enabled"}
            and type(data["enabled"]) is bool
            or action == "retention" and exact and fields == {"action", "source", "days", "confirmed"}
            and type(data["days"]) is int and 0 <= data["days"] <= 36500 and data["confirmed"] is True
            or action == "search" and exact and fields == {"action", "source", "query", "limit"}
            or action == "inspect" and exact and fields == {"action", "source", "after", "limit", "revision"}
            or action == "remove" and (exact or source == "all") and fields == {"action", "source", "confirmed"}
            and data["confirmed"] is True
            or action == "note-preview" and fields == {"action", "note_id", "title", "content", "tags"}
            or action == "note-apply" and fields == {"action", "update_id", "confirmed"}
            and isinstance(data["update_id"], str) and len(data["update_id"]) == 32 and data["confirmed"] is True
            or action == "note-cancel" and fields == {"action"}
            or action == "note-recovery" and fields == {"action"}
            or action == "note-restore" and fields == {"action", "recovery_id", "confirmed"}
            and isinstance(data["recovery_id"], str) and len(data["recovery_id"]) == 32 and data["confirmed"] is True
        )
        if not valid:
            self._send_json(400, {"error": "Invalid memory control."})
            return

        def control():
            self._invalidate_preview()
            agent = self.agent
            stores = {"conversations": agent.conv_store, "notes": agent.notes_mgr}
            removed = {}
            try:
                if action == "status":
                    agent.finish_legacy_cleanup()
                    result = {"sources": [store.status() for store in stores.values()],
                              "legacy_cleanup_pending": agent.conv_store.legacy_cleanup_pending(),
                              "clipboard_history": False, "embeddings_available": False,
                              "automatic_suggestions": False}
                elif action == "search":
                    result = {"records": stores[source].search(data["query"], data["limit"])}
                elif action == "inspect":
                    result = stores[source].page(data["after"], data["limit"], data["revision"])
                elif action == "note-preview":
                    result = agent.notes_mgr.prepare_update(data["note_id"], data["title"],
                                                           data["content"], data["tags"])
                elif action == "note-apply":
                    result = {"record": agent.notes_mgr.apply_update(
                        data["update_id"], cancelled=lambda: agent._model_cancelled() or agent._model_paused())}
                    self.server.reset_memory_context(agent.job_token)
                    result["cleanup_pending"] = agent.notes_mgr.status()["cleanup_pending"]
                elif action == "note-recovery":
                    result = agent.notes_mgr.preview_recovery()
                elif action == "note-restore":
                    result = {"record": agent.notes_mgr.restore_update(
                        data["recovery_id"], cancelled=lambda: agent._model_cancelled() or agent._model_paused())}
                    self.server.reset_memory_context(agent.job_token)
                    result["cleanup_pending"] = agent.notes_mgr.status()["cleanup_pending"]
                elif action == "note-cancel":
                    agent.notes_mgr.cancel_update()
                    result = {"status": "canceled"}
                else:
                    # Source changes invalidate RAM records, native observations and previews.
                    self.server.reset_memory_context(agent.job_token)
                    if action == "consent":
                        result = stores[source].set_consent(data["enabled"])
                    elif action == "retention":
                        if data["days"]:
                            agent.conv_store.set_legacy_cleanup_pending(True)
                        result = stores[source].set_retention(data["days"])
                        agent.finish_legacy_cleanup(strict=True)
                    else:
                        agent.conv_store.set_legacy_cleanup_pending(True)
                        targets = stores if source == "all" else {source: stores[source]}
                        errors = []
                        for name, store in targets.items():
                            try:
                                removed[name] = store.remove_all()
                            except (ValueError, OSError, sqlite3.Error):
                                errors.append(f"{name} cleanup is incomplete.")
                        try:
                            agent.finish_legacy_cleanup(strict=True)
                        except ValueError as exc:
                            errors.append(str(exc))
                        if errors:
                            return 409, {"error": " ".join(errors), "removed": removed,
                                         "legacy_cleanup_pending": agent.conv_store.legacy_cleanup_pending()}
                        result = {"removed": removed, "legacy_copies_removed": True}
                return 200, {"memory": result}
            except ValueError as exc:
                return 409, {"error": str(exc), "removed": removed}
            except (OSError, sqlite3.Error):
                return 409, {"error": "Memory maintenance did not complete. Check source status and retry.",
                             "removed": removed}

        # These bounded, explicit maintenance controls reserve the idle service.
        self._exclusive(control, interruptible=action in ("note-apply", "note-restore"),
                        require_no_preview=action in ("status", "search", "inspect", "note-preview",
                                                      "note-cancel", "note-recovery", "note-restore", "note-apply"),
                        preserve_note_review=action in ("status", "search", "inspect", "note-apply", "note-restore"))

    def _handle_suggestions(self):
        from emberos.model_packs import ModelError

        data = self._read_request()
        if data is None:
            return
        action = data.get("action")
        fields = set(data)
        ident = data.get("suggestion_id")
        valid_id = (isinstance(ident, str) and len(ident) == 32
                    and all(char in "0123456789abcdef" for char in ident))
        if action == "status" and fields == {"action"}:
            self._send_json(200, {"suggestion": self.server.suggestions.status()})
            return
        if action == "cancel" and fields == {"action", "suggestion_id"} and valid_id:
            if self.server.suggestions.invalidate(ident):
                self.server.cancel_submission(ident)
                self._send_json(200, {"suggestion": {"state": "canceled"}})
            else:
                self._send_json(409, {"error": "The suggestion expired or was canceled."})
            return
        schedule = (action == "schedule" and fields == {"action", "source", "record_id", "request", "confirmed"}
                    and data["source"] in ("notes", "conversations")
                    and type(data["record_id"]) is int and 0 < data["record_id"] <= 2**63-1
                    and isinstance(data["request"], str) and len(data["request"]) <= 4096
                    and data["confirmed"] is True)
        accept = (action == "accept" and fields == {"action", "suggestion_id", "confirmed"}
                  and valid_id and data["confirmed"] is True)
        if not (schedule or accept):
            self._send_json(400, {"error": "Invalid suggestion control."})
            return

        def control():
            job = self.agent.job_token
            try:
                if schedule:
                    result = self.server.suggestions.schedule(data["source"], data["record_id"],
                                                               data["request"], job.generation)
                else:
                    result = self.server.suggestions.accept(ident, job)
                return 200, {"suggestion": result}
            except ModelError as exc:
                return 503, {"error": str(exc)}
            except ValueError as exc:
                return 409, {"error": str(exc)}
            except (OSError, sqlite3.Error):
                return 409, {"error": "The suggestion could not complete. Check local source and task status."}

        self._exclusive(control, require_no_preview=True, accept_suggestion=ident if accept else None)

    def _handle_revision(self):
        data = self._read_request()
        if data is None:
            return
        required = {"revision_id", "task_request_id", "task_generation"}
        if (not required <= set(data) or set(data) - (required | {"request_id", "service_epoch"})
                or not data["revision_id"] or not data["task_request_id"]
                or type(data["task_generation"]) is not int or data["task_generation"] < 1):
            self._send_json(400, {"error": "Invalid revision fields."})
            return
        if not self._check_service_epoch(data):
            return
        self._exclusive(self._revision, data.get("request_id"), revision=data)

    def _revision(self):
        self._invalidate_preview()
        job = self.agent.job_token
        job.request_context = {"input": job.revision["request"], "attached_files": job.revision["attachments"]}
        job.plan = {"calls": job.revision["calls"]}
        return 200, self._result(self.agent.review_revision(job.revision))

    def _invalidate_preview(self):
        self.server.approval_id = None
        self.agent.pending_confirmation = None


    def _handle_desktop_scope(self):
        """Only authenticated program controls can grant a desktop scope."""
        from emberos.policy import PolicyError
        from emberos.model_catalog import ModelError
        data = self._read_request()
        if data is None:
            return
        action = data.get("action")
        if action == "revoke" and set(data) == {"action"}:
            self.server.revoke_desktop_scope()
            self._send_json(200, {"status": "revoked"})
            return
        if not (action in ("list", "actions") and set(data) == {"action"}
                or action == "review_action" and set(data) == {"action", "record_id", "reviewed"}
                and isinstance(data["record_id"], str) and data["reviewed"] is True
                or action == "grant" and set(data) == {"action", "window_id", "non_private"}
                and data.get("non_private") is True and isinstance(data["window_id"], str)
                or action == "crop" and set(data) == {"action", "path", "bounds", "non_private"}
                and data.get("non_private") is True and isinstance(data["path"], str)):
            self._send_json(400, {"error": "Invalid desktop scope control."})
            return

        def scope():
            self._invalidate_preview()
            try:
                desktop = self.agent.tools.desktop
                if action == "list":
                    result = desktop.list_windows()
                elif action == "grant":
                    result = desktop.grant(data["window_id"])
                elif action == "actions":
                    result = {"records": self.agent.snapshot_mgr.desktop_action_history()}
                elif action == "review_action":
                    desktop.invalidate()
                    result = self.agent.snapshot_mgr.review_desktop_action(data["record_id"])
                else:
                    result = desktop.share_crop(data["path"], data["bounds"])
                return 200, {"scope": result}
            except (PolicyError, ModelError, ValueError) as exc:
                return 409, {"error": str(exc)}
            except (OSError, RuntimeError):
                return 409, {"error": "The desktop scope failed. Check native permissions or refresh the window list."}

        self._exclusive(scope)

    def _handle_operations(self):
        data = self._read_request()
        if data is None:
            return
        if set(data) - {"steps", "request_id", "service_epoch"} or "steps" not in data:
            self._send_json(400, {"error": "Invalid operation fields."})
            return
        if not self._check_service_epoch(data):
            return
        self._exclusive(lambda: self._operations(data), data.get("request_id"))

    def _operations(self, data):
        self._invalidate_preview()
        self.agent.job_token.request_context = {"steps": data["steps"]}
        return 200, self._result(self.agent.run_operations(data["steps"]))

    def _handle_approval(self):
        data = self._read_request()
        if data is None:
            return
        required = {"decision", "approval_id", "preview_request_id", "preview_generation"}
        if (set(data) - (required | {"request_id", "file_index", "service_epoch"}) or not required <= set(data)
                or not data["approval_id"] or not data["preview_request_id"]
                or type(data["preview_generation"]) is not int or data["preview_generation"] < 1
                or data["decision"] not in ("approve", "cancel", "select")
                or (data["decision"] == "select") != ("file_index" in data)
                or ("file_index" in data and (type(data["file_index"]) is not int
                                             or data["file_index"] < 1))):
            self._send_json(400, {"error": "Invalid approval fields."})
            return
        if not self._check_service_epoch(data):
            return
        self._exclusive(lambda: self._approval(data), data.get("request_id"), preview=data)

    def _approval(self, data):
        # start_job checked the token and identity under the task lock.
        self.server.approval_id = None
        identity = (LOCAL_PRINCIPAL, data["preview_request_id"], data["preview_generation"])
        pending = self.agent.pending_confirmation
        if pending:
            self.agent.job_token.plan = {"action": pending["action"], "params": pending["params"]}
        response = self.agent.decide_preview(data["decision"], identity, data.get("file_index"))
        return 200, self._result(response)

    def _result(self, response):
        pending = self.agent.pending_confirmation
        result = {"response": response, "pending_confirmation": bool(pending)}
        if pending:
            pending["display_response"] = response
            self.server.approval_id = uuid4().hex
            approval = pending.get("approval")
            self.server.approval_deadline = (approval.expires if isinstance(approval, Approval)
                                             else time.monotonic() + APPROVAL_SECONDS)
            result["approval_id"] = self.server.approval_id
            if pending["action"] == "undo_last":
                result["record_count"] = len(pending["params"]["ids"])
        return result

    def _handle_restart(self):
        if not self.agent:
            return 503, {"error": "Agent not initialized"}
        self.agent.pending_confirmation = None

        self.server.approval_id = None
        self.agent.disconnect_runtime()
        try:
            if not self.agent.bitnet.restart_server():
                return 503, {"error": "The local runtime is unavailable."}
        except OSError:
            return 503, {"error": "The local runtime is unavailable."}
        self.agent.connect_runtime()
        return 200, {"status": "restarted"}

    def _handle_status(self):
        try:
            task = self.server.task_status()
            status = {
                **task,
                "service": "running",
                "runtime_server": self.agent.bitnet.get_server_status() if self.agent else "unknown",
                "gpu_mode": self.agent.config.gpu_mode if self.agent else "unknown",
                "model": "local",
                "memory_entries": self.agent.conv_store.get_session_count(self.agent.session_id) if self.agent and not task["busy"] else None,
                "server_port": self.agent.bitnet.server_port if self.agent else 0,
                "has_snapshots": self.agent.snapshot_mgr.available() if self.agent and not task["busy"] else False,
            }
            from emberos.bitnet_manager import BitNetManager
            runtime = self.agent.bitnet if self.agent else None
            if isinstance(runtime, BitNetManager):
                status["active_model_family"] = runtime.active_family
                status["configured_model_family"] = runtime.config.model_family
                status["active_model_runtime"] = runtime.active_runtime
                status["requested_model_backend"] = runtime.active_backend
                status["active_model_backend"] = runtime.active_backend
            self._send_json(200, status)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _handle_control(self):
        data = self._read_request()
        if data is None:
            return
        if set(data) - {"action", "request_id", "generation", "voice_id", "pause_generation", "service_epoch"}:
            self._send_json(400, {"error": "Unknown control field."})
            return
        if not self._check_service_epoch(data):
            return
        action = data.get("action")
        if action in ("interrupt", "pause", "resume", "voice_pause",
                      "voice_keep", "discard_preview"):
            voice_id = data.get("voice_id")
            if ((voice_id is not None or action in ("voice_pause", "voice_keep"))
                    and (not isinstance(voice_id, str) or not 1 <= len(voice_id) <= 80)):
                self._send_json(400, {"error": "Invalid or missing voice ID."})
                return
            pause = data.get("pause_generation")
            if pause is not None and (type(pause) is not int or pause < 0):
                self._send_json(400, {"error": "Invalid pause generation."})
                return
            control = self.server.control(action, data.get("request_id"), data.get("generation"),
                                          voice_id, pause)
            if control:
                status = {"interrupt": "Stop requested.", "pause": "Pause requested.",
                          "resume": "Resume requested.", "voice_pause": "Pause requested.",
                          "voice_keep": "Task remains paused.",
                          "discard_preview": "Preview canceled."}
                self._send_json(200, {"status": status[action], **control})
            else:
                self._send_json(409, {"error": "No matching task or invalid task state."})
        elif action == "rollback":
            if set(data) - {"action", "request_id", "service_epoch"}:
                self._send_json(400, {"error": "Invalid recovery fields."})
                return
            self._exclusive(self._preview_undo, data.get("request_id"))
        else:
            self._send_json(400, {"error": "Unknown control."})

    def _preview_undo(self):
        code, result = self._operations({"steps": [
            {"id": "1", "depends_on": [], "tool": "undo", "params": {}}]})
        result["detail"] = result.get("response", "")
        result["status"] = "confirmation required" if result.get("pending_confirmation") else "completed"
        return code, result

    def _send_json(self, code: int, data: dict, *, proof=None):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        if proof is None:
            self.close_connection = True
            self.send_header("Connection", "close")
        else:
            self.send_header("X-Ember-Proof", proof)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_standalone(api_port: int = 0):
    """Run the agent + API server directly (not as a Windows Service)."""
    from emberos.agent import EmberAgent
    from emberos.config import load_config

    config = load_config()
    if api_port:
        config.agent_api_port = api_port

    _setup_logging()
    agent = EmberAgent(config)
    httpd = AgentServer((config.server_host, config.agent_api_port), AgentAPIHandler, agent)
    try:
        agent.start()
        logger.info("Agent API on %s:%d", config.server_host, config.agent_api_port)
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.stop_for_shutdown()
        httpd.server_close()
        agent.stop()


# ── Windows Service implementation ──────────────────────────────

try:
    if sys.platform != "win32":
        raise ImportError("Windows service unavailable.")
    import win32serviceutil
    import win32service
    import win32event
    import servicemanager

    class EmberOSService(win32serviceutil.ServiceFramework):
        _svc_name_ = "EmberOSAgent"
        _svc_display_name_ = "EmberOS AI Agent"
        _svc_description_ = "EmberOS-Windows AI-powered agentic operating system layer"

        def __init__(self, args):
            win32serviceutil.ServiceFramework.__init__(self, args)
            self.hWaitStop = win32event.CreateEvent(None, 0, 0, None)
            self._agent = None
            self._httpd = None

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            logger.info("Service stop requested")
            if self._httpd:
                self._httpd.stop_for_shutdown()
            win32event.SetEvent(self.hWaitStop)

        def SvcDoRun(self):
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STARTED,
                (self._svc_name_, ""),
            )
            logger.info("Service starting...")

            server_thread = None
            try:
                from emberos.agent import EmberAgent
                from emberos.config import load_config

                import win32api
                import win32con
                import win32security
                token = win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                                                      win32con.TOKEN_QUERY)
                try:
                    sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
                    if win32security.ConvertSidToStringSid(sid) in ("S-1-5-18", "S-1-5-19", "S-1-5-20"):
                        raise PermissionError("Start the local API under the intended user's account.")
                finally:
                    token.Close()

                config = load_config()
                _setup_logging()
                self._agent = EmberAgent(config)
                self._httpd = AgentServer((config.server_host, config.agent_api_port),
                                          AgentAPIHandler, self._agent)
                self._agent.start()
                logger.info("Agent API on %s:%d", config.server_host, config.agent_api_port)

                # Run HTTP server in a thread
                server_thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
                server_thread.start()

                # Wait for stop signal
                win32event.WaitForSingleObject(self.hWaitStop, win32event.INFINITE)
            except Exception:
                logger.error("The local service stopped after a fatal error.")
            finally:
                if self._httpd:
                    if server_thread and server_thread.is_alive():
                        self._httpd.shutdown()
                    self._httpd.stop_for_shutdown()
                    self._httpd.server_close()
                if self._agent:
                    self._agent.stop()
                logger.info("Service stopped")

    _HAS_WIN32 = True
except ImportError:
    _HAS_WIN32 = False


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("install", "remove", "start", "stop", "restart", "update"):
        if not _HAS_WIN32:
            sys.exit("Windows service commands require Windows and pywin32. Use the foreground service.")
        win32serviceutil.HandleCommandLine(EmberOSService)
    else:
        import argparse

        parser = argparse.ArgumentParser(description="Start the foreground EmberOS service. Press Ctrl+C to stop.")
        parser.parse_args()
        run_standalone()
