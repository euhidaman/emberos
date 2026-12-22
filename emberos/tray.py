"""EmberOS tray and menu access."""

import logging
import os
import threading
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
from pathlib import Path
import requests
from emberos.local_access import api_base, api_get, api_post, api_language
from emberos.platform_runtime import runtime_python, background_process_flags
from emberos.desktop_control import flame_icon
from emberos.voice import LocalTaskClient

logger = logging.getLogger("emberos.tray")
ROOT_DIR = Path(__file__).resolve().parent.parent


def _load_api_base() -> str:
    return api_base()


def _query_agent(text: str) -> str:
    """Send a query to the agent service via HTTP."""
    base = _load_api_base()
    try:
        resp = api_language(base, text, timeout=120)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("pending_confirmation") or data.get("revision_id"):
                return data.get("response", "") + "\nUse the desktop or CLI to request a fresh review."
            return data.get("response", "(no response)")
        return f"[Error {resp.status_code}]: {resp.text}"
    except requests.ConnectionError:
        return "[Error] Cannot connect to EmberOS service. Is it running?"
    except Exception as e:
        return f"[Error] {e}"


def _get_status() -> dict:
    """Get service status."""
    base = _load_api_base()
    try:
        resp = api_get(f"{base}/status", timeout=10)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return {"service": "unreachable"}


def _restart_agent() -> str:
    """Ask the service to restart."""
    base = _load_api_base()
    try:
        resp = api_post(f"{base}/restart", timeout=30)
        if resp.status_code == 200:
            return "Agent restarted successfully"
        return f"Restart failed: {resp.text}"
    except Exception as e:
        return f"Restart failed: {e}"


def _open_chat_dialog(compact=False):
    """Open a viewer of the shared job. Use WPF when installed on Windows."""
    chat = ROOT_DIR / "build" / "desktop" / "EmberOS-Chat.exe"
    tk_python = ROOT_DIR / "env" / "venv" / "Scripts" / "python.exe"
    if os.name == "nt" and chat.is_file():
        command = [str(chat), str(urlsplit(_load_api_base()).port)]
    else:
        py = str(tk_python if os.name == "nt" and tk_python.is_file() else runtime_python(ROOT_DIR))
        command = [py, "-B", "-m", "emberos.gui"]
    if compact:
        command.append("--compact")
    try:
        subprocess.Popen(command, cwd=str(ROOT_DIR), creationflags=background_process_flags())
    except OSError as exc:
        logger.error("Failed to launch GUI: %s", exc)


def _stop_task():
    try:
        client = LocalTaskClient(urlsplit(_load_api_base()).port)
        task = client.status()
        if task["busy"]:
            accepted = client.control("interrupt",task,None)
        elif task["has_preview"]:
            accepted = client.control("discard_preview",task["last_task"],None)
        else:
            return
        if not accepted:
            logger.warning("The service did not confirm Stop.")
    except (OSError, ValueError, RuntimeError):
        logger.warning("The local service is unavailable.")


def _show_status_dialog():
    """Open the status panel in the native desktop process."""
    _open_chat_dialog()


def _open_logs():
    log_path = ROOT_DIR / "logs" / "emberos.log"
    if not log_path.is_file():
        logger.warning("Log file not found.")
        return
    if os.name == "nt":
        os.startfile(str(log_path))
        return
    opener = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
    if opener:
        subprocess.Popen([opener,str(log_path)], cwd=ROOT_DIR)
    else:
        logger.warning("The desktop file opener is unavailable.")


def _create_icon_image():
    return flame_icon()


def run_tray():
    """Run the system tray icon."""
    try:
        import pystray
        from pystray import MenuItem, Icon
        icon_image = _create_icon_image()
    except (ImportError,OSError):
        raise SystemExit("The tray is unavailable. Use the EmberOS desktop menu.")

    menu = pystray.Menu(
        MenuItem("Open EmberOS", lambda: threading.Thread(target=_open_chat_dialog, daemon=True).start()),
        MenuItem("Task control", lambda: threading.Thread(target=_open_chat_dialog, args=(True,), daemon=True).start()),
        MenuItem("Stop task", lambda: threading.Thread(target=_stop_task, daemon=True).start()),
        MenuItem("Show Status", lambda: threading.Thread(target=_show_status_dialog, daemon=True).start()),
        MenuItem("Open Logs", lambda: _open_logs()),
        MenuItem("Restart Agent", lambda: _restart_agent()),
        pystray.Menu.SEPARATOR,
        MenuItem("Exit", lambda icon, item: icon.stop()),
    )

    icon = Icon("EmberOS", icon_image, "EmberOS Agent", menu)
    logger.info("System tray icon starting")
    icon.run()


if __name__ == "__main__":
    run_tray()
