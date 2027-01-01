"""Shared local interpreter and approval boundary."""

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
import uuid
from typing import Optional

from emberos.bitnet_manager import BitNetManager
from emberos.config import Config, load_config
from emberos.context import SystemContextMonitor
from emberos.model_packs import ModelError
from emberos.memory import ConversationStore, ContextWindowManager, MemoryArtifacts, contains_sensitive
from emberos.snapshot import SnapshotManager
from emberos.tools import ToolRegistry, RECOVERABLE_OUTPUTS
from emberos.policy import (ActionTarget, Approval, LOCAL_PRINCIPAL, MEMORY_PATHS,
                            PolicyError, authorize, digest, local_path, READ_ONLY, REQUEST_ONLY, DESKTOP_READS, DESKTOP_EFFECTS)
from emberos.interpreter import interpret, validate_steps, validate_observations, MAX_OBSERVATION_ROUNDS
from emberos.needle import route

logger = logging.getLogger("emberos.agent")
MAX_PREVIEW_BYTES = 512 * 1024


class EmberAgent:
    """Core reasoning and action loop for EmberOS."""

    def __init__(self, config: Optional[Config] = None):
        self._lock = threading.RLock()
        self._dialogue = threading.local()
        self._voice_context = False
        self.config = config or load_config()

        # Components
        self.bitnet = BitNetManager(self.config)
        self.connect_runtime()
        self.session_id = str(uuid.uuid4())
        self.conv_store = ConversationStore(str(self.config.abs_memory_db_path))
        self.conv_store.begin_session(self.session_id)
        self.vector_store = None
        self.memory_artifacts = MemoryArtifacts(self.config)
        self.ctx_manager = ContextWindowManager(self.config, self.conv_store)
        self.context_monitor = SystemContextMonitor()
        self.snapshot_mgr = SnapshotManager(self.config.snapshot_max_bytes)

        from use_cases.notes import NotesManager
        self._notes_mgr = NotesManager(str(self.config.abs_memory_db_path))

        # Interrupt / confirmation state
        self.interrupt_flag = False
        self.job_token = None
        self.pending_confirmation: Optional[dict] = None

        self.tools = ToolRegistry(task_manager=lambda: self._task_mgr,
                                  notes_manager=lambda: self.notes_mgr,
                                  cancelled=lambda: self._model_cancelled() or self._model_paused(),
                                  snapshot_mgr=self.snapshot_mgr,
                                  conversation_store=self.conv_store,
                                  memory_paths=self.memory_artifacts.protected_paths())
        self.tools.register(
            "analyze_files", "Answer a question about selected documents.",
            {"file_paths": {"type": "array", "description": "Absolute file paths"},
             "question": {"type": "string", "description": "Question about their content"}},
            self._analyze_files, group="documents")
        self.tools.register(
            "summarize_file", "Summarize a selected document.",
            {"path": {"type": "string", "description": "Absolute file path"}},
            self._summarize_file, group="documents")
        self.tools.register(
            "delete_files", "Preview deletion of an exact list of regular files.",
            {"paths": {"type": "array", "description": "Distinct absolute file paths"}},
            self._preview_delete_files, group="files")
        self.tools.register(
            "clear_all_tasks", "Preview removal of all current tasks.",
            {}, self._preview_all_tasks, group="tasks")
        self.tools.register(
            "undo", "Preview recovery of a journal job or one numbered record.",
            {"job_id": {"type": "string", "description": "Journal job ID (default: latest)"},
             "file_index": {"type": "integer", "description": "Record number (default: all)"}},
            self.preview_undo, group="recovery")

    @property
    def notes_mgr(self):
        return self._notes_mgr

    def start(self) -> None:
        """Start all agent components."""
        logger.info("Starting EmberOS agent...")
        logger.info("GPU mode: %s", self.config.gpu_mode)
        if self.config.gpu_mode == "cuda":
            logger.info("GPU: %s (%d MB VRAM)", self.config.gpu_name, self.config.gpu_vram_mb)
        else:
            logger.info("CPU: %s, %d threads", self.config.cpu_arch, self.config.threads)

        # Desktop and clipboard observations require an explicit request.
        # Do not capture private desktop data as part of service startup.

        # Cleanup old snapshots on start
        try:
            self.snapshot_mgr.cleanup_old(self.config.snapshot_retention_days)
        except Exception:
            pass

        # No model executable, embedding library or weights are opened here.
        self.conv_store.enforce_max(self.config.max_total_conversations)
        self.finish_legacy_cleanup()
        self.connect_runtime()
        logger.info("Agent ready. The local model runtime is idle.")

    def finish_legacy_cleanup(self, *, strict=False):
        """Retry only legacy cleanup that the user already confirmed."""
        if not self.conv_store.legacy_cleanup_pending():
            return True
        try:
            self.memory_artifacts.remove()
            self.conv_store.set_legacy_cleanup_pending(False)
            return True
        except (ValueError, OSError, sqlite3.Error) as exc:
            if strict:
                if isinstance(exc, ValueError):
                    raise
                raise ValueError("Legacy memory cleanup is pending. Review the app data paths and retry.") from None
            logger.warning("Legacy memory cleanup is pending.")
            return False

    def disconnect_runtime(self):
        self.llm = None

    def connect_runtime(self):
        """Expose the lazy local client after startup or reset."""
        self.llm = self.bitnet
        self.bitnet.cancelled = self._model_cancelled
        self.bitnet.paused = self._model_paused
        self.bitnet.wait_at_pause = self._model_pause_checkpoint
        self.bitnet.pause_generation = self._pause_generation

    def _model_cancelled(self):
        """Check Stop without blocking a native process at a pause boundary."""
        guard = getattr(self._dialogue, "obsolete", None)
        if guard is not None:
            return guard()
        job = getattr(self, "job_token", None)
        if job is None:
            return self.interrupt_flag
        return (job.cancelled.is_set() or (job.language_generation is not None
                                          and job.language_generation != job.pause_generation)
                or (getattr(job, "suggestion_guard", None) is not None and job.suggestion_guard()))

    def _model_paused(self):
        if getattr(self._dialogue, "obsolete", None) is not None:
            return False
        job = getattr(self, "job_token", None)
        return job is not None and job.state in ("pausing", "paused")

    def _pause_generation(self):
        return getattr(getattr(self, "job_token", None), "pause_generation", 0)

    def _model_pause_checkpoint(self, timeout):
        job = getattr(self, "job_token", None)
        if job is not None:
            job.checkpoint(timeout=timeout)

    def _require_inference(self):
        if self.llm is None:
            raise ModelError("The local model is unavailable. Manual controls remain available.")
        try:
            self.llm.require_available("text")
        except ModelError as exc:
            raise ModelError(f"The local model is unavailable. {exc}") from exc

    def new_conversation(self):
        """Start independent local context after the server reserves the idle state."""
        with self._lock:
            self.tools.desktop.invalidate()
            self.session_id = str(uuid.uuid4())
            self.conv_store.begin_session(self.session_id)
            self.notes_mgr.cancel_update()
            self.pending_confirmation = None
            self._voice_context = False
            self._private_turn = False
            self._outcomes = []

    def stop(self) -> None:
        """Stop all agent components."""
        logger.info("Stopping EmberOS agent...")
        try:
            self.tools.desktop.close()
        except (PolicyError, OSError):
            logger.error("The native observation process did not close.")
        self.context_monitor.stop()
        self.bitnet.stop_server()
        self.conv_store.close()
        if self._notes_mgr is not None:
            self._notes_mgr.close()
        if hasattr(self, "_task_manager_instance"):
            self._task_manager_instance.close()
        logger.info("Agent stopped")

    def _run(self, handler, *, invalidate=True, voice=False):
        with self._lock:
            self._private_turn = self.dialogue_privacy(voice)
            self._outcomes = []
            if invalidate:
                self.pending_confirmation = None
            if self._cancelled():
                return "Stopped."
            self._local_generation = getattr(self, "_local_generation", 0) + 1
            self._local_identity = (LOCAL_PRINCIPAL, uuid.uuid4().hex, self._local_generation)
            try:
                return handler()
            except InterruptedError:
                return "Stopped."
            except ModelError as exc:
                return self._failed(str(exc))
            except (PolicyError, OSError, ValueError, RecursionError) as exc:
                self.pending_confirmation = None
                return self._failed(f"The policy stopped the action. {exc}")

    def _failed(self, message):
        job = getattr(self, "job_token", None)
        if job is not None:
            job.failed = True
        return message

    def run_once(self, user_input: str, *, voice=False) -> str:
        return self._run(lambda: self._process(user_input), voice=voice)

    def analyze_attachments(self, paths, user_input, *, voice=False):
        return self._run(lambda: self._process(user_input, paths), voice=voice)

    def dialogue_privacy(self, voice):
        # A later answer can quote a prior transcript. Keep the remainder
        # of a session with voice context in memory as well.
        if voice:
            self._voice_context = True
        return self._voice_context

    def record_dialogue(self, text, result, *, voice, context, attachments=()):
        # The dialogue can contain native observations and prior task data.
        self.conv_store.make_private(self.session_id)
        self.conv_store.add(self.session_id, "user", text, volatile=True,
                            context_snapshot=json.dumps({"interrupted_task": context,
                                                        "attached_files": list(attachments)}, ensure_ascii=True))
        role = "proposal" if "revision_id" in result or "control_proposal" in result else "assistant"
        self.conv_store.add(self.session_id, role, result["response"], volatile=True)
        self.conv_store.enforce_max(self.config.max_total_conversations)

    def interpret_dialogue(self, job, text, obsolete, *, attachments=()):
        """Interpret a paused task without admitting an effect or a second model process."""
        if not self.bitnet._lock.acquire(blocking=False):
            return {"response": "The local model is busy. The task remains paused."}
        self._dialogue.obsolete = obsolete
        try:
            if obsolete():
                raise InterruptedError("The dialogue expired.")
            self._require_inference()
            controls = job.dialogue_controls()
            context = self._paused_context(job)
            proposal = interpret(self, text, attachments, interrupted=context, controls=controls)
            if obsolete():
                raise InterruptedError("The dialogue expired.")
            if "control" in proposal:
                labels = {"interrupt": "Stop", "resume": "Resume"}
                return {"response": f"Select {labels[proposal['control']]} to confirm the task control.",
                        "control_proposal": proposal["control"]}
            kind = "observe" if "observe" in proposal else "steps"
            if kind in proposal:
                return self._prepare_revision(proposal[kind], text, attachments,
                                              observation=kind == "observe", prior_task=context)
            return {"response": "The task remains paused.\n" +
                    proposal.get("answer", proposal.get("clarification"))}
        except ModelError as exc:
            return {"response": str(exc) + " The task remains paused."}
        except (PolicyError, OSError, ValueError, RecursionError) as exc:
            return {"response": f"The dialogue failed validation. {exc} The task remains paused."}
        finally:
            del self._dialogue.obsolete
            self.bitnet._lock.release()

    def _paused_context(self, job):
        context = job.dialogue_context()
        job_id = context["journal_job_id"]
        if job_id is not None:
            # Read durable records only. Do not reconcile or inspect user
            # targets from the dialogue thread while an effect is paused.
            context["journal_records"] = [
                {key: record.get(key) for key in ("id", "state", "original_path", "destination")}
                for record in self.snapshot_mgr.list_snapshots() if record.get("job_id") == job_id
            ]
        return context

    def _prepare_revision(self, calls, text, attachments=(), *, observation=False, prior_task=None):
        """Prepare a typed draft. This boundary performs no tool execution."""
        prepared, decisions, registry_digest = self._prepare_proposals(calls, observations_only=observation)
        revision = {"calls": prepared, "decisions": decisions, "registry_digest": registry_digest,
                    "observation": observation, "request": text, "attachments": list(attachments),
                    "prior_task": prior_task}
        if len(json.dumps(revision, ensure_ascii=True).encode("ascii")) > MAX_PREVIEW_BYTES:
            raise PolicyError("The revision exceeds the size limit.")
        lines = ["The task remains paused. Stop the task, then review this revision."]
        for call in prepared:
            lines.append(f"Step {call['id']}. {call['tool']} {json.dumps(call['params'], ensure_ascii=True)}")
        return {"response": "\n".join(lines), "revision": revision}

    def review_revision(self, revision):
        """Build a new exact preview. The dialogue never supplies approval."""
        def review():
            calls = [{key: call[key] for key in ("id", "depends_on", "tool", "params")}
                     for call in revision["calls"]]
            prepared, decisions, registry_digest = self._prepare_proposals(
                calls, observations_only=revision["observation"])
            if (prepared != revision["calls"] or decisions != revision["decisions"]
                    or registry_digest != revision["registry_digest"]):
                raise PolicyError("The revised targets or capabilities changed. Submit a new request.")
            if revision["observation"]:
                continuation = self._continuation(revision["request"], revision["attachments"])
                continuation["prior_task"] = revision["prior_task"]
                response, _ = self._observe(prepared, decisions, registry_digest, continuation, force_preview=True)
            else:
                response = self._dispatch_prepared(prepared, decisions, force_preview=True)
                if self.pending_confirmation:
                    self._bind_registry_guard(prepared, decisions, registry_digest)
            self._store_event(response)
            return response
        return self._run(review, voice=revision.get("voice", False))

    def run_operations(self, steps):
        """Execute typed requests from the authenticated program interface."""
        def execute():
            self.conv_store.make_private(self.session_id)
            result = self._dispatch_proposals(steps)
            self._store_event(result)
            return result
        return self._run(execute)

    def decide_preview(self, decision, identity, file_index=None):
        """Consume only an explicit decision for the original preview identity."""
        def decide():
            pending = self.pending_confirmation
            if not pending or pending["identity"] != identity:
                return self._failed("Approval expired. Request a new preview.")
            if decision == "select" and pending["action"] != "undo_last":
                raise PolicyError("The preview does not support record selection.")
            self.pending_confirmation = None
            self._private_turn = self.dialogue_privacy(pending.get("voice", False))
            if decision == "cancel":
                self._store_event("Preview canceled.")
                return "Preview canceled."
            plan = {"action": pending["action"], "params": pending["params"]}
            approval = pending["approval"]
            guard = pending.get("needle_guard", pending.get("registry_guard"))
            if guard is not None:
                self._check_offer_guard(guard)
            if decision == "approve":
                result = self._execute_confirmed(plan, approval, identity,
                                                 needle_guard=pending.get("needle_guard"))
                continuation = pending.get("continuation")
                if continuation and self._observations_settled(len(plan["params"]["calls"])):
                    continuation = {**continuation,
                                    "observations": continuation["observations"] + self._outcomes}
                    result = self._plan_text(continuation)
                self._store_event(result)
                return result
            if decision != "select" or type(file_index) is not int:
                raise PolicyError("Invalid preview decision.")
            ids = plan["params"]["ids"]
            if not 1 <= file_index <= len(ids):
                raise PolicyError("Invalid record number.")
            observation = self._plan_observation(**plan)
            if not approval.consume(identity, plan, observation):
                return self._failed("Approval expired or the targets changed. Request a new preview.")
            selected = ids[file_index - 1]
            result = self._queue_preview("undo_last", {"ids": [selected]},
                                         f"Recover {self.snapshot_mgr.describe(self.snapshot_mgr._load(selected))}?")
            if guard is not None and self.pending_confirmation:
                if "needle_guard" in pending:
                    self.pending_confirmation["needle_guard"] = {**guard, "pause_generation": self._pause_generation()}
                else:
                    self.pending_confirmation["registry_guard"] = guard
            self._store_event(result)
            return result
        return self._run(decide, invalidate=False)

    def _cancelled(self):
        """Check the current job at a boundary before the next action."""
        guard = getattr(self._dialogue, "obsolete", None)
        if guard is not None:
            return guard()
        job = getattr(self, "job_token", None)
        if job is None:
            return getattr(self, "interrupt_flag", False)
        return (job.checkpoint() or (job.language_generation is not None
                                    and job.language_generation != job.pause_generation))

    def _identity(self):
        job = getattr(self, "job_token", None)
        if job is not None:
            return LOCAL_PRINCIPAL, job.ident, job.generation
        if not hasattr(self, "_local_identity"):
            self._local_identity = (LOCAL_PRINCIPAL, uuid.uuid4().hex, 0)
        return self._local_identity

    def _journal_job(self):
        identity = self._identity()
        if getattr(self, "_journal_identity", None) != identity:
            self._journal_identity = identity
            self._journal_id = uuid.uuid4().hex
        job = getattr(self, "job_token", None)
        if job is not None:
            job.journal_job_id = self._journal_id
        return self._journal_id

    def _plan_observation(self, action, params):
        if action == "registry":
            observations = []
            for call in params["calls"]:
                args, observation, decision = self.tools.decision(
                    call["tool"], call["params"], self._identity(), params["source"])
                if decision == "deny" or ("decision" in call and call["decision"] != decision):
                    raise PolicyError("The proposed permission changed. Request a new preview.")
                if args != call["params"] or call.get("observation") != observation:
                    raise PolicyError("The target changed. Request a new preview.")
                observations.append(observation)
            return digest(observations)
        if action == "remove_tasks":
            records = self._task_mgr.select_ids(params["ids"])
            if records != params["records"]:
                raise PolicyError("The tasks changed. Request a new preview.")
            return digest(records)
        if action == "undo_last":
            return self.snapshot_mgr.observation(params["ids"])
        # Move plans also validate each file at the transaction boundary.
        return digest(params)

    def _queue_preview(self, action, params, description, message=None):
        if self._cancelled():
            return "Stopped."
        self.conv_store.make_private(self.session_id)
        observation = self._plan_observation(action, params)
        if authorize(*self._identity(), "plan:" + action, params,
                     ActionTarget("direct"), observation) != "preview":
            raise PolicyError("The policy denied the preview.")
        plan = {"action": action, "params": params}
        if len(json.dumps(plan, ensure_ascii=True).encode("ascii")) > MAX_PREVIEW_BYTES:
            raise PolicyError("The preview exceeds the size limit. Select fewer targets.")
        identity = self._identity()
        job = getattr(self, "job_token", None)
        if job is not None:
            job.set_title({"organize_folder": "File review", "undo_last": "Recovery review",
                           "remove_tasks": "Task review", "registry": "Action review"}.get(action, "Review"))
        self.pending_confirmation = {
            **plan, "description": description, "identity": identity,
            "approval": Approval.issue(identity, plan, observation),
            "pause_generation": self._pause_generation(),
            "voice": getattr(self, "_private_turn", False),
        }
        return message or f"{description}\nUse the approval controls."

    def _preview_tools(self, calls, source):
        lines = ["Please check these steps." if len(calls) > 1 else "Please check this action."]
        reviewed = []
        for call in calls:
            args, observation, decision = self.tools.decision(
                call["tool"], call["params"], self._identity(), source)
            if call["observation"] != observation:
                raise PolicyError("The target changed. Request a new preview.")
            if decision == "deny":
                return "The policy denied this action."
            reviewed.append({**call, "params": args, "observation": observation, "decision": decision})
            name = call["tool"]
            description = self.tools.get_tool(name).description
            prefix = f"Step {call['id']}. " if len(calls) > 1 else ""
            lines.append(prefix + description)
            for key, value in args.items():
                label = key.replace("_", " ").capitalize()
                # Keep exact strings and escape line breaks in untrusted file names.
                shown = json.dumps(value, ensure_ascii=True)
                if isinstance(value, bool):
                    shown = "Yes" if value else "No"
                lines.append(f"  {label}: {shown}")
            if name == "note_update":
                before, current = self.notes_mgr.observe_update(args["note_id"])
                if current != observation:
                    raise PolicyError("The note changed. Request a new preview.")
                lines.append("    Current note " + json.dumps(before, ensure_ascii=True))
            if name in DESKTOP_READS:
                scope = self.tools.desktop.review(name, observation)
                lines.append("    Shared scope " + json.dumps(scope, ensure_ascii=True))
            if name in DESKTOP_EFFECTS:
                target = self.tools.desktop.checkbox_target(**args)
                if digest(target) != observation:
                    raise PolicyError("The checkbox observation changed.")
                lines.append("    Exact checkbox " + json.dumps(target, ensure_ascii=True))
                lines.append("    The application can make irreversible changes. Check the result in the application.")
            if call["depends_on"]:
                lines.append(f"    After steps {', '.join(call['depends_on'])}")
            if (name not in READ_ONLY and name not in RECOVERABLE_OUTPUTS and
                    name not in ("move_file", "rename_file", "delete_file", "copy_file",
                                 "create_directory", "organize_folder")):
                lines.append(f"  File Undo is unavailable for {name}.")
        lines.append("Select Confirm to go ahead, or cancel to leave things as they are.")
        if len("\n".join(lines).encode("utf-8")) > MAX_PREVIEW_BYTES:
            raise PolicyError("The review exceeds the display limit. Request fewer steps.")
        return self._queue_preview("registry", {"calls": reviewed, "source": source},
                                   "Execute the listed actions.", "\n".join(lines))

    def _check_offer_guard(self, guard):
        """Recheck the original offer and exact original action at approval."""
        if digest(self.tools.list_tools()) != guard["registry_digest"]:
            raise PolicyError("The available capabilities changed. Request a new preview.")
        for call, expected in zip(guard["calls"], guard["decisions"]):
            try:
                args, observation, decision = self.tools.decision(
                    call["tool"], call["params"], self._identity(), "proposal")
            except (PolicyError, OSError, ValueError) as exc:
                raise PolicyError("The proposed target or permission changed. Request a new preview.") from exc
            if (args != call["params"] or observation != call["observation"]
                    or decision != expected or decision == "deny"):
                raise PolicyError("The proposed target or permission changed. Request a new preview.")

    def _execute_confirmed(self, action: dict, approval: Approval, preview_identity, *, needle_guard=None) -> str:
        """Execute a previously confirmed action."""
        act = action.get("action")
        params = action.get("params", {})

        job = getattr(self, "job_token", None)
        if job is not None:
            job.plan = action

        def cancelled():
            if self._cancelled():
                return True
            if time.monotonic() >= approval.expires:
                raise PolicyError("The approval expired. Request a new preview.")
            if needle_guard is not None and digest(self.tools.list_tools()) != needle_guard["registry_digest"]:
                raise PolicyError("The available capabilities changed. Request a new preview.")
            return False

        try:
            if self._cancelled():
                return "Stopped."
            if needle_guard is not None:
                self._check_offer_guard(needle_guard)
            observation = self._plan_observation(act, params)
            if (not isinstance(approval, Approval)
                    or not approval.consume(preview_identity, action, observation)):
                return self._failed("Approval expired or the targets changed. Request a new preview.")
            if authorize(*self._identity(), "plan:" + act, params, ActionTarget("direct"),
                         observation) != "preview":
                return self._failed("The policy denied the confirmed action.")
            if act == "organize_folder":
                from use_cases.file_ops import execute_move_plan
                if job is not None:
                    job.begin_progress("files", len(params["move_plan"]))
                result = execute_move_plan(
                    params["folder"], params["move_plan"],
                    snapshot_mgr=self.snapshot_mgr,
                    operation="organize",
                    cancelled=cancelled, job_id=self._journal_job(),
                    on_move=(lambda: job.report_progress("settled")) if job is not None else None,
                )
                incomplete = result.get("interrupted") or "error" in result
                if incomplete and result["completed"]:
                    self._record_outcome("organize_folder", {"folder": params["folder"]}, "settled",
                                         {"completed": result["completed"], "total_moved": result["total_moved"],
                                          "job_id": result["job_id"]})
                self._record_outcome("organize_folder", {"folder": params["folder"]},
                                     "incomplete" if incomplete else "settled", result)
                if result.get("interrupted"):
                    return (f"Stopped after {result['total_moved']} moves. "
                            f"{result['remaining']} moves remain. Request a new preview to continue.")
                if "error" in result:
                    if job is not None:
                        job.report_progress("failed")
                    return result["error"]
                moved = result.get("moved", {})
                total = result["total_moved"]
                files = "file" if total == 1 else "files"
                folders = "folder" if len(moved) == 1 else "folders"
                lines = [f"Moved {total} {files} into {len(moved)} {folders}."]
                for group_name, count in moved.items():
                    lines.append(f"{group_name}   ·   {count} {'file' if count == 1 else 'files'}")
                return "\n".join(lines)
            elif act == "registry":
                return self._execute_steps(params["calls"], params["source"], cancelled,
                                           approval=approval)
            elif act == "remove_tasks":
                if cancelled():
                    return "Stopped."
                count = self._task_mgr.remove_ids(params["ids"], params["records"])
                self._record_outcome("remove_tasks", {"ids": params["ids"]},
                                     "settled" if count == len(params["ids"]) else "incomplete",
                                     {"removed": count})
                return f"Removed {count} task(s)."
            elif act == "undo_last":
                if job is not None:
                    job.begin_progress("records", len(params["ids"]))
                results = []
                undone = 0
                for ident in params["ids"]:
                    if cancelled():
                        results.append("Stopped.")
                        break
                    result = self.snapshot_mgr.rollback_by_id(ident, cancelled=cancelled)
                    results.append(result)
                    try:
                        state = self.snapshot_mgr._load(ident).get("state")
                    except (OSError, ValueError):
                        state = "unknown"
                    undone += int(state == "undone")
                    self._record_outcome("undo", {"record_id": ident},
                                         "settled" if state == "undone" else "incomplete",
                                         {"state": state, "detail": result})
                    if job is not None:
                        job.report_progress("settled" if state == "undone" else "incomplete")
                if undone == len(params["ids"]) and undone > 1:
                    results.insert(0, f"Undid all {undone} changes.")
                return "\n".join(results)
            else:
                return self._failed(f"Unknown confirmed action: {act}")
        except InterruptedError:
            return "Stopped."
        except (PolicyError, OSError, ValueError, ModelError) as exc:
            return self._failed(f"Cannot execute the approved action. {exc}")

    def _preview_organize(self, folder: str, by_content: bool = False) -> str:
        from use_cases.file_ops import organize_folder_by_type, preview_content_groups
        if by_content:
            token = MEMORY_PATHS.set(self.tools.memory_paths)
            try:
                result = preview_content_groups(folder, cancelled=self._cancelled)
            finally:
                MEMORY_PATHS.reset(token)
        else:
            result = organize_folder_by_type(local_path(folder))
        if "error" in result:
            return result["error"]
        moves = result["move_plan"]
        if by_content and not moves:
            return "No related text documents qualify for a group."
        if not moves:
            return f"No files to organize in {folder}."
        if by_content:
            groups = result["groups"]
            label = "folder" if len(groups) == 1 else "folders"
            lines = [f"Move {len(moves)} files into {len(groups)} new {label}?"]
            for name, files in groups.items():
                lines.append(name)
                lines.extend(f"    {json.dumps(file)}" for file in files)
            unchanged = result["unchanged_files"]
            if unchanged:
                lines.append(f"Other files that will stay in place: {unchanged}.")
            lines.extend([result["explanation"], "Full paths for each move"])
            for move in moves:
                source = json.dumps(move["source"], ensure_ascii=True)
                destination = json.dumps(move["destination"], ensure_ascii=True)
                lines.append(f"  {source} → {destination}")
        else:
            lines = [f"Organization preview ({len(moves)} files):"]
            for move in moves:
                lines.append(f"  {move['source']} → {move['destination']}")
        lines.append("Use the approval controls.")
        return self._queue_preview("organize_folder",
                                   {"folder": result["folder"], "move_plan": moves},
                                   f"Organize {folder}", "\n".join(lines))

    @property
    def _task_mgr(self):
        """Lazy-loaded TaskManager."""
        from use_cases.tasks import TaskManager
        if not hasattr(self, "_task_manager_instance"):
            self._task_manager_instance = TaskManager(str(self.config.abs_memory_db_path))
        return self._task_manager_instance

    def _preview_delete_files(self, paths: list):
        calls = []
        for index, path in enumerate(paths, 1):
            if self._cancelled():
                return "Stopped."
            args, observation, decision = self.tools.decision(
                "delete_file", {"path": path}, self._identity(), "proposal")
            if decision != "preview":
                raise PolicyError("The deletion requires review.")
            calls.append({"id": str(index), "depends_on": [], "tool": "delete_file",
                          "params": args, "observation": observation})
        return self._preview_tools(calls, "proposal")

    def _preview_all_tasks(self):
        return self._preview_task_removal(self._task_mgr.removal_candidates(all_tasks=True))

    def _preview_task_removal(self, tasks):
        if not tasks:
            return "No tasks to remove."
        lines = ["Remove these tasks? File Undo is unavailable for this action."]
        for task in tasks:
            lines.append(f"  #{task['id']} {task['title']}")
        lines.append("Use the approval controls.")
        records = sorted(tasks, key=lambda task: task["id"])
        return self._queue_preview("remove_tasks", {"ids": [task["id"] for task in records],
                                                     "records": records},
                                   "Remove the listed tasks.", "\n".join(lines))

    def preview_undo(self, job_id: str = None, file_index: int = None):
        # Job and record identifiers must refer to the real journal.
        batch = self.snapshot_mgr.batch(job_id)
        if not batch:
            return "No recent operations to recover."
        if file_index is not None:
            if type(file_index) is not int or not 1 <= file_index <= len(batch):
                return "Invalid record number."
            batch = [batch[file_index - 1]]
        lines = ["Review the last change." if len(batch) == 1
                 else f"Review these {len(batch)} changes before you undo them."]
        for index, entry in enumerate(batch, 1):
            lines.append(f"{index}. {self.snapshot_mgr.describe(entry)}")
        lines.append("Use the approval controls.")
        return self._queue_preview("undo_last", {"ids": [entry["id"] for entry in batch]},
                                   "Recover selected actions.", "\n".join(lines))

    def _document_answer(self, operation, paths, question=""):
        job = getattr(self, "job_token", None)
        if job is not None and job.language_generation is None:
            job.language_generation = self._pause_generation()
        self._require_inference()
        result = interpret(self, question, paths, answer_only=True, document_operation=operation)
        if self._cancelled():
            raise InterruptedError("The interrupted document analysis expired.")
        if "clarification" in result:
            raise ModelError(result["clarification"])
        return result["answer"]

    def _analyze_files(self, file_paths: list, question: str):
        return self._document_answer("analyze_files", file_paths, question)

    def _summarize_file(self, path: str):
        return self._document_answer("summarize_file", [path])

    def _continuation(self, text, attachments=()):
        return {"request": text, "attachments": list(attachments), "rounds": MAX_OBSERVATION_ROUNDS,
                "observations": [], "seen": []}

    def _observations_settled(self, expected):
        return (len(self._outcomes) == expected
                and all(outcome["status"] == "settled" for outcome in self._outcomes))

    def _plan_text(self, continuation):
        """Continue the complete request only with settled observations."""
        generation = self._pause_generation()
        job = getattr(self, "job_token", None)
        if job is not None and job.language_generation is None:
            job.language_generation = generation
        self._require_inference()
        deadline = time.monotonic() + self.config.model_timeout_seconds
        while True:
            if self._cancelled() or generation != self._pause_generation():
                raise ModelError("The interrupted language proposal expired. Submit a new request.")
            proposal = interpret(self, continuation["request"], continuation["attachments"],
                                 observations=continuation["observations"], deadline=deadline,
                                 prior_task=continuation.get("prior_task"))
            if self._cancelled() or generation != self._pause_generation():
                raise ModelError("The interrupted language proposal expired. Submit a new request.")
            if "observe" not in proposal:
                if "steps" in proposal:
                    return self._dispatch_proposals(proposal["steps"])
                return proposal.get("answer", proposal.get("clarification"))
            prepared, decisions, registry_digest = self._prepare_proposals(proposal["observe"], observations_only=True)
            response, continuation = self._observe(prepared, decisions, registry_digest, continuation)
            if continuation is None:
                return response

    def _observe(self, prepared, decisions, registry_digest, continuation, *, force_preview=False):
        if continuation["rounds"] <= 0:
            raise ModelError("The observation limit was reached. Submit a new request.")
        fingerprints = [digest({"tool": call["tool"], "params": call["params"],
                                "observation": call["observation"]}) for call in prepared]
        if (len(set(fingerprints)) != len(fingerprints)
                or any(mark in continuation["seen"] for mark in fingerprints)):
            raise PolicyError("The model repeated an unchanged observation request.")
        continuation = {**continuation, "rounds": continuation["rounds"] - 1,
                        "seen": continuation["seen"] + fingerprints}
        self._outcomes = []
        job = getattr(self, "job_token", None)
        if job is not None:
            job.plan = {"observe": prepared}
        response = self._dispatch_prepared(prepared, decisions, force_preview=force_preview)
        if self.pending_confirmation:
            self.pending_confirmation["continuation"] = continuation
            self._bind_registry_guard(prepared, decisions, registry_digest)
            return response, None
        if self._observations_settled(len(prepared)):
            continuation["observations"] = continuation["observations"] + self._outcomes
            return response, continuation
        return response, None

    def _process(self, user_input, attachments=()):
        if attachments or not isinstance(user_input, str) or contains_sensitive(user_input):
            self.conv_store.make_private(self.session_id)
        identity = self._identity()
        pause_generation = self._pause_generation()
        job = getattr(self, "job_token", None)
        if job is not None and job.language_generation is None:
            job.language_generation = pause_generation
        needle = None
        try:
            needle = route(self, user_input, attachments)
            if needle is None:
                response = self._plan_text(self._continuation(user_input, attachments))
            else:
                proposal = needle.proposal
                if self._cancelled() or identity != self._identity():
                    return "Stopped."
                if pause_generation != self._pause_generation():
                    raise ModelError("The interrupted Needle proposal expired. Submit a new request.")
                if "steps" in proposal:
                    response = self._dispatch_proposals(
                        proposal["steps"], force_preview=True, expected_registry=needle.registry_digest)
                else:
                    response = proposal.get("answer", proposal.get("clarification"))
        except ModelError as exc:
            response = self._failed(str(exc))
        except ImportError:
            response = self._failed("The optional local document reader is unavailable.")
        except (PolicyError, OSError, ValueError, RecursionError) as exc:
            self.pending_confirmation = None
            response = self._failed("The Needle proposal failed target or policy validation." if needle is not None
                                    else f"The policy stopped the action. {exc}")
        if self._cancelled() or identity != self._identity():
            self.pending_confirmation = None
            return "Stopped."
        if pause_generation != self._pause_generation():
            self.pending_confirmation = None
            name = "Needle" if needle is not None else "language"
            response = f"The interrupted {name} proposal expired. Submit a new request."
        if isinstance(user_input, str):
            self._store_turn(user_input, response, "proposal" if self.pending_confirmation else "assistant",
                             attachments)
        return response

    def _prepare_proposals(self, calls, *, observations_only=False):
        """Validate all steps and resolve their current targets before dispatch."""
        registry = self.tools
        descriptors = registry.list_tools()
        validate = validate_observations if observations_only else validate_steps
        validate(calls, {item["name"]: item for item in descriptors})
        if len(calls) != 1 and any(call["tool"] in DESKTOP_EFFECTS for call in calls):
            raise PolicyError("Request each desktop action separately with a fresh observation.")
        prepared, decisions = [], []
        seen_effects = set()
        for call in calls:
            if self._cancelled():
                raise InterruptedError("Stopped.")
            args, observation, decision = registry.decision(
                call["tool"], call["params"], self._identity(), "proposal")
            if decision == "deny":
                raise PolicyError("The policy denied a tool proposal.")
            if call["tool"] not in READ_ONLY:
                fingerprint = digest({"tool": call["tool"], "params": args})
                if fingerprint in seen_effects:
                    raise PolicyError("The plan repeats an effect.")
                seen_effects.add(fingerprint)
            prepared.append({**call, "params": args, "observation": observation, "decision": decision})
            decisions.append(decision)
        return prepared, decisions, digest(descriptors)

    def _dispatch_proposals(self, calls, *, force_preview=False, expected_registry=None):
        """Validate a complete proposal before any action takes effect."""
        if force_preview and (len(calls) != 1 or digest(self.tools.list_tools()) != expected_registry):
            raise PolicyError("The available capabilities changed. Request a new preview.")
        try:
            prepared, decisions, registry_digest = self._prepare_proposals(calls)
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            if force_preview:
                return self._failed("The Needle proposal failed target or policy validation.")
            return self._failed(f"Invalid tool proposal. {exc}")
        if force_preview and registry_digest != expected_registry:
            raise PolicyError("The available capabilities changed. Request a new preview.")
        job = getattr(self, "job_token", None)
        if job is not None:
            job.plan = {"calls": prepared}
        guard = {"registry_digest": registry_digest, "calls": prepared, "decisions": decisions,
                 "pause_generation": self._pause_generation()}
        if force_preview:
            self._check_offer_guard(guard)
        response = self._dispatch_prepared(prepared, decisions, force_preview=force_preview)
        if self.pending_confirmation:
            if force_preview:
                self._check_offer_guard(guard)
                self.pending_confirmation["needle_guard"] = guard
                description = self.tools.get_tool(prepared[0]["tool"]).description
                pending = self.pending_confirmation
                if (pending["action"] != "registry"
                        or pending["params"]["calls"][0]["tool"] != prepared[0]["tool"]):
                    scope = json.dumps(prepared[0]["params"], ensure_ascii=True)
                    response = f"{description}\nDetails: {scope}\n{response}"
            else:
                self._bind_registry_guard(prepared, decisions, registry_digest)
        return response

    def _bind_registry_guard(self, calls, decisions, registry_digest):
        # Specialized previews bind their own exact records. The enclosing
        # folder may gain unrelated files after an organization preview.
        registry_plan = self.pending_confirmation["action"] == "registry"
        self.pending_confirmation["registry_guard"] = {
            "registry_digest": registry_digest, "calls": calls if registry_plan else [],
            "decisions": decisions if registry_plan else []}

    def _dispatch_prepared(self, prepared, decisions, *, force_preview=False):
        if prepared:
            self.conv_store.make_private(self.session_id)
        undo = [call for call in prepared if call["tool"] == "undo"]
        if undo:
            if len(prepared) != 1:
                return self._failed("Request recovery as a separate action.")
            return self.preview_undo(**undo[0]["params"])

        batches = [call for call in prepared if call["tool"] == "delete_files"]
        if batches:
            if len(prepared) != 1:
                return self._failed("Request batch deletion as a separate action.")
            return self._preview_delete_files(**batches[0]["params"])

        removals = [call for call in prepared
                    if call["tool"] in ("remove_task", "clear_completed_tasks", "clear_all_tasks")]
        if removals:
            if len(prepared) != 1:
                return self._failed("Request task removal as a separate action.")
            call = removals[0]
            if call["tool"] == "clear_all_tasks":
                return self._preview_all_tasks()
            tasks = (self._task_mgr.select_ids([call["params"]["task_id"]])
                     if call["tool"] == "remove_task" else self._task_mgr.removal_candidates())
            return self._preview_task_removal(tasks)
        organize = [call for call in prepared if call["tool"] == "organize_folder"
                    and not call["params"]["preview_only"]]
        if organize:
            if len(prepared) != 1:
                return self._failed("Request file organization as a separate action.")
            params = organize[0]["params"]
            return self._preview_organize(params["folder"], by_content=params["by_content"])
        if force_preview or "preview" in decisions:
            return self._preview_tools(prepared, "proposal")
        return self._execute_steps(prepared, "proposal", self._cancelled)

    def _execute_steps(self, calls, source, cancelled, *, approval=None):
        job = getattr(self, "job_token", None)
        if job is not None:
            job.begin_progress("steps", len(calls))
        results = []
        for call in calls:
            if cancelled():
                break
            plan = {"tool": call["tool"], "params": call["params"]}
            permit = (Approval(*self._identity(), digest(plan), call["observation"], approval.expires)
                      if approval is not None else None)
            try:
                args, observation, decision = self.tools.decision(
                    call["tool"], call["params"], self._identity(), source)
                if (args != call["params"] or observation != call["observation"] or decision == "deny"
                        or ("decision" in call and decision != call["decision"])):
                    raise PolicyError("The target or permission changed. Request a new preview.")
            except (PolicyError, OSError, ValueError, RuntimeError) as exc:
                self._record_outcome(call["tool"], call["params"], "failed", str(exc), call=call)
                if job is not None:
                    job.report_progress("failed")
                results.append(str(exc))
                break
            result = self.tools.execute_tool(
                call["tool"], call["params"], identity=self._identity(), source=source, approval=permit,
                cancelled=cancelled, snapshot_mgr=self.snapshot_mgr, journal_job_id=self._journal_job())
            status = "failed"
            if result.success:
                status = ("requested" if call["tool"] in REQUEST_ONLY else
                          "model_answer" if call["tool"] in ("analyze_files", "summarize_file") else "settled")
            if result.status == "uncertain":
                status = "uncertain"
                if job is not None:
                    job.desktop_uncertain_id = result.result["id"]
            output = result.result if result.success or status == "uncertain" else result.error
            recorded = self._record_outcome(call["tool"], call["params"], status, output, call=call)
            if job is not None:
                job.report_progress(recorded["status"])
            if recorded["status"] == "incomplete":
                results.append(recorded["detail"])
                break
            results.append(f"Step {call['id']}. " + (str(output) if result.success else f"Error: {result.error}"))
            if not result.success:
                break
        return "\n".join(results) or "Stopped."

    def _record_outcome(self, tool, params, status, result, *, call=None):
        """Keep actual outcomes even if Stop suppresses the final reply."""
        _, request_id, generation = self._identity()
        record = {"tool": tool, "params": params, "status": status, "result": result,
                  "request_id": request_id, "generation": generation, "journal_job_id": self._journal_job(),
                  "observed_at": datetime.now(timezone.utc).isoformat()}
        if call is not None:
            record.update(step_id=call["id"], observation=call["observation"])
        serialized = json.dumps(record, ensure_ascii=True)
        if len(serialized.encode("ascii")) > MAX_PREVIEW_BYTES:
            record = {"tool": tool, "status": "incomplete", "request_id": request_id,
                      "generation": generation, "journal_job_id": self._journal_job(),
                      "detail": "The outcome exceeds the evidence limit. Request a smaller observation."}
            serialized = json.dumps(record, ensure_ascii=True)
            status = "incomplete"
            result = record["detail"]
        self._outcomes.append(record)
        if status in ("failed", "incomplete", "uncertain"):
            self._failed(str(result))
        role = {"settled": "tool_result", "requested": "tool_request", "model_answer": "assistant"}.get(
            status, "tool_failure")
        self.conv_store.make_private(self.session_id)
        self.conv_store.add(self.session_id, role, str(result), tool_calls=serialized, volatile=True)
        return record

    def _proposal_context(self):
        pending = self.pending_confirmation
        if pending:
            return json.dumps({"action": pending["action"], "params": pending["params"],
                               "identity": pending["identity"]}, ensure_ascii=True)
        return None

    def _store_turn(self, user_input, response, role="assistant", attachments=()):
        if self._cancelled():
            return
        context = json.dumps({"attached_files": list(attachments)}, ensure_ascii=True) if attachments else None
        if contains_sensitive(user_input, response):
            self.conv_store.make_private(self.session_id)
        voice = getattr(self, "_private_turn", False)
        self.conv_store.add(self.session_id, "user", user_input, context_snapshot=context, volatile=voice)
        self.conv_store.add(self.session_id, role, response, context_snapshot=self._proposal_context(), volatile=voice)
        self.conv_store.enforce_max(self.config.max_total_conversations)

    def _store_event(self, response):
        if not self._cancelled():
            self.conv_store.add(self.session_id, "proposal" if self.pending_confirmation else "status", response,
                                context_snapshot=self._proposal_context(), volatile=getattr(self, "_private_turn", False))
            self.conv_store.enforce_max(self.config.max_total_conversations)

    def run_interactive_loop(self):
        """Accept ordinary language until EOF or Ctrl+C."""
        while True:
            try:
                user_input = input("\nYou> ")
            except (EOFError, KeyboardInterrupt):
                break
            if user_input.strip():
                print(f"\nEmberOS> {self.run_once(user_input)}")
