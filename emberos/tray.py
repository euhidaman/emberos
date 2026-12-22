"""System tray icon and mini-GUI for EmberOS-Windows."""

import logging
import os
import threading
from pathlib import Path
import requests
from emberos.local_access import api_base, api_get, api_post, api_language
from emberos.platform_runtime import runtime_python, background_process_flags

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


def _open_chat_dialog():
    """Launch the full EmberOS GUI window as a subprocess."""
    import subprocess
    # Tk may be available in the Windows venv even if the embedded runtime lacks it.
    tk_python = ROOT_DIR / "env" / "venv" / "Scripts" / "python.exe"
    py = str(tk_python if os.name == "nt" and tk_python.is_file() else runtime_python(ROOT_DIR))
    try:
        subprocess.Popen(
            [py, "-m", "emberos.gui"],
            cwd=str(ROOT_DIR),
            creationflags=background_process_flags(),
        )
    except Exception as e:
        logger.error("Failed to launch GUI: %s", e)


def _show_status_dialog():
    """Show a Tkinter status dialog."""
    import tkinter as tk
    from tkinter import messagebox

    status = _get_status()
    lines = [f"{k}: {v}" for k, v in status.items()]
    msg = "\n".join(lines)
    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo("EmberOS Status", msg)
    root.destroy()


def _open_logs():
    """Open the log file."""
    log_path = ROOT_DIR / "logs" / "emberos.log"
    if log_path.exists():
        os.startfile(str(log_path))
    else:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showwarning("EmberOS", "Log file not found yet.")
        root.destroy()


def _create_icon_image():
    """Create or load the tray icon image."""
    from PIL import Image
    ico_path = ROOT_DIR / "assets" / "icon.ico"
    if ico_path.exists():
        try:
            return Image.open(str(ico_path))
        except Exception:
            pass
    # Generate a simple icon programmatically
    img = Image.new("RGB", (64, 64), color=(200, 80, 30))
    # Draw a simple "E" shape using pixels
    from PIL import ImageDraw
    draw = ImageDraw.Draw(img)
    draw.rectangle([12, 12, 52, 52], fill=(255, 120, 40))
    draw.rectangle([20, 20, 44, 24], fill=(255, 255, 255))
    draw.rectangle([20, 30, 40, 34], fill=(255, 255, 255))
    draw.rectangle([20, 40, 44, 44], fill=(255, 255, 255))
    draw.rectangle([20, 20, 24, 44], fill=(255, 255, 255))
    return img


def run_tray():
    """Run the system tray icon."""
    import pystray
    from pystray import MenuItem, Icon

    icon_image = _create_icon_image()

    menu = pystray.Menu(
        MenuItem("Open Chat", lambda: threading.Thread(target=_open_chat_dialog, daemon=True).start()),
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
