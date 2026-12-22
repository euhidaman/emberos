"""Serialize jobs and control them at cooperative checkpoints."""
import threading
import socket
import time
from emberos.local_access import LocalAccess
from http.server import ThreadingHTTPServer
from uuid import uuid4


class Job:
    def __init__(self, ident, generation, interruptible):
        self.ident = ident
        self.generation = generation
        self.interruptible = interruptible
        self.cancelled = threading.Event()
        self.condition = threading.Condition()
        self.state = "running"
        self.voice_id = None
        self.voice_ids = set()
        self.pause_generation = 0

    def checkpoint(self, timeout=None):
        """Wait at a pause boundary. Return True if Stop was requested."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.condition:
            while self.state in ("pausing", "paused"):
                self.state = "paused"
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
            elif action == "resume" and voice_id is None and self.state in ("running", "pausing", "paused"):
                self.state = "running"
                self.voice_id = None
            else:
                return False
            self.condition.notify_all()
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
        self._used_ids = set()
        self.approval_id = None
        self.approval_deadline = 0
        self._last_task = None
        self._closing = False
        if address[0] not in ("127.0.0.1", "localhost"):
            raise ValueError("The local API requires the IPv4 loopback address.")
        self.access = None
        super().__init__(("127.0.0.1", address[1]), handler)
        try:
            self.access = LocalAccess(self.server_port)
        except BaseException:
            super().server_close()
            raise

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self):
        if self.access is not None:
            self.access.close()
            self.access = None
        super().server_close()

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(15)
        return conn, addr

    def start_job(self, ident=None, *, interruptible=True, expected_generation=None, preview=None):
        with self._state:
            ident = ident or uuid4().hex
            if self._closing or self._active is not None or ident in self._used_ids:
                return None
            if expected_generation is not None and expected_generation != self._generation:
                return None
            if preview is not None:
                pending = self.agent.pending_confirmation
                if (not pending or self.approval_id != preview["approval_id"]
                        or time.monotonic() >= self.approval_deadline
                        or pending["identity"][1:] != (preview["preview_request_id"], preview["preview_generation"])):
                    return None
            self._generation += 1
            self._used_ids.add(ident)
            job = Job(ident, self._generation, interruptible)
            self._active = job
            self.agent.interrupt_flag = False
            self.agent.job_token = job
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
                    detail = "detail" in data
                    data = {"response": response, "pending_confirmation": False}
                    if detail:
                        data.update(detail=response, status="stopped")
                else:
                    pending = self.agent.pending_confirmation if self.agent else None
                    if (pending and "needle_guard" in pending
                            and pending["needle_guard"]["pause_generation"] != job.pause_generation):
                        self.agent.pending_confirmation = None
                        self.approval_id = None
                        data = {"response": "The interrupted Needle proposal expired. Submit a new request.",
                                "pending_confirmation": False}
                    job.state = "completed" if code < 400 else "failed"
                data.update(request_id=job.ident, generation=job.generation,
                            task_state=job.state)
                self.agent.interrupt_flag = False
                self.agent.job_token = None
                self._last_task = {"request_id": job.ident, "generation": job.generation,
                                   "task_state": job.state}
                self._active = None
                return code, data

    def control(self, action, ident, generation, voice_id=None):
        with self._state:
            if not ident or type(generation) is not int:
                return False
            job = self._active
            if action == "discard_preview":
                if (job is not None or self._last_task is None
                        or self._last_task["request_id"] != ident
                        or self._last_task["generation"] != generation):
                    return False
                self.agent.pending_confirmation = None

                self.approval_id = None
                return True
            if (job is None or ident != job.ident or generation != job.generation
                    or not job.control(action, voice_id)):
                return False
            self.agent.interrupt_flag = job.cancelled.is_set()
            return True

    def stop_for_shutdown(self):
        with self._state:
            self._closing = True
            job = self._active
            if job is not None and job.control("interrupt"):
                self.agent.interrupt_flag = True

    def active_job(self):
        with self._state:
            return self._active.ident if self._active else None

    def task_status(self):
        with self._state:
            job = self._active
            if (job is None and self.approval_id is not None
                    and time.monotonic() >= self.approval_deadline):
                self.approval_id = None
                self.agent.pending_confirmation = None
            return {"busy": job is not None,
                    "request_id": job.ident if job else None,
                    "generation": self._generation,
                    "task_state": job.state if job else "idle",
                    "has_preview": job is None and (
                        self.approval_id is not None or
                        (self.agent is not None and
                         self.agent.pending_confirmation is not None)),
                    "last_task": self._last_task}
