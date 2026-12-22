"""Windows Service wrapper for EmberOS-Windows using pywin32."""

import json
import logging
import logging.handlers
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
                   expected_generation=None, preview=None):
        job = self.server.start_job(ident, interruptible=interruptible,
                                    expected_generation=expected_generation, preview=preview)
        if job is None:
            self._send_json(409, {"error": "A task is active, the preview expired, or the task identity changed."})
            return
        try:
            code, data = handler()
        except Exception:
            logger.exception("Task failed")
            self.agent.pending_confirmation = None

            self.server.approval_id = None
            code, data = 500, {"error": "Task failed."}
        code, data = self.server.finish_job(job, code, data)
        self._send_json(code, data)

    def log_message(self, format, *args):
        logger.debug("API: %s", format % args)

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
        elif self.path == "/approval":
            self._handle_approval()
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
            for key in ("request_id", "approval_id", "preview_request_id"):
                ident = data.get(key)
                if ident is not None and (not isinstance(ident, str) or not 1 <= len(ident) <= 80):
                    raise ValueError()
            return data
        except (ValueError, RecursionError):
            self._send_json(400, {"error": "Invalid request."})
            return None

    def _handle_query(self):
        data = self._read_request()
        if data is None:
            return
        if set(data) - {"input", "attached_files", "request_id", "expected_generation"}:
            self._send_json(400, {"error": "Unknown query field."})
            return
        generation = data.get("expected_generation")
        if generation is not None and (type(generation) is not int or generation < 0):
            self._send_json(400, {"error": "Invalid task generation."})
            return
        self._exclusive(lambda: self._query(data), data.get("request_id"),
                        expected_generation=generation)

    def _query(self, data):
        user_input = data.get("input", "")
        attached_files = data.get("attached_files", [])
        if (not isinstance(user_input, str) or len(user_input) > 65536
                or not isinstance(attached_files, list) or len(attached_files) > 32
                or any(not isinstance(path, str) or not path or len(path) > 4096
                       for path in attached_files)):
            return 400, {"error": "Invalid input."}
        if not user_input.strip() and not attached_files:
            return 400, {"error": "Missing input."}
        if not self.agent:
            return 503, {"error": "Agent not initialized."}
        self._invalidate_preview()
        if self.agent.job_token.checkpoint():
            return 200, {"response": "Stopped.", "pending_confirmation": False}
        response = (self.agent.analyze_attachments(attached_files, user_input) if attached_files
                    else self.agent.run_once(user_input))
        return 200, self._result(response)

    def _invalidate_preview(self):
        self.server.approval_id = None
        self.agent.pending_confirmation = None


    def _handle_operations(self):
        data = self._read_request()
        if data is None:
            return
        if set(data) - {"steps", "request_id"} or "steps" not in data:
            self._send_json(400, {"error": "Invalid operation fields."})
            return
        self._exclusive(lambda: self._operations(data), data.get("request_id"))

    def _operations(self, data):
        self._invalidate_preview()
        return 200, self._result(self.agent.run_operations(data["steps"]))

    def _handle_approval(self):
        data = self._read_request()
        if data is None:
            return
        required = {"decision", "approval_id", "preview_request_id", "preview_generation"}
        if (set(data) - (required | {"request_id", "file_index"}) or not required <= set(data)
                or not data["approval_id"] or not data["preview_request_id"]
                or type(data["preview_generation"]) is not int or data["preview_generation"] < 1
                or data["decision"] not in ("approve", "cancel", "select")
                or (data["decision"] == "select") != ("file_index" in data)
                or ("file_index" in data and (type(data["file_index"]) is not int
                                             or data["file_index"] < 1))):
            self._send_json(400, {"error": "Invalid approval fields."})
            return
        self._exclusive(lambda: self._approval(data), data.get("request_id"), preview=data)

    def _approval(self, data):
        # start_job checked the token and identity under the task lock.
        self.server.approval_id = None
        identity = (LOCAL_PRINCIPAL, data["preview_request_id"], data["preview_generation"])
        response = self.agent.decide_preview(data["decision"], identity, data.get("file_index"))
        return 200, self._result(response)

    def _result(self, response):
        pending = self.agent.pending_confirmation
        result = {"response": response, "pending_confirmation": bool(pending)}
        if pending:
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
            self._send_json(200, status)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _handle_control(self):
        data = self._read_request()
        if data is None:
            return
        if set(data) - {"action", "request_id", "generation", "voice_id"}:
            self._send_json(400, {"error": "Unknown control field."})
            return
        action = data.get("action")
        if action in ("interrupt", "pause", "resume", "voice_pause",
                      "voice_keep", "discard_preview"):
            voice_id = data.get("voice_id")
            if ((voice_id is not None or action in ("voice_pause", "voice_keep"))
                    and (not isinstance(voice_id, str) or not 1 <= len(voice_id) <= 80)):
                self._send_json(400, {"error": "Invalid or missing voice ID."})
                return
            if self.server.control(action, data.get("request_id"), data.get("generation"),
                                   voice_id):
                status = {"interrupt": "Stop requested.", "pause": "Pause requested.",
                          "resume": "Resume requested.", "voice_pause": "Pause requested.",
                          "voice_keep": "Task remains paused.",
                          "discard_preview": "Preview canceled."}
                self._send_json(200, {"status": status[action]})
            else:
                self._send_json(409, {"error": "No matching task or invalid task state."})
        elif action == "rollback":
            if set(data) - {"action", "request_id"}:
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
