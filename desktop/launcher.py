"""Per-user Windows launcher for the local EmberOS API and WPF client."""
import ctypes
import contextlib
import http.client
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from urllib.parse import urlsplit
from emberos.local_access import api_base, verify_connection
from emberos.platform_runtime import installed_windows_python
READY, FREE, BUSY = "ready", "free", "occupied"
CONNECT_TIMEOUT = 6
REQUEST_TIMEOUT = 3
TIMEOUT = 240  # Allow slow installation storage and service startup.
WAIT_OBJECT_0 = 0
WAIT_ABANDONED = 0x80
WAIT_TIMEOUT = 0x102


def embedded_python(root=ROOT):
    """Return the legacy embedded Python path."""
    return Path(root) / "env" / "python-embed" / "python.exe"


def backend_command(root=ROOT, *, python=None):
    """Build the backend command with the installed interpreter."""
    python = python or installed_windows_python(root) or embedded_python(root)
    return [str(python), "-u", "-m", "emberos.service"]


def has_listener(port):
    """Check whether any local TCP listener owns the API port."""
    try:
        import psutil
        for connection in psutil.net_connections(kind="tcp"):
            if (connection.status == psutil.CONN_LISTEN and connection.laddr
                    and connection.laddr.port == port):
                return True
        return False
    except Exception as exc:
        # If we cannot inspect the port, do not risk starting a second backend.
        logging.warning("Could not inspect listener on port %d: %s", port, exc)
        return True


def ready_status(data):
    return (isinstance(data, dict) and data.get("service") == "running"
            and data.get("model") == "local" and data.get("server_port")
            and "runtime_server" in data and "has_snapshots" in data)


def api_state(port, listener=has_listener):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=CONNECT_TIMEOUT)
    try:
        try:
            conn.connect()
        except ConnectionRefusedError:
            logging.info("First probe of port %d: free (connection refused)", port)
            return FREE
        except OSError as exc:
            # WSAECONNREFUSED is the Windows equivalent of ConnectionRefusedError.
            if getattr(exc, "winerror", None) == 10061:
                logging.info("First probe of port %d: free (WSAECONNREFUSED)", port)
                return FREE
            listening = listener(port)
            state = BUSY if listening else FREE
            logging.info("Connect probe for port %d raised %r, listener=%s, state=%s",
                         port, exc, listening, state)
            return state

        if conn.sock is not None:
            conn.sock.settimeout(REQUEST_TIMEOUT)
        conn.request("GET", "/status", headers=verify_connection(conn, port))
        response = conn.getresponse()
        if response.status != 200:
            logging.info("API probe on port %d returned HTTP %d", port, response.status)
            return BUSY
        data = json.loads(response.read(32768))
        return READY if ready_status(data) else BUSY
    except (OSError, ValueError, http.client.HTTPException) as exc:
        listening = listener(port)
        state = BUSY if listening else FREE
        logging.info("API probe on port %d failed with %r, listener=%s, state=%s",
                     port, exc, listening, state)
        return state
    finally:
        conn.close()


def other_backend():
    import psutil
    try:
        service = psutil.win_service_get("EmberOSAgent")
        if service.status().casefold() != "stopped":
            return True
    except psutil.NoSuchProcess:
        pass
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() not in ("python.exe", "pythonw.exe"):
            continue
        try:
            args = proc.cmdline()
            if any(args[i:i+2] == ["-m", "emberos.service"] for i in range(len(args)-1)):
                return True
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            # A Python process owned by another user is not identifiable here.
            # Fail closed when it could be the same installed interpreter.
            try:
                if Path(proc.exe()) != Path(sys.executable):
                    continue
            except psutil.NoSuchProcess:
                continue
            raise RuntimeError("Cannot identify a running Python process. Start the backend normally, then reopen EmberOS.")
    return False


