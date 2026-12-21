"""Windows Service wrapper for EmberOS-Windows using pywin32."""

import json
import logging
import logging.handlers
import os
import sys
import threading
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

    def _exclusive(self, handler, ident=None):
        token = self.server.start_job(ident)
        if token is None:
            self._send_json(409, {"error": "A task is active."})
            return
        try:
            handler()
        finally:
            self.server.finish_job(token)

    def log_message(self, format, *args):
        logger.debug("API: %s", format % args)

    def do_POST(self):
        if self.path == "/query":
            self._handle_query()
        elif self.path == "/restart":
            self._exclusive(self._handle_restart)
        elif self.path == "/status":
            self._handle_status()
        elif self.path == "/control":
            self._handle_control()
        else:
            self._send_json(404, {"error": "Not found"})

    def do_GET(self):
        if self.path == "/status":
            self._handle_status()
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
            ident = data.get("request_id")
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
        try:
            user_input = data.get("input", "")
            attached_files = data.get("attached_files", [])

            if not user_input and not attached_files:
                self._send_json(400, {"error": "Missing 'input' field"})
                return

            if self.agent:
                if attached_files:
                    from use_cases.file_analysis import analyze_attached_files
                    file_content = analyze_attached_files(
                        attached_files,
                        user_input or "Analyze the attached files",
                        llm_client=None,  # raw content; agent LLM handles the analysis
                    )
                    if len(file_content) > 4000:
                        file_content = file_content[:4000] + "\n[... truncated]"
                    combined = (
                        f"{user_input}\n\n[Attached file(s)]\n{file_content}"
                        if user_input else
                        f"[Attached file(s)]\n{file_content}"
                    )
                    response = "Stopped." if self.agent.interrupt_flag else self.agent.run_once(combined)
                else:
                    response = self.agent.run_once(user_input)
                self._send_json(200, {"response": response,
                                      "pending_confirmation": bool(self.agent.pending_confirmation and not self.agent.interrupt_flag)})
            else:
                self._send_json(503, {"error": "Agent not initialized"})
        except Exception as e:
            logger.exception("Query handler error")
            self._send_json(500, {"error": str(e)})

    def _handle_restart(self):
        try:
            if self.agent:
                self.agent.bitnet.restart_server()
                self._send_json(200, {"status": "restarted"})
            else:
                self._send_json(503, {"error": "Agent not initialized"})
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _handle_status(self):
        try:
            active = self.server.active_job()
            status = {
                "busy": active is not None,
                "service": "running",
                "runtime_server": self.agent.bitnet.get_server_status() if self.agent else "unknown",
                "gpu_mode": self.agent.config.gpu_mode if self.agent else "unknown",
                "model": "local",
                "memory_entries": self.agent.conv_store.get_session_count(self.agent.session_id) if self.agent else 0,
                "server_port": self.agent.bitnet.server_port if self.agent else 0,
                "has_snapshots": self.agent.snapshot_mgr.available() if self.agent else False,
            }
            self._send_json(200, status)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _handle_control(self):
        data = self._read_request()
        if data is None:
            return
        if data.get("action") == "interrupt":
            if self.server.interrupt(data.get("request_id")):
                self._send_json(200, {"status": "Stop requested."})
            else:
                self._send_json(409, {"error": "No matching task."})
        elif data.get("action") == "rollback":
            self._exclusive(self._preview_undo)
        else:
            self._send_json(400, {"error": "Unknown control."})

    def _preview_undo(self):
        result = self.agent.run_once("undo")
        self._send_json(200, {"status": "confirmation required", "detail": result})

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
        httpd.interrupt()
        httpd.server_close()
        agent.stop()


# ── Windows Service implementation ──────────────────────────────

try:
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
                self._httpd.interrupt()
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
                    self._httpd.interrupt()
                    self._httpd.server_close()
                if self._agent:
                    self._agent.stop()
                logger.info("Service stopped")

    _HAS_WIN32 = True
except ImportError:
    _HAS_WIN32 = False


if __name__ == "__main__":
    if _HAS_WIN32 and len(sys.argv) > 1 and sys.argv[1] in ("install", "remove", "start", "stop", "restart", "update"):
        win32serviceutil.HandleCommandLine(EmberOSService)
    else:
        # Run standalone
        run_standalone()
