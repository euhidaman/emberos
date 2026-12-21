"""Serialize jobs and control them at cooperative checkpoints."""
import threading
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

    def checkpoint(self):
        """Wait at a pause boundary. Return True if Stop was requested."""
        with self.condition:
            while self.state in ("pausing", "paused"):
                self.state = "paused"
                self.condition.notify_all()
                self.condition.wait()
            return self.cancelled.is_set()

    def control(self, action):
        with self.condition:
            if not self.interruptible:
                return False
            if action == "interrupt":
                self.cancelled.set()
                self.state = "stopping"
            elif action == "pause" and self.state in ("running", "pausing", "paused"):
                if self.state == "running":
                    self.state = "pausing"
            elif action == "resume" and self.state in ("running", "pausing", "paused"):
                self.state = "running"
            else:
                return False
            self.condition.notify_all()
            return True


class AgentServer(ThreadingHTTPServer):
    # A file transaction must finish before the interpreter can exit.
    daemon_threads = False

    def __init__(self, address, handler, agent):
        self.agent = agent
        self._state = threading.Lock()
        self._active = None
        self._generation = 0
        self._used_ids = set()
        self.approval_id = None
        self._last_task = None
        self._closing = False
        super().__init__(address, handler)

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(15)
        return conn, addr

    def start_job(self, ident=None, *, interruptible=True):
        with self._state:
            ident = ident or uuid4().hex
            if self._closing or self._active is not None or ident in self._used_ids:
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
                    self.agent.pending_clarification = None
                    self.approval_id = None
                    code = 200
                    response = "Stopped. An action that started before Stop may have completed."
                    detail = "detail" in data
                    data = {"response": response, "pending_confirmation": False}
                    if detail:
                        data.update(detail=response, status="stopped")
                else:
                    job.state = "completed" if code < 400 else "failed"
                data.update(request_id=job.ident, generation=job.generation,
                            task_state=job.state)
                self.agent.interrupt_flag = False
                self.agent.job_token = None
                self._last_task = {"request_id": job.ident, "generation": job.generation,
                                   "task_state": job.state}
                self._active = None
                return code, data

    def control(self, action, ident):
        with self._state:
            job = self._active
            if job is None or ident != job.ident or not job.control(action):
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
            return {"busy": job is not None,
                    "request_id": job.ident if job else None,
                    "generation": self._generation,
                    "task_state": job.state if job else "idle",
                    "last_task": self._last_task}
