"""Shared local interpreter and approval boundary."""

import json
import logging
import threading
import uuid
from typing import Optional

from emberos.bitnet_manager import BitNetManager
from emberos.config import Config, load_config
from emberos.context import SystemContextMonitor
from emberos.model_packs import ModelError
from emberos.memory import ConversationStore, ContextWindowManager
from emberos.snapshot import SnapshotManager
from emberos.tools import ToolRegistry, RECOVERABLE_OUTPUTS
from emberos.policy import (ActionTarget, Approval, LOCAL_PRINCIPAL, MAX_CALLS,
                            PolicyError, authorize, digest, local_path, READ_ONLY)
from emberos.interpreter import interpret, validate_steps
from emberos.needle import route

logger = logging.getLogger("emberos.agent")
MAX_PREVIEW_BYTES = 512 * 1024


class EmberAgent:
    """Core reasoning and action loop for EmberOS."""

    def __init__(self, config: Optional[Config] = None):
        self._lock = threading.RLock()
        self.config = config or load_config()

        # Components
        self.bitnet = BitNetManager(self.config)
        self.connect_runtime()
        self.session_id = str(uuid.uuid4())
        self.conv_store = ConversationStore(str(self.config.abs_memory_db_path))
        self.vector_store = None
        self.ctx_manager = ContextWindowManager(self.config, self.conv_store)
        self.context_monitor = SystemContextMonitor()
        self.snapshot_mgr = SnapshotManager(self.config.snapshot_max_bytes)

        # Notes manager (lazy-loaded to avoid circular import at module level)
        self._notes_mgr = None

        # Interrupt / confirmation state
        self.interrupt_flag = False
        self.job_token = None
        self.pending_confirmation: Optional[dict] = None

        self.tools = ToolRegistry(task_manager=lambda: self._task_mgr,
                                  notes_manager=lambda: self.notes_mgr)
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
        if self._notes_mgr is None:
            from use_cases.notes import NotesManager
            self._notes_mgr = NotesManager(str(self.config.abs_memory_db_path))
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
        self.connect_runtime()
        logger.info("Agent ready. The local model runtime is idle.")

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
        job = getattr(self, "job_token", None)
        return job.cancelled.is_set() if job is not None else self.interrupt_flag

    def _model_paused(self):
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

    def stop(self) -> None:
        """Stop all agent components."""
        logger.info("Stopping EmberOS agent...")
        self.context_monitor.stop()
        self.bitnet.stop_server()
        self.conv_store.close()
        if self._notes_mgr is not None:
            self._notes_mgr.close()
        if hasattr(self, "_task_manager_instance"):
            self._task_manager_instance.close()
        logger.info("Agent stopped")

    def _run(self, handler, *, invalidate=True):
        with self._lock:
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
                return str(exc)
            except (PolicyError, OSError, ValueError, RecursionError) as exc:
                self.pending_confirmation = None
                return f"The policy stopped the action. {exc}"

    def run_once(self, user_input: str) -> str:
        return self._run(lambda: self._process(user_input))

    def analyze_attachments(self, paths, user_input):
        return self._run(lambda: self._process(user_input, paths))

    def run_operations(self, steps):
        """Execute typed requests from the authenticated program interface."""
        def execute():
            result = self._dispatch_proposals(
                validate_steps(steps, {item["name"]: item for item in self.tools.list_tools()}))
            self._store_event(result)
            return result
        return self._run(execute)

    def decide_preview(self, decision, identity, file_index=None):
        """Consume only an explicit decision for the original preview identity."""
        def decide():
            pending = self.pending_confirmation
            if not pending or pending["identity"] != identity:
                return "Approval expired. Request a new preview."
            if decision == "select" and pending["action"] != "undo_last":
                raise PolicyError("The preview does not support record selection.")
            self.pending_confirmation = None
            if decision == "cancel":
                self._store_event("Preview canceled.")
                return "Preview canceled."
            plan = {"action": pending["action"], "params": pending["params"]}
            approval = pending["approval"]
            guard = pending.get("needle_guard")
            if guard is not None:
                self._check_needle_guard(guard)
            if decision == "approve":
                result = self._execute_confirmed(plan, approval, identity, needle_guard=guard)
                self._store_event(result)
                return result
            if decision != "select" or type(file_index) is not int:
                raise PolicyError("Invalid preview decision.")
            ids = plan["params"]["ids"]
            if not 1 <= file_index <= len(ids):
                raise PolicyError("Invalid record number.")
            observation = self._plan_observation(**plan)
            if not approval.consume(identity, plan, observation):
                return "Approval expired or the targets changed. Request a new preview."
            selected = ids[file_index - 1]
            result = self._queue_preview("undo_last", {"ids": [selected]},
                                         f"Recover {self.snapshot_mgr.describe(self.snapshot_mgr._load(selected))}?")
            if guard is not None and self.pending_confirmation:
                self.pending_confirmation["needle_guard"] = {**guard, "pause_generation": self._pause_generation()}
            self._store_event(result)
            return result
        return self._run(decide, invalidate=False)

    def _cancelled(self):
        """Check the current job at a boundary before the next action."""
        job = getattr(self, "job_token", None)
        return job.checkpoint() if job is not None else getattr(self, "interrupt_flag", False)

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
        return self._journal_id

    def _plan_observation(self, action, params):
        if action == "registry":
            observations = []
            for call in params["calls"]:
                _, observation, decision = self.tools.decision(
                    call["tool"], call["params"], self._identity(), params["source"])
                if decision == "deny":
                    raise PolicyError("The policy denied the proposal.")
                if call.get("observation") != observation:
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
        observation = self._plan_observation(action, params)
        if authorize(*self._identity(), "plan:" + action, params,
                     ActionTarget("direct"), observation) != "preview":
            raise PolicyError("The policy denied the preview.")
        plan = {"action": action, "params": params}
        if len(json.dumps(plan, ensure_ascii=True).encode("ascii")) > MAX_PREVIEW_BYTES:
            raise PolicyError("The preview exceeds the size limit. Select fewer targets.")
        identity = self._identity()
        self.pending_confirmation = {
            **plan, "description": description, "identity": identity,
            "approval": Approval.issue(identity, plan, observation),
        }
        return message or f"{description}\nUse the approval controls."

    def _preview_tools(self, calls, source):
        lines = ["Approve the following local actions:"]
        reviewed = []
        for call in calls:
            args, observation, decision = self.tools.decision(
                call["tool"], call["params"], self._identity(), source)
            if call["observation"] != observation:
                raise PolicyError("The target changed. Request a new preview.")
            if decision == "deny":
                return "The policy denied this action."
            reviewed.append({**call, "params": args, "observation": observation})
            name = call["tool"]
            lines.append(f"  Step {call['id']}. {name}: {json.dumps(args, ensure_ascii=True)}")
            if call["depends_on"]:
                lines.append(f"    After steps {', '.join(call['depends_on'])}")
            if (name not in READ_ONLY and name not in RECOVERABLE_OUTPUTS and
                    name not in ("move_file", "rename_file", "delete_file", "copy_file",
                                 "create_directory", "organize_folder")):
                lines.append(f"  File Undo is unavailable for {name}.")
        lines.append("Use the approval controls.")
        return self._queue_preview("registry", {"calls": reviewed, "source": source},
                                   "Execute the listed actions.", "\n".join(lines))

    def _check_needle_guard(self, guard):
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

        def cancelled():
            if self._cancelled():
                return True
            if needle_guard is not None and digest(self.tools.list_tools()) != needle_guard["registry_digest"]:
                raise PolicyError("The available capabilities changed. Request a new preview.")
            return False

        try:
            if self._cancelled():
                return "Stopped."
            if needle_guard is not None:
                self._check_needle_guard(needle_guard)
            observation = self._plan_observation(act, params)
            if (not isinstance(approval, Approval)
                    or not approval.consume(preview_identity, action, observation)):
                return "Approval expired or the targets changed. Request a new preview."
            if authorize(*self._identity(), "plan:" + act, params, ActionTarget("direct"),
                         observation) != "preview":
                return "The policy denied the confirmed action."
            if act == "organize_folder":
                from use_cases.file_ops import execute_move_plan
                result = execute_move_plan(
                    params["folder"], params["move_plan"],
                    snapshot_mgr=self.snapshot_mgr,
                    operation="organize",
                    cancelled=cancelled, job_id=self._journal_job(),
                )
                if result.get("interrupted"):
                    return (f"Stopped after {result['total_moved']} moves. "
                            f"{result['remaining']} moves remain. Request a new preview to continue.")
                if "error" in result:
                    return result["error"]
                moved = result.get("moved", {})
                lines = [f"Done! Moved {result.get('total_moved', 0)} file(s):"]
                for group_name, count in moved.items():
                    lines.append(f"  {group_name}/  \u2190  {count} file(s)")
                return "\n".join(lines)
            elif act == "registry":
                results = []
                registry = self.tools
                # The observations come from the original preview.
                reviewed = []
                for call in params["calls"]:
                    plan = {"tool": call["tool"], "params": call["params"]}
                    permit = Approval(*self._identity(), digest(plan), call["observation"],
                                      approval.expires)
                    reviewed.append((call["id"], plan, permit))
                for step_id, plan, permit in reviewed:
                    if cancelled():
                        break
                    result = registry.execute_tool(
                        plan["tool"], plan["params"], identity=self._identity(),
                        source=params["source"], approval=permit,
                        cancelled=cancelled,
                        snapshot_mgr=getattr(self, "snapshot_mgr", None),
                        journal_job_id=self._journal_job())
                    output = str(result.result) if result.success else f"Error: {result.error}"
                    results.append(f"Step {step_id}. {output}")
                    if not result.success:
                        break
                return "\n".join(results) or "Stopped."
            elif act == "remove_tasks":
                if cancelled():
                    return "Stopped."
                count = self._task_mgr.remove_ids(params["ids"], params["records"])
                return f"Removed {count} task(s)."
            elif act == "undo_last":
                results = []
                for ident in params["ids"]:
                    if cancelled():
                        results.append("Stopped.")
                        break
                    results.append(self.snapshot_mgr.rollback_by_id(ident, cancelled=cancelled))
                return "\n".join(results)
            else:
                return f"Unknown confirmed action: {act}"
        except InterruptedError:
            return "Stopped."
        except (PolicyError, OSError, ValueError, ModelError) as exc:
            return f"Cannot execute the approved action. {exc}"

    def _preview_organize(self, folder: str) -> str:
        from use_cases.file_ops import organize_folder_by_type
        result = organize_folder_by_type(local_path(folder))
        if "error" in result:
            return result["error"]
        moves = result["move_plan"]
        if not moves:
            return f"No files to organize in {folder}."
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
        lines = [f"Undo job {batch[0]['job_id']}"]
        for index, entry in enumerate(batch, 1):
            lines.append(f"{index}. {self.snapshot_mgr.describe(entry)}")
        lines.append("Use the approval controls.")
        return self._queue_preview("undo_last", {"ids": [entry["id"] for entry in batch]},
                                   "Recover selected actions.", "\n".join(lines))

    def _analyze_files(self, file_paths: list, question: str):
        self._require_inference()
        result = interpret(self, question, file_paths, answer_only=True)
        return result.get("answer", result.get("clarification"))

    def _summarize_file(self, path: str):
        return self._analyze_files([path], "Summarize the document.")

    def _process(self, user_input, attachments=()):
        role = "assistant"
        identity = self._identity()
        pause_generation = self._pause_generation()
        needle = None
        try:
            needle = route(self, user_input, attachments)
            if needle is None:
                self._require_inference()
                proposal = interpret(self, user_input, attachments)
            else:
                proposal = needle.proposal
            if self._cancelled() or identity != self._identity():
                return "Stopped."
            if needle is not None and pause_generation != self._pause_generation():
                raise ModelError("The interrupted Needle proposal expired. Submit a new request.")
            if "steps" in proposal:
                response = self._dispatch_proposals(
                    proposal["steps"], force_preview=needle is not None,
                    expected_registry=needle.registry_digest if needle is not None else None)
                role = "proposal" if self.pending_confirmation else ("assistant" if needle else "tool_result")
            else:
                response = proposal.get("answer", proposal.get("clarification"))
        except ModelError as exc:
            response = str(exc)
        except ImportError:
            response = "The optional local document reader is unavailable."
        except (PolicyError, OSError, ValueError, RecursionError) as exc:
            self.pending_confirmation = None
            response = ("The Needle proposal failed target or policy validation." if needle is not None
                        else f"The policy stopped the action. {exc}")
        if self._cancelled() or identity != self._identity():
            self.pending_confirmation = None
            return "Stopped."
        if needle is not None and pause_generation != self._pause_generation():
            self.pending_confirmation = None
            response = "The interrupted Needle proposal expired. Submit a new request."
            role = "assistant"
        if isinstance(user_input, str):
            self._store_turn(user_input, response, role, attachments)
        return response

    def _dispatch_proposals(self, calls, *, force_preview=False, expected_registry=None):
        """Validate a complete proposal before any action takes effect."""
        registry = self.tools
        if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_CALLS:
            return "Invalid proposal list."
        descriptors = registry.list_tools() if force_preview else None
        if force_preview:
            if len(calls) != 1 or digest(descriptors) != expected_registry:
                raise PolicyError("The available capabilities changed. Request a new preview.")
            validate_steps(calls, {item["name"]: item for item in descriptors})
        prepared = []
        decisions = []
        seen_effects = set()
        try:
            for call in calls:
                args, observation, decision = registry.decision(
                    call["tool"], call["params"], self._identity(), "proposal")
                if decision == "deny":
                    raise PolicyError("The policy denied a tool proposal.")
                if call["tool"] not in READ_ONLY:
                    fingerprint = digest({"tool": call["tool"], "params": args})
                    if fingerprint in seen_effects:
                        raise PolicyError("The plan repeats an effect.")
                    seen_effects.add(fingerprint)
                prepared.append({**call, "params": args, "observation": observation})
                decisions.append(decision)
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            if force_preview:
                return "The Needle proposal failed target or policy validation."
            return f"Invalid tool proposal. {exc}"

        if not force_preview:
            return self._dispatch_prepared(prepared, decisions)
        guard = {"registry_digest": expected_registry, "calls": prepared, "decisions": decisions,
                 "pause_generation": self._pause_generation()}
        self._check_needle_guard(guard)
        response = self._dispatch_prepared(prepared, decisions, force_preview=True)
        if self.pending_confirmation:
            self._check_needle_guard(guard)
            self.pending_confirmation["needle_guard"] = guard
            description = next(item["description"] for item in descriptors
                               if item["name"] == prepared[0]["tool"])
            pending = self.pending_confirmation
            if (pending["action"] != "registry"
                    or pending["params"]["calls"][0]["tool"] != prepared[0]["tool"]):
                scope = json.dumps(prepared[0]["params"], ensure_ascii=True)
                response = f"Arguments {scope}\n{response}"
            response = f"Needle action preview.\n{description}\n{response}"
        return response

    def _dispatch_prepared(self, prepared, decisions, *, force_preview=False):
        registry = self.tools
        undo = [call for call in prepared if call["tool"] == "undo"]
        if undo:
            if len(prepared) != 1:
                return "Request recovery as a separate action."
            return self.preview_undo(**undo[0]["params"])

        batches = [call for call in prepared if call["tool"] == "delete_files"]
        if batches:
            if len(prepared) != 1:
                return "Request batch deletion as a separate action."
            return self._preview_delete_files(**batches[0]["params"])

        removals = [call for call in prepared
                    if call["tool"] in ("remove_task", "clear_completed_tasks", "clear_all_tasks")]
        if removals:
            if len(prepared) != 1:
                return "Request task removal as a separate action."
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
                return "Request file organization as a separate action."
            return self._preview_organize(organize[0]["params"]["folder"])
        if force_preview or "preview" in decisions:
            return self._preview_tools(prepared, "proposal")
        results = []
        for call in prepared:
            if self._cancelled():
                return "Stopped."
            if registry.decision(call["tool"], call["params"], self._identity(), "proposal")[1] != call["observation"]:
                return "The target changed. Request a new preview."
            result = registry.execute_tool(call["tool"], call["params"],
                                           identity=self._identity(), cancelled=self._cancelled,
                                           snapshot_mgr=self.snapshot_mgr,
                                           journal_job_id=self._journal_job())
            output = str(result.result) if result.success else f"Error: {result.error}"
            results.append(f"Step {call['id']}. {output}")
            if not result.success:
                break
        return "\n".join(results)

    def _store_turn(self, user_input, response, role="assistant", attachments=()):
        if self._cancelled():
            return
        context = json.dumps({"attached_files": list(attachments)}, ensure_ascii=True) if attachments else None
        self.conv_store.add(self.session_id, "user", user_input, context_snapshot=context)
        self.conv_store.add(self.session_id, role, response)
        self.conv_store.enforce_max(self.config.max_total_conversations)

    def _store_event(self, response):
        if not self._cancelled():
            self.conv_store.add(self.session_id, "proposal" if self.pending_confirmation else "tool_result", response)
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
