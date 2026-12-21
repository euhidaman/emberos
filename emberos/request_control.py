"""Serialize desktop work. Allow a separate request to stop the active job."""
import threading
from http.server import ThreadingHTTPServer
from uuid import uuid4


class AgentServer(ThreadingHTTPServer):
    # A file transaction must finish before the interpreter can exit.
    daemon_threads = False

    def __init__(self, address, handler, agent):
        self.agent = agent
        self._state = threading.Lock()
        self._active = None
        super().__init__(address, handler)

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(15)
        return conn, addr

    def start_job(self, ident=None):
        with self._state:
            if self._active is not None:
                return None
            self._active = ident or uuid4().hex
            self.agent.interrupt_flag = False
            return self._active

    def finish_job(self, ident):
        with self._state:
            if self._active == ident:
                if self.agent.interrupt_flag:
                    self.agent.pending_confirmation = None
                self.agent.interrupt_flag = False
                self._active = None

    def interrupt(self, ident=None):
        with self._state:
            if self._active is None or (ident is not None and ident != self._active):
                return False
            self.agent.interrupt_flag = True
            return True

    def active_job(self):
        with self._state:
            return self._active