def ensure_api(port, probe, existing, spawn, now=time.monotonic, sleep=time.sleep):
    state = probe(port)
    logging.info("First probe of port %d: %s", port, state)
    if state == READY:
        logging.info("Reusing ready agent API on %d", port)
        return
    running = existing()
    if state == BUSY and not running:
        raise RuntimeError("Port %d is occupied or unresponsive. No process was stopped. Check the configured agent API port." % port)
    child = None
    if not running:
        # Check again after process enumeration. Do not start a second listener.
        state = probe(port)
        if state == READY:
            return
        if state != FREE:
            raise RuntimeError("API port became busy. No backend started.")
        child = spawn()
        logging.info("Started hidden backend PID %d. It stays running after the chat closes.", child.pid)
    else:
        logging.info("Waiting for an existing backend or Windows service")
    end = now() + TIMEOUT
    while now() < end:
        if child is not None and child.poll() is not None:
            raise RuntimeError("Backend exited before readiness (exit %d). See backend-startup.log and the project logs." % child.returncode)
        if probe(port) == READY:
            return
        sleep(1)
    raise RuntimeError("Agent API on port %d did not become ready in %d seconds. Check backend-startup.log and logs/emberos.log. No process was killed." % (port, TIMEOUT))


@contextlib.contextmanager
def _mutex_scope(port):
    """Hold a named Windows mutex using ctypes, without pywin32."""
    if os.name != "nt":
        raise OSError("The EmberOS desktop launcher is available on Windows only.")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
    kernel32.ReleaseMutex.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    name = "Global\\EmberOS-Desktop-API-%d" % port
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    acquired = False
    try:
        result = kernel32.WaitForSingleObject(handle, 0)
        if result == WAIT_TIMEOUT:
            yield False
            return
        if result not in (WAIT_OBJECT_0, WAIT_ABANDONED):
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = True
        yield True
    finally:
        if acquired:
            kernel32.ReleaseMutex(handle)
        kernel32.CloseHandle(handle)


def run(tray=False, *, client_only=False):
    if os.name != "nt":
        raise OSError("The WPF launcher requires Windows. Use the portable desktop.")
    logs = Path(os.environ["LOCALAPPDATA"]) / "EmberOS" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=logs / "launcher.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.info("Launcher starting with interpreter %s", sys.executable)

    command = backend_command(python=Path(sys.executable) if tray else None)
    python = Path(command[0])
    if not python.is_file():
        raise FileNotFoundError("Local Python is missing. Run scripts\\windows\\setup.ps1 from the EmberOS folder.")
    if os.path.normcase(str(Path(sys.executable).resolve())) != os.path.normcase(str(python.resolve())):
        raise RuntimeError("The launcher must use the installed Python interpreter. "
                           "Current interpreter: %s" % sys.executable)

    chat = ROOT / "build" / "desktop" / "EmberOS-Chat.exe"
    if not tray and not chat.is_file():
        raise FileNotFoundError("WPF client missing. Run desktop\\install-shortcuts.cmd again.")
    port = urlsplit(api_base()).port
    if client_only:
        subprocess.Popen([str(chat), str(port)], cwd=ROOT)
        return 0

    if tray and api_state(port) == READY:
        subprocess.Popen([str(python), "-m", "emberos.tray"], cwd=ROOT,
                         creationflags=subprocess.CREATE_NO_WINDOW)
        return 0

    with _mutex_scope(port) as acquired:
        if not acquired:
            logging.info("EmberOS is already opening or open")
            return 2

        def spawn():
            logging.info("Starting backend with interpreter %s", command[0])
            with (logs / "backend-startup.log").open("ab") as out:
                return subprocess.Popen(command, cwd=ROOT,
                                        stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                        creationflags=subprocess.CREATE_NO_WINDOW)

        ensure_api(port, api_state, other_backend, spawn)
        if tray:
            subprocess.Popen([str(python), "-m", "emberos.tray"], cwd=ROOT,
                             creationflags=subprocess.CREATE_NO_WINDOW)
            return 0
        logging.info("API ready. Opening WPF.")
        result = subprocess.run([str(chat), str(port)], cwd=ROOT)
        if result.returncode:
            raise RuntimeError("WPF exited with code %d." % result.returncode)
        logging.info("Chat closed. The backend remains available.")
        return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Open the local Windows desktop or tray.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--tray", action="store_true")
    mode.add_argument("--client-only", action="store_true",
                      help="Open WPF with the configured API port.")
    args = parser.parse_args()
    try:
        sys.exit(run(tray=args.tray, client_only=args.client_only))
    except Exception as exc:
        logging.exception("Launcher failed")
        print(str(exc), file=sys.stderr)
        sys.exit(1)
