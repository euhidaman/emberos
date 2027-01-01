"""System query functions for EmberOS-Windows."""

import ctypes
import logging
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone

try:
    import psutil
except ImportError:
    psutil = None

logger = logging.getLogger("emberos.use_cases.system_queries")


def get_disk_usage() -> str:
    lines = ["Drive    Size   Used   Free   Use%"]
    lines.append("-" * 42)
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except PermissionError:
            continue
        total = usage.total / (1024 ** 3)
        used = usage.used / (1024 ** 3)
        free = usage.free / (1024 ** 3)

        def _fmt(gb):
            if gb >= 1000:
                return f"{gb / 1024:.1f}T"
            return f"{gb:.0f}G"

        drive = part.mountpoint
        lines.append(f"{drive:<9}{_fmt(total):>5}  {_fmt(used):>5}  {_fmt(free):>5}   {usage.percent:.0f}%")
    return "\n".join(lines)


def get_ram_status() -> str:
    if psutil is not None:
        memory = psutil.virtual_memory()
        total, available = memory.total, memory.available
    elif sys.platform.startswith("linux"):
        values = {}
        with open("/proc/meminfo", encoding="ascii") as stream:
            for line in stream:
                key, _, value = line.partition(":")
                if key in {"MemTotal", "MemAvailable"}:
                    values[key] = int(value.split()[0]) * 1024
        if set(values) != {"MemTotal", "MemAvailable"}:
            raise OSError("RAM status is unavailable.")
        total, available = values["MemTotal"], values["MemAvailable"]
    else:
        raise ImportError("RAM status requires the local psutil package.")
    gib = 1024 ** 3
    return f"RAM: {total / gib:.2f} GiB total, {available / gib:.2f} GiB available."


def get_running_processes(filter_name: str = None) -> str:
    procs = []
    for p in psutil.process_iter(["name", "pid", "cpu_percent", "memory_percent"]):
        try:
            info = p.info
            if filter_name and filter_name.lower() not in (info["name"] or "").lower():
                continue
            procs.append(info)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    procs.sort(key=lambda x: x.get("cpu_percent") or 0, reverse=True)
    procs = procs[:15]

    lines = [f"{'PID':<8} {'Name':<30} {'CPU%':<8} {'RAM%':<8}"]
    lines.append("-" * 54)
    for p in procs:
        lines.append(
            f"{p['pid']:<8} {(p['name'] or '?'):<30} "
            f"{(p['cpu_percent'] or 0):<8.1f} {(p['memory_percent'] or 0):<8.1f}"
        )
    return "\n".join(lines)


def get_system_uptime() -> str:
    if psutil is not None:
        boot = datetime.fromtimestamp(psutil.boot_time(), tz=timezone.utc)
        seconds = int((datetime.now(timezone.utc) - boot).total_seconds())
    elif sys.platform.startswith("linux"):
        with open("/proc/uptime", encoding="ascii") as stream:
            seconds = int(float(stream.read().split()[0]))
    else:
        raise ImportError("System uptime requires the local psutil package.")
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    return f"System uptime: {days}d {hours}h {minutes}m"


