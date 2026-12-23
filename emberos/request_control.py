"""Serialize jobs and control them at cooperative checkpoints."""
import threading
import socket
import time
from emberos.local_access import LocalAccess
from emberos.policy import DESKTOP_TOOLS
from http.server import ThreadingHTTPServer
from uuid import uuid4


class Job:
    def __init__(self, ident, generation, interruptible, changed=lambda: None):
        self.ident = ident
        self.generation = generation
        self.interruptible = interruptible
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.condition = threading.Condition()
        self.state = "running"
        self.voice_id = None
        self.voice_ids = set()
        self.pause_generation = 0
        self.language_generation = None
        self.failed = False
        self.desktop_uncertain_id = None
        self.request_context = None
        self.plan = None
        self.revision_pending = False
        self.changed = changed
        self.progress = None
        self.action_title = "Local request"
        self.background_suggestion = None
        self.suggestion_guard = None
        self.suggestion_result = None
        self.suggestion_error = None

    def begin_progress(self, unit, total):
        with self.condition:
            self.action_title = {"files": "Move files", "records": "Recover files",
                                 "steps": "Local actions"}[unit]
            self.progress = {"unit": unit, "total": total, "reported": 0,
                             "verified": 0, "exceptions": 0}
            self.changed()

    def set_title(self, title):
        with self.condition:
            self.action_title = title
            self.changed()

    def report_progress(self, status):
        with self.condition:
            if self.progress is None:
                return
            self.progress["reported"] += 1
            if status == "settled":
                self.progress["verified"] += 1
            elif status in ("failed", "incomplete", "uncertain"):
                self.progress["exceptions"] += 1
            self.changed()

    def view_progress(self):
        with self.condition:
            return dict(self.progress) if self.progress is not None else None

    def dialogue_controls(self):
        return ("interrupt",) if self.revision_pending else ("interrupt", "resume")

    def dialogue_context(self):
        return {"request": self.request_context, "proposed_or_approved_plan": self.plan,
                "request_id": self.ident, "generation": self.generation, "state": self.state,
                "journal_job_id": getattr(self, "journal_job_id", None)}

    def wait_for_pause(self, pause_generation, timeout):
        with self.condition:
            self.condition.wait_for(lambda: self.state != "pausing"
                                    or self.pause_generation != pause_generation, timeout=timeout)
            return self.state == "paused" and self.pause_generation == pause_generation

    def checkpoint(self, timeout=None):
        """Wait at a pause boundary. Return True if Stop was requested."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.condition:
            while self.state in ("pausing", "paused"):
                if self.state != "paused":
                    self.state = "paused"
                    self.changed()
                self.condition.notify_all()
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    break
                self.condition.wait(remaining)
            return self.cancelled.is_set()

    def control(self, action, voice_id=None):
        with self.condition:
            if not self.interruptible:
                return False
            if action != "voice_pause" and voice_id is not None and voice_id != self.voice_id:
                return False
            if action in ("voice_pause", "voice_keep") and not voice_id:
                return False
            if action == "interrupt" and voice_id is None:
                self.cancelled.set()
                self.state = "stopping"
                self.voice_id = None
            elif action == "pause" and self.state in ("running", "pausing", "paused"):
                self.pause_generation += 1
                if self.state == "running":
                    self.state = "pausing"
                self.voice_id = None
            elif action == "voice_pause" and self.state in ("running", "pausing", "paused"):
                # Reject a delayed or repeated request from a previous turn.
                if voice_id in self.voice_ids:
                    return False
                self.voice_ids.add(voice_id)
                self.pause_generation += 1
                self.voice_id = voice_id
                if self.state == "running":
                    self.state = "pausing"
            elif action == "voice_keep" and self.state in ("pausing", "paused"):
                self.voice_id = None
            elif (action == "resume" and voice_id is None and not self.revision_pending
                  and self.state in ("running", "pausing", "paused")):
                if self.state != "running":
                    self.pause_generation += 1
                self.state = "running"
                self.voice_id = None
            else:
                return False
            self.condition.notify_all()
            self.changed()
            return True


class AgentServer(ThreadingHTTPServer):
    # A file transaction must finish before the interpreter can exit.
    daemon_threads = False
    allow_reuse_address = not hasattr(socket, 'SO_EXCLUSIVEADDRUSE')

    def __init__(self, address, handler, agent):
        self.agent = agent
        self._state = threading.Lock()
        self._active = None
        self._generation = 0
        self._conversation_generation = 0
        self._used_ids = {}
        self.approval_id = None
        self.approval_deadline = 0
        self._last_task = None
        self._closing = False
        self._dialogue = None
        self._revision = None
        self._events = threading.Condition()
        self._event_sequence = 0
        self.service_epoch = uuid4().hex
        self._event_slots = threading.BoundedSemaphore(4)
        from emberos.suggestions import SuggestionScheduler
        self.suggestions = SuggestionScheduler(self)
        if address[0] not in ("127.0.0.1", "localhost"):
            raise ValueError("The local API requires the IPv4 loopback address.")
        self.access = None
        super().__init__(("127.0.0.1", address[1]), handler)
        try:
            self.access = LocalAccess(self.server_port)
        except BaseException:
            super().server_close()
            raise

    def task_changed(self):
        # This lock is independent of the job and server state locks.
        with self._events:
            self._event_sequence += 1
            self._events.notify_all()

    def task_event(self, epoch, after):
        # Bound the number and lifetime of idle connections. Capture the
        # sequence before the snapshot so a concurrent change cannot be lost.
        if not self._event_slots.acquire(blocking=False):
            return None
        try:
            with self._events:
                self._events.wait_for(
                    lambda: self._closing or epoch != self.service_epoch
                    or after != self._event_sequence, timeout=10)
                sequence = self._event_sequence
            return {"epoch": self.service_epoch, "sequence": sequence,
                    "task": self.task_status()}
        finally:
            self._event_slots.release()

    def cancel_submission(self, ident):
        """Cancel a locally submitted request even before it gets a job generation."""
        with self._state:
            if self._closing:
                return None
            job = self._active
            self.suggestions.invalidate(ident)
            if ident not in self._used_ids or self._used_ids[ident] == "canceled":
                # start_job checks this same identity table and lock before effects.
                self._used_ids[ident] = "canceled"
                return {"request_id": ident, "state": "canceled",
                        "status": "Request canceled before start."}
            if job is not None and job.ident == ident and job.control("interrupt"):
                self.agent.tools.desktop.invalidate()
                self.agent.interrupt_flag = True
                return {"request_id": ident, "generation": job.generation, "state": "stopping",
                        "status": "Stop requested."}
            if job is None and self._last_task and self._last_task["request_id"] == ident:
                if self.approval_id is not None or self.agent.pending_confirmation is not None:
                    self.approval_id = None
                    self.agent.pending_confirmation = None
                    self.agent.tools.desktop.invalidate()
                    self._last_task = {**self._last_task, "preview_discarded": True}
                    self.task_changed()
                    return {"request_id": ident, "generation": self._last_task["generation"],
                            "state": "discarded", "status": "Preview canceled."}
                return {"request_id": ident, "generation": self._last_task["generation"],
                        "state": "ended", "status": "The task ended."}
            return None

    def preview_status(self):
        with self._state:
            pending = self.agent.pending_confirmation
            if (self._active is not None or self._dialogue is not None or not pending
                    or self.approval_id is None or self._last_task is None
                    or time.monotonic() >= self.approval_deadline
                    or pending["identity"][1:] != (self._last_task["request_id"], self._last_task["generation"])
                    or "display_response" not in pending):
                return None
            result = {"request_id": self._last_task["request_id"], "generation": self._last_task["generation"],
                      "service_epoch": self.service_epoch,
                      "approval_id": self.approval_id, "response": pending["display_response"]}
            if pending["action"] == "undo_last":
                result["record_count"] = len(pending["params"]["ids"])
            return result

    def new_conversation(self, generation):
        self._yield_background(expected_generation=generation)
        with self._state:
            if (self._closing or self._active is not None or self._dialogue is not None
                    or generation != self._generation):
                return None
            self.suggestions.invalidate()
            self.agent.new_conversation()
            self.approval_id = None
            self._revision = None
            self._last_task = None
            self._generation += 1
            self._conversation_generation += 1
            self.task_changed()
            return {"generation": self._generation, "session_id": self.agent.session_id,
                    "service_epoch": self.service_epoch}

    def reset_memory_context(self, job):
        """Publish a fresh conversation after an exclusive memory control."""
        with self._state:
            if self._active is not job or self._dialogue is not None:
                raise RuntimeError("The memory control expired.")
            self.agent.conv_store.clear_volatile()
            self.agent.new_conversation()
            self.approval_id = None
            self._revision = None
            self._conversation_generation += 1
            self.task_changed()

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self):
        self.stop_for_shutdown()
        self.suggestions.close()
        if self.access is not None:
            self.access.close()
            self.access = None
        super().server_close()

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(15)
        return conn, addr

    def _yield_background(self, ident=None, expected_generation=None):
        # Foreground controls have priority. Wait outside the state lock so
        # Stop, status, and the model's cleanup can proceed independently.
        with self._state:
            job = self._active
            if (self._closing or ident in self._used_ids
                    or expected_generation is not None and expected_generation != self._generation
                    or job is None or job.background_suggestion is None):
                return
            self.suggestions.invalidate(job.background_suggestion)
            if job.control("interrupt"):
                self.agent.interrupt_flag = True
        job.finished.wait(5)

    def start_job(self, ident=None, *, interruptible=True, expected_generation=None, preview=None,
                  revision=None, require_no_preview=False, background_suggestion=None,
                  accept_suggestion=None):
        ident = ident or uuid4().hex
        if background_suggestion is None and accept_suggestion is None and preview is None and revision is None:
            self._yield_background(ident, expected_generation)
        with self._state:
            if (self._closing or ident in self._used_ids
                    or expected_generation is not None and expected_generation != self._generation):
                return None
            if (self._active is not None or self._dialogue is not None
                    or require_no_preview and self.agent.pending_confirmation is not None):
                return None
            if preview is not None:
                pending = self.agent.pending_confirmation
                if (not pending or self.approval_id != preview["approval_id"]
                        or time.monotonic() >= self.approval_deadline
                        or pending["identity"][1:] != (preview["preview_request_id"], preview["preview_generation"])):
                    return None
            draft = None
            if revision is not None:
                record = self._revision
                if (record is None or self._last_task is None
                        or self._last_task["task_state"] != "stopped"
                        or self._generation != revision["task_generation"]
                        or record["binding"] != (revision["revision_id"], revision["task_request_id"],
                                                 revision["task_generation"])
                        or time.monotonic() >= record["expires"]):
                    return None
                draft = record["draft"]
            if background_suggestion is not None:
                if not self.suggestions.matches(background_suggestion):
                    return None
            elif accept_suggestion is not None:
                if not self.suggestions.matches(accept_suggestion, ready=True):
                    return None
            else:
                self.suggestions.invalidate()
            self._revision = None
            self._generation += 1
            self._used_ids[ident] = "job"
            job = Job(ident, self._generation, interruptible, self.task_changed)
            job.background_suggestion = background_suggestion
            job.revision = draft
            self._active = job
            self.agent.interrupt_flag = False
            self.agent.job_token = job
            self.task_changed()
            return job

    def finish_job(self, job, code, data):
        # Check the pause state again under the state lock. A control request
        # can arrive between the checkpoint and acquisition of this lock.
        while True:
            job.checkpoint()
            with self._state:
                if self._active is not job:
                    raise RuntimeError("Task identity mismatch")
                if job.state in ("pausing", "paused"):
                    continue
                if job.cancelled.is_set():
                    job.state = "stopped"
                    self.agent.pending_confirmation = None

                    self.approval_id = None
                    code = 200
                    response = "Stopped. An action that started before Stop may have completed."
                    if job.desktop_uncertain_id:
                        response += f" Review desktop action {job.desktop_uncertain_id}."
                    detail = "detail" in data
                    data = {"response": response, "pending_confirmation": False}
                    if detail:
                        data.update(detail=response, status="stopped")
                else:
                    pending = self.agent.pending_confirmation if self.agent else None
                    expired_needle = (pending and "needle_guard" in pending
                                      and pending["needle_guard"]["pause_generation"] != job.pause_generation)
                    expired_language = (job.language_generation is not None
                                        and job.language_generation != job.pause_generation)
                    expired_preview = (pending and "pause_generation" in pending
                                       and pending["pause_generation"] != job.pause_generation)
                    if expired_needle or expired_language or expired_preview:
                        self.agent.pending_confirmation = None
                        self.approval_id = None
                        name = "Needle" if expired_needle else "language" if expired_language else "task"
                        data = {"response": f"The interrupted {name} proposal expired. Submit a new request.",
                                "pending_confirmation": False}
                    job.state = ("failed" if code >= 400 or job.failed or expired_needle
                                 or expired_language or expired_preview else "completed")
                data.update(request_id=job.ident, generation=job.generation,
                            task_state=job.state, service_epoch=self.service_epoch)
                self.agent.interrupt_flag = False
                self.agent.job_token = None
                self._last_task = {"request_id": job.ident, "generation": job.generation,
                                   "task_state": job.state, "progress": job.view_progress(),
                                   "action_title": job.action_title, "service_epoch": self.service_epoch}
                data["progress"] = self._last_task["progress"]
                data["action_title"] = job.action_title
                if job.background_suggestion is not None:
                    self.suggestions.settle(job)
                elif job.state != "completed":
                    self.suggestions.invalidate()
                self._active = None
                job.finished.set()
                self.task_changed()
                return code, data

    def start_dialogue(self, ident, generation, pause_generation, dialogue_id):
        """Reserve one interpretation for the exact pause request."""
        with self._state:
            job = self._active
            if (self._closing or job is None or self._dialogue is not None
                    or dialogue_id in self._used_ids or job.ident != ident or job.generation != generation
                    or job.state not in ("pausing", "paused") or job.pause_generation != pause_generation):
                return None
            self._used_ids[dialogue_id] = "dialogue"
            self._revision = None
            job.pause_generation += 1
            ticket = (job, job.pause_generation, dialogue_id)
            self._dialogue = ticket
            self.task_changed()
            return ticket

    def dialogue_obsolete(self, ticket):
        job, pause_generation, _ = ticket
        with self._state:
            return (self._closing or self._dialogue != ticket or self._active is not job
                    or job.state != "paused" or job.pause_generation != pause_generation)

    def settle_dialogue(self, ticket, result):
        """Bind a revision to the held task. No model output can resume it."""
        job, pause_generation, dialogue_id = ticket
        with self._state:
            if (self._closing or self._dialogue != ticket or self._active is not job
                    or job.state != "paused" or job.pause_generation != pause_generation):
                return None
            draft = result.pop("revision", None)
            if draft is not None:
                from emberos.policy import APPROVAL_SECONDS
                job.revision_pending = True
                self._revision = {"binding": (dialogue_id, job.ident, job.generation),
                                  "draft": draft, "expires": time.monotonic() + APPROVAL_SECONDS}
                result["revision_id"] = dialogue_id
            result.update(request_id=job.ident, generation=job.generation,
                          dialogue_id=dialogue_id, pause_generation=pause_generation,
                          task_state="paused", pending_confirmation=False, service_epoch=self.service_epoch)
            return result

    def finish_dialogue(self, ticket):
        with self._state:
            if self._dialogue == ticket:
                self._dialogue = None
                self.task_changed()

    def control(self, action, ident, generation, voice_id=None, pause_generation=None):
        with self._state:
            if not ident or type(generation) is not int:
                return False
            job = self._active
            if action == "discard_preview":
                if (job is not None or self._last_task is None
                        or (self.approval_id is None and self.agent.pending_confirmation is None)
                        or self._last_task["request_id"] != ident
                        or self._last_task["generation"] != generation):
                    return False
                self.agent.pending_confirmation = None
                self.agent.tools.desktop.invalidate()
                self.approval_id = None
                self._last_task = {**self._last_task, "preview_discarded": True}
                self.task_changed()
                return {"request_id": ident, "generation": generation, "task_state": "discarded",
                        "pause_generation": None, "service_epoch": self.service_epoch}
            if (job is None or ident != job.ident or generation != job.generation
                    or (action == "resume" and self._dialogue is not None)
                    or (pause_generation is not None and pause_generation != job.pause_generation)
                    or not job.control(action, voice_id)):
                return False
            if action in ("pause", "voice_pause", "resume"):
                self._revision = None
            if action in ("interrupt", "pause", "voice_pause"):
                self.agent.tools.desktop.invalidate()
                if job.background_suggestion is not None:
                    self.suggestions.invalidate(job.background_suggestion)
            self.agent.interrupt_flag = job.cancelled.is_set()
            return {"request_id": job.ident, "generation": job.generation,
                    "task_state": job.state, "pause_generation": job.pause_generation,
                    "voice_id": job.voice_id, "service_epoch": self.service_epoch}

    def revoke_desktop_scope(self):
        """Revoke the grant and discard idle previews that depend on it."""
        with self._state:
            self.agent.tools.desktop.invalidate()
            pending = self.agent.pending_confirmation
            if (self._active is None and pending and pending["action"] == "registry"
                    and any(call["tool"] in DESKTOP_TOOLS for call in pending["params"]["calls"])):
                self.agent.pending_confirmation = None
                self.approval_id = None
                if self._last_task is not None:
                    self._last_task = {**self._last_task, "preview_discarded": True}
            if (self._revision is not None
                    and any(call["tool"] in DESKTOP_TOOLS for call in self._revision["draft"]["calls"])):
                self._revision = None
            self.task_changed()

    def stop_for_shutdown(self):
        with self._state:
            self._closing = True
            self.suggestions.invalidate()
            self.task_changed()
            job = self._active
            if job is not None and job.control("interrupt"):
                self.agent.tools.desktop.invalidate()
                self.agent.interrupt_flag = True

    def active_job(self):
        with self._state:
            return self._active.ident if self._active else None

    def task_status(self):
        with self._state:
            job = self._active
            if self._revision is not None and time.monotonic() >= self._revision["expires"]:
                self._revision = None
            if (job is None and self.approval_id is not None
                    and time.monotonic() >= self.approval_deadline):
                self.approval_id = None
                self.agent.pending_confirmation = None
                if self._last_task is not None:
                    self._last_task = {**self._last_task, "preview_expired": True}
                self.task_changed()
            with job.condition if job else self._events:
                status = {"busy": job is not None,
                    "request_id": job.ident if job else None,
                    "generation": self._generation,
                    "service_epoch": self.service_epoch,
                    "conversation_generation": self._conversation_generation,
                    "task_state": job.state if job else "idle",
                    "pause_generation": job.pause_generation if job else None,
                    "voice_id": job.voice_id if job else None,
                    "revision_pending": job.revision_pending if job else False,
                    "interruptible": job.interruptible if job else False,
                    "progress": job.view_progress() if job else None,
                    "action_title": job.action_title if job else None,
                    "dialogue_busy": self._dialogue is not None,
                    "has_revision": self._revision is not None,
                    "has_preview": job is None and (
                        self.approval_id is not None or
                        (self.agent is not None and
                         self.agent.pending_confirmation is not None)),
                    "last_task": self._last_task}
            state = status["task_state"]
            if not job and self._last_task:
                state = "review" if status["has_preview"] else self._last_task["task_state"]
                if self._last_task.get("preview_discarded"):
                    state = "discarded"
                elif self._last_task.get("preview_expired"):
                    state = "expired"
            status["display"] = {
                "state": state,
                "action": status["action_title"] if job else (
                    self._last_task["action_title"] if self._last_task else "Local request"),
                "title": {"running": "Task active", "pausing": "Pause requested",
                          "paused": "Paused", "stopping": "Stop in progress",
                          "review": "Approval required", "stopped": "Stopped",
                          "discarded": "Preview canceled", "expired": "Preview expired",
                          "completed": "Request complete", "failed": "Request failed",
                          "idle": "Ready"}[state],
                "can_pause": bool(job and job.interruptible and state == "running"),
                "can_resume": bool(job and job.interruptible and state == "paused"
                                   and not status["revision_pending"] and not status["dialogue_busy"]),
                "can_stop": bool(job and job.interruptible or status["has_preview"]),
            }
            return status
