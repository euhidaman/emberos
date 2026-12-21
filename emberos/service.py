"""Windows Service wrapper for EmberOS-Windows using pywin32."""

import json
import logging
import logging.handlers
import re
import sys
import threading
from uuid import uuid4
from http.server import BaseHTTPRequestHandler
from emberos.request_control import AgentServer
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

    @property
    def agent(self):
        return self.server.agent

    def _exclusive(self, handler, ident=None, *, interruptible=True):
        job = self.server.start_job(ident, interruptible=interruptible)
        if job is None:
            self._send_json(409, {"error": "A task is active or the task ID was already used."})
            return
        try:
            code, data = handler()
        except Exception:
            logger.exception("Task failed")
            self.agent.pending_confirmation = None
            self.agent.pending_clarification = None
            self.server.approval_id = None
            code, data = 500, {"error": "Task failed."}
        code, data = self.server.finish_job(job, code, data)
        self._send_json(code, data)

    def log_message(self, format, *args):
        logger.debug("API: %s", format % args)

    def do_POST(self):
        if self.path == "/query":
            self._handle_query()
        elif self.path == "/restart":
            data = self._read_request() if self.headers.get("Content-Length", "0") != "0" else {}
            if data is not None:
                self._exclusive(self._handle_restart, data.get("request_id"), interruptible=False)
        elif self.path == "/status":
            self._handle_status()
        elif self.path == "/control":
            self._handle_control()
        else:
            self._send_json(404, {"error": "Not found"})

    def do_GET(self):
        if self.path == "/status":
            self._handle_status()
        elif self.path == "/task-status":
            self._send_json(200, self.server.task_status())
        elif self.path == "/health":
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "Not found"})

    def _read_request(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 1024 * 1024:
                raise ValueError()
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
            for key in ("request_id", "approval_id"):
                ident = data.get(key)
                if ident is not None and (not isinstance(ident, str) or not 1 <= len(ident) <= 80):
                    raise ValueError()
            return data
        except (ValueError, RecursionError):
            self._send_json(400, {"error": "Invalid request."})
            return None

    def _handle_query(self):
        data = self._read_request()
        if data is not None:
            self._exclusive(lambda: self._query(data), data.get("request_id"))

    def _query(self, data):
        from emberos.agent import _CONFIRM_YES, _CONFIRM_NO

        user_input = data.get("input", "")
        attached_files = data.get("attached_files", [])
        if not isinstance(user_input, str) or not isinstance(attached_files, list):
            return 400, {"error": "Invalid input."}
        if not user_input and not attached_files:
            return 400, {"error": "Missing input."}
        if not self.agent:
            return 503, {"error": "Agent not initialized"}

        # Text tokens also support CLI clients that run one command at a time.
        approval_id = data.get("approval_id")

        def is_decision(text):
            lower = text.lower().strip()
            return (lower in _CONFIRM_YES or lower in _CONFIRM_NO
                    or bool(re.fullmatch(r"undo file [0-9]+", lower)))

        match = re.fullmatch(r"(.+?) ([0-9a-f]{32})", user_input.strip())
        if match and is_decision(match[1]):
            if approval_id is not None and approval_id != match[2]:
                return 409, {"error": "Approval expired or missing. Request a new preview."}
            user_input, approval_id = match.groups()
        # A standalone file selection without a pending preview creates a new
        # preview. A selection from a pending preview requires its token.
        fresh_selection = (approval_id is None and self.server.approval_id is None
                           and re.fullmatch(r"undo file [0-9]+", user_input.strip(), re.I))
        if is_decision(user_input) and not fresh_selection:
            if (attached_files or not approval_id or approval_id != self.server.approval_id
                    or not self.agent.pending_confirmation):
                return 409, {"error": "Approval expired or missing. Request a new preview."}
        else:
            self.agent.pending_confirmation = None
        self.server.approval_id = None
        if self.agent.pending_confirmation:
            self.agent.pending_clarification = None

        if self.agent.job_token.checkpoint():
            return 200, {"response": "Stopped."}
        if attached_files:
            from use_cases.file_analysis import analyze_attached_files
            file_content = analyze_attached_files(
                attached_files, user_input or "Analyze the attached files", llm_client=None)
            if len(file_content) > 4000:
                file_content = file_content[:4000] + "\n[... truncated]"
            user_input = f"{user_input}\n\n[Attached file(s)]\n{file_content}"

        response = ("Stopped." if self.agent.job_token.checkpoint()
                    else self.agent.run_once(user_input))
        pending = bool(self.agent.pending_confirmation)
        result = {"response": response, "pending_confirmation": pending}
        if pending:
            self.server.approval_id = uuid4().hex
            result["approval_id"] = self.server.approval_id
            if "approval_id" not in data:
                result["response"] += (f"\nTo approve, enter yes {self.server.approval_id}"
                                       f"\nTo cancel, enter no {self.server.approval_id}")
                if self.agent.pending_confirmation.get("action") == "undo_last":
                    result["response"] += f"\nTo select a file, enter undo file N {self.server.approval_id}"
        return 200, result

    def _handle_restart(self):
        if not self.agent:
            return 503, {"error": "Agent not initialized"}
        self.agent.pending_confirmation = None
        self.agent.pending_clarification = None
        self.server.approval_id = None
        if not self.agent.bitnet.restart_server():
            return 503, {"error": "Runtime restart failed."}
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
            self._send_json(200, status)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _handle_control(self):
        data = self._read_request()
        if data is None:
            return
        action = data.get("action")
        if action in ("interrupt", "pause", "resume", "voice_pause", "voice_release",
                      "voice_keep", "discard_preview"):
            voice_id = data.get("voice_id")
            if ((voice_id is not None or action in ("voice_pause", "voice_release", "voice_keep"))
                    and (not isinstance(voice_id, str) or not 1 <= len(voice_id) <= 80)):
                self._send_json(400, {"error": "Invalid or missing voice ID."})
                return
            if self.server.control(action, data.get("request_id"), data.get("generation"),
                                   voice_id):
                status = {"interrupt": "Stop requested.", "pause": "Pause requested.",
                          "resume": "Resume requested.", "voice_pause": "Pause requested.",
                          "voice_release": "Voice pause released.",
                          "voice_keep": "Task remains paused.",
                          "discard_preview": "Preview canceled."}
                self._send_json(200, {"status": status[action]})
            else:
                self._send_json(409, {"error": "No matching task or invalid task state."})
        elif action == "rollback":
            self._exclusive(self._preview_undo, data.get("request_id"))
        else:
            self._send_json(400, {"error": "Unknown control."})

    def _preview_undo(self):
        code, result = self._query({"input": "undo"})
        result["detail"] = result.get("response", "")
        result["status"] = "confirmation required" if result.get("pending_confirmation") else "completed"
        return code, result

    def _send_json(self, code: int, data: dict):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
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
                logger.exception("Service fatal error")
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
        # Run standalone
        run_standalone()