def _wait_for_cpu_sample(cancelled):
    deadline = time.monotonic() + 1.0
    while True:
        if cancelled is not None and cancelled():
            raise InterruptedError("Stopped.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.025, remaining))


def get_cpu_info(*, cancelled=None) -> str:
    cpu_name = platform.processor() or platform.machine()
    if os.name == "nt":
        try:
            result = subprocess.run(
                ["wmic", "cpu", "get", "name"],
                capture_output=True, text=True, timeout=10,
            )
            for line in result.stdout.strip().splitlines():
                line = line.strip()
                if line and line.lower() != "name":
                    cpu_name = line
                    break
        except (OSError, subprocess.TimeoutExpired):
            pass

    if psutil is None:
        from emberos.config import available_cpus
        return f"CPU: {cpu_name}. Allowed logical CPUs: {available_cpus()}."
    freq = psutil.cpu_freq()
    # Sample on the same thread at both ends of the observation window.
    # The blocking interval in psutil cannot honor Pause or Stop.
    psutil.cpu_percent(interval=None, percpu=True)
    _wait_for_cpu_sample(cancelled)
    per_cpu = psutil.cpu_percent(interval=None, percpu=True)
    cores = psutil.cpu_count(logical=False) or "?"
    threads = psutil.cpu_count(logical=True) or "?"
    current_freq = f"{freq.current:.0f}MHz" if freq else "N/A"

    lines = [
        f"CPU: {cpu_name}",
        f"Cores: {cores} physical, {threads} logical",
        f"Frequency: {current_freq}",
        f"Per-core usage: {', '.join(f'{p:.0f}%' for p in per_cpu)}",
        f"Average: {sum(per_cpu) / len(per_cpu):.1f}%",
    ]
    return "\n".join(lines)


def sensor_available(name: str) -> bool:
    """Expose a sensor only if the operating system reports a value."""
    if psutil is None:
        return False
    try:
        if name == "battery_status":
            return psutil.sensors_battery() is not None
        if name == "cpu_temperature":
            return any(psutil.sensors_temperatures().values())
    except (AttributeError, NotImplementedError, OSError, ValueError, psutil.Error):
        return False
    return False


def check_cpu_temperature(*, strict=False) -> str:
    try:
        temps = psutil.sensors_temperatures()
        if temps:
            lines = []
            for name, entries in temps.items():
                for entry in entries:
                    label = entry.label or name
                    lines.append(f"{label}: {entry.current:.1f}°C")
            if lines:
                return "\n".join(lines)
    except (AttributeError, Exception):
        pass
    if strict:
        raise OSError("CPU temperature monitoring is unavailable.")
    return ("CPU temperature monitoring is not available on this system. "
            "Use HWMonitor or HWiNFO for temperature readings.")


def get_battery_status() -> str:
    battery = psutil.sensors_battery()
    if battery is None:
        return "No battery detected — this system is likely a desktop."
    percent = battery.percent
    plugged = battery.power_plugged
    if plugged:
        status = "Plugged in, charging" if percent < 100 else "Plugged in, fully charged"
    else:
        secs = battery.secsleft
        if secs == psutil.POWER_TIME_UNLIMITED or secs < 0:
            remain = ""
        else:
            h, m = divmod(secs // 60, 60)
            remain = f" (~{h}h {m}m remaining)"
        status = f"On battery{remain}"
    return f"Battery: {percent:.0f}% — {status}"


def lock_screen(*, strict=False) -> str:
    try:
        if not ctypes.windll.user32.LockWorkStation():
            raise OSError("The OS refused to lock the screen.")
        return "Screen locked."
    except Exception as e:
        if strict:
            raise OSError("The OS could not lock the screen.") from e
        return f"Could not lock screen: {e}"


def sleep_system(*, strict=False) -> str:
    try:
        subprocess.Popen(
            ["rundll32.exe", "powrprof.dll,SetSuspendState", "0", "1", "0"]
        )
        return "Sleep requested."
    except Exception as e:
        if strict:
            raise OSError("The OS could not start the sleep request.") from e
        return f"Could not sleep: {e}"


def shutdown_system(delay_seconds: int = 0, *, strict=False) -> str:
    try:
        subprocess.run(
            ["shutdown", "/s", "/t", str(delay_seconds)],
            check=True, capture_output=True, timeout=10,
        )
        msg = "Shutting down now." if delay_seconds == 0 else f"Shutdown scheduled in {delay_seconds}s."
        return msg
    except Exception as e:
        if strict:
            raise OSError("The shutdown request failed.") from e
        return f"Shutdown failed: {e}"


def restart_system(delay_seconds: int = 0, *, strict=False) -> str:
    try:
        subprocess.run(
            ["shutdown", "/r", "/t", str(delay_seconds)],
            check=True, capture_output=True, timeout=10,
        )
        msg = "Restarting now." if delay_seconds == 0 else f"Restart scheduled in {delay_seconds}s."
        return msg
    except Exception as e:
        if strict:
            raise OSError("The restart request failed.") from e
        return f"Restart failed: {e}"


def cancel_shutdown(*, strict=False) -> str:
    try:
        subprocess.run(["shutdown", "/a"], check=True, capture_output=True, timeout=10)
        return "Scheduled shutdown/restart cancelled."
    except Exception as e:
        if strict:
            raise OSError("The shutdown cancellation failed.") from e
        return f"Cancel failed (no shutdown pending?): {e}"


# ---------------------------------------------------------------------------
# Volume
# ---------------------------------------------------------------------------

_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP   = 0xAF
_KEYEVENTF_KEYUP = 0x0002


def _send_key(vk: int):
    try:
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
    finally:
        ctypes.windll.user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)


def volume_up(steps: int = 2) -> str:
    for _ in range(max(1, steps)):
        _send_key(_VK_VOLUME_UP)
    return f"Volume increased ({steps} step{'s' if steps != 1 else ''})."


def volume_down(steps: int = 2) -> str:
    for _ in range(max(1, steps)):
        _send_key(_VK_VOLUME_DOWN)
    return f"Volume decreased ({steps} step{'s' if steps != 1 else ''})."


def mute_volume() -> str:
    _send_key(_VK_VOLUME_MUTE)
    return "Volume toggled mute."


def set_volume(level: int) -> str:
    """Set system volume 0–100 via PowerShell."""
    level = max(0, min(100, int(level)))
    # Simpler: use nircmd if available, else send volume keys
    try:
        result = subprocess.run(
            ["powershell", "-Command",
             f"(New-Object -ComObject WScript.Shell).SendKeys([char]174 * 50 + [char]175 * [math]::Round({level}/2))"],
            capture_output=True, timeout=5,
        )
    except Exception:
        pass
    return f"Volume set to ~{level}% (via key simulation)."


def get_volume() -> str:
    """Read current master volume via PowerShell."""
    try:
        result = subprocess.run(
            ["powershell", "-Command",
             "[math]::Round((Get-Volume).VolumePercent)"],
            capture_output=True, text=True, timeout=10,
        )
        val = result.stdout.strip()
        if val.isdigit():
            return f"Current volume: {val}%"
    except Exception:
        pass
    return "Could not read current volume level."


# ---------------------------------------------------------------------------
# Brightness
# ---------------------------------------------------------------------------

def get_brightness(*, strict=False) -> str:
    try:
        result = subprocess.run(
            ["powershell", "-Command",
             "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness"],
            capture_output=True, text=True, timeout=10,
        )
        val = result.stdout.strip()
        if val.isdigit():
            return f"Current brightness: {val}%"
    except Exception:
        pass
    if strict:
        raise OSError("The current display brightness is unavailable.")
    return "Could not read brightness (may not be supported on this display)."


def set_brightness(level: int, *, strict=False) -> str:
    level = max(0, min(100, int(level)))
    try:
        script = (
            f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods)"
            f".WmiSetBrightness(1,{level})"
        )
        result = subprocess.run(
            ["powershell", "-Command", script],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            return f"Brightness set to {level}%."
        if strict:
            raise OSError("Brightness change failed.")
        return f"Brightness change failed: {result.stderr.strip()[:200]}"
    except Exception as e:
        if strict:
            raise OSError("Could not set brightness.") from e
        return f"Could not set brightness: {e}"


# ---------------------------------------------------------------------------
# Dark / Light mode
# ---------------------------------------------------------------------------

def toggle_dark_mode(*, strict=False) -> str:
    """Toggle Windows dark/light mode by flipping the registry key."""
    reg_path = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    script = f"""
$val = (Get-ItemProperty -Path '{reg_path}' -Name AppsUseLightTheme).AppsUseLightTheme
$new = if ($val -eq 1) {{0}} else {{1}}
Set-ItemProperty -Path '{reg_path}' -Name AppsUseLightTheme -Value $new
Set-ItemProperty -Path '{reg_path}' -Name SystemUsesLightTheme -Value $new
if ($new -eq 0) {{ 'dark' }} else {{ 'light' }}
"""
    try:
        result = subprocess.run(
            ["powershell", "-Command", script],
            capture_output=True, text=True, timeout=10,
        )
        mode = result.stdout.strip()
        if mode in ("dark", "light"):
            return f"Switched to {mode} mode."
        if strict:
            raise OSError("Dark mode toggle may have failed.")
        return f"Dark mode toggle may have failed: {result.stderr.strip()[:200]}"
    except Exception as e:
        if strict:
            raise OSError("Could not toggle dark mode.") from e
        return f"Could not toggle dark mode: {e}"


def set_dark_mode(enable: bool, *, strict=False) -> str:
    """Explicitly enable or disable dark mode."""
    val = 0 if enable else 1
    reg_path = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    script = f"""
Set-ItemProperty -Path '{reg_path}' -Name AppsUseLightTheme -Value {val}
Set-ItemProperty -Path '{reg_path}' -Name SystemUsesLightTheme -Value {val}
"""
    try:
        result = subprocess.run(
            ["powershell", "-Command", script],
            capture_output=True, text=True, timeout=10,
        )
        mode = "dark" if enable else "light"
        if result.returncode == 0:
            return f"{mode.capitalize()} mode enabled."
        if strict:
            raise OSError("Mode change failed.")
        return f"Mode change failed: {result.stderr.strip()[:200]}"
    except Exception as e:
        if strict:
            raise OSError("Could not set mode.") from e
        return f"Could not set mode: {e}"


# ---------------------------------------------------------------------------
# Window management
# ---------------------------------------------------------------------------

def get_open_windows() -> str:
    try:
        import pygetwindow as gw
        wins = [w for w in gw.getAllWindows() if w.title.strip()]
        if not wins:
            return "No visible windows found."
        lines = [f"  [{i+1}] {w.title}" for i, w in enumerate(wins[:30])]
        return "Open windows:\n" + "\n".join(lines)
    except ImportError:
        return "pygetwindow not available."
    except Exception as e:
        return f"Could not list windows: {e}"


def minimize_all_windows() -> str:
    try:
        # Win+D shows desktop / minimizes all
        try:
            ctypes.windll.user32.keybd_event(0x5B, 0, 0, 0)
            _send_key(0x44)
        finally:
            ctypes.windll.user32.keybd_event(0x5B, 0, _KEYEVENTF_KEYUP, 0)
        return "All windows minimized (Show Desktop)."
    except Exception as e:
        return f"Could not minimize windows: {e}"


def focus_window(title_fragment: str) -> str:
    try:
        import pygetwindow as gw
        matches = [w for w in gw.getAllWindows()
                   if title_fragment.lower() in w.title.lower()]
        if not matches:
            return f"No window found matching '{title_fragment}'."
        win = matches[0]
        win.restore()
        win.activate()
        return f"Focused: {win.title}"
    except ImportError:
        return "pygetwindow not available."
    except Exception as e:
        return f"Could not focus window: {e}"
