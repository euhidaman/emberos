"""Native idle and resource checks for optional background proposals."""

import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from emberos.config import ROOT_DIR
from emberos.model_packs import memory_capacity_mib

IDLE_SECONDS = 60
MIN_FREE_MIB = 256
MAX_CPU_PERCENT = 50


def _windows_idle():
    import ctypes as C
    from ctypes import wintypes as W
    from use_cases.app_launcher import desktop_available

    class LastInput(C.Structure):
        _fields_ = [("cbSize", W.UINT), ("dwTime", W.DWORD)]

    if not desktop_available():
        return None
    user = C.windll.user32
    user.OpenInputDesktop.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    user.OpenInputDesktop.restype = W.HANDLE
    user.CloseDesktop.argtypes = [W.HANDLE]
    user.CloseDesktop.restype = W.BOOL
    desktop = user.OpenInputDesktop(0, False, 1)
    if not desktop:
        return None
    try:
        info = LastInput(C.sizeof(LastInput), 0)
        if not user.GetLastInputInfo(C.byref(info)):
            return None
        # The input tick stamp wraps at 2**32 milliseconds.
        C.windll.kernel32.GetTickCount.restype = W.DWORD
        elapsed = (C.windll.kernel32.GetTickCount() - info.dwTime) & 0xffffffff
        return elapsed / 1000 if elapsed < 0x80000000 else None
    finally:
        user.CloseDesktop(desktop)


def _mac_idle():
    import Quartz as Q
    from use_cases.app_launcher import desktop_available

    if not desktop_available() or not Q.CGPreflightListenEventAccess():
        return None
    return Q.CGEventSourceSecondsSinceLastEventType(Q.kCGEventSourceStateHIDSystemState, 0xffffffff)


def _x11_idle_milliseconds():
    """Query the native X11 idle counter in a disposable child process."""
    import ctypes as C

    if (not os.environ.get("DISPLAY", "").startswith((":", "unix:"))
            or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland"):
        return None

    class ScreenSaverInfo(C.Structure):
        _fields_ = [("window", C.c_ulong), ("state", C.c_int), ("kind", C.c_int),
                    ("til_or_since", C.c_ulong), ("idle", C.c_ulong), ("event_mask", C.c_ulong)]

    x = C.CDLL("libX11.so.6")
    saver = C.CDLL("libXss.so.1")
    display_type = C.c_void_p
    for lib, name, arguments, result in (
        (x, "XOpenDisplay", [C.c_char_p], display_type),
        (x, "XCloseDisplay", [display_type], C.c_int),
        (x, "XDefaultRootWindow", [display_type], C.c_ulong),
        (saver, "XScreenSaverQueryExtension", [display_type, C.POINTER(C.c_int), C.POINTER(C.c_int)], C.c_int),
        (saver, "XScreenSaverQueryInfo", [display_type, C.c_ulong, C.POINTER(ScreenSaverInfo)], C.c_int),
    ):
        function = getattr(lib, name)
        function.argtypes, function.restype = arguments, result
    display = x.XOpenDisplay(None)
    if not display:
        return None
    try:
        event, error = C.c_int(), C.c_int()
        if not saver.XScreenSaverQueryExtension(display, C.byref(event), C.byref(error)):
            return None
        info = ScreenSaverInfo()
        if not saver.XScreenSaverQueryInfo(display, x.XDefaultRootWindow(display), C.byref(info)):
            return None
        return info.idle
    finally:
        x.XCloseDisplay(display)


def _linux_idle():
    # The local session manager receives idle hints from the compositor.
    # Do not connect to XWayland or inspect input devices on Wayland.
    x11 = os.environ.get("DISPLAY", "").startswith((":", "unix:"))
    wayland = bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland")
    if not (x11 or wayland):
        return None
    if x11 and not wayland:
        # Xlib can terminate its caller after a display disconnect. Keep the
        # query outside the service and give it a fixed process lifetime.
        try:
            result = subprocess.run([sys.executable, "-B", "-m", "emberos.suggestion_idle", "--x11-idle"],
                                    cwd=ROOT_DIR, capture_output=True, text=True, timeout=2, check=False)
            if result.returncode == 0 and result.stdout.strip().isdecimal():
                return int(result.stdout.strip()) / 1000
        except (OSError, subprocess.SubprocessError):
            pass
    session = os.environ.get("XDG_SESSION_ID") or "self"
    command = shutil.which("loginctl")
    if command and session.isalnum():
        result = subprocess.run(
            [command, "show-session", session,
             "-p", "User", "-p", "Active", "-p", "Remote", "-p", "Type",
             "-p", "IdleHint", "-p", "IdleSinceHintMonotonic"],
            capture_output=True, text=True, timeout=1, check=False)
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if (result.returncode == 0 and fields.get("User") == str(os.getuid())
                and fields.get("Active") == "yes" and fields.get("Remote") == "no"
                and fields.get("Type") in ("x11", "wayland")):
            if fields.get("IdleHint") == "no":
                return 0
            if fields.get("IdleHint") == "yes":
                stamp = int(fields["IdleSinceHintMonotonic"])
                if stamp > 0:
                    return time.monotonic() - stamp / 1_000_000
    return None


def idle_seconds():
    try:
        if sys.platform == "win32":
            value = _windows_idle()
        elif sys.platform == "darwin":
            value = _mac_idle()
        elif sys.platform.startswith("linux"):
            value = _linux_idle()
        else:
            return None
        return value if value is not None and math.isfinite(value) and value >= 0 else None
    except Exception:
        # Native APIs can raise platform-specific permission errors.
        return None


def request_idle_permission():
    """Request the native permission only from an explicit schedule control."""
    if sys.platform != "darwin":
        return
    from use_cases.app_launcher import desktop_available
    try:
        import Quartz as Q
    except ImportError:
        raise ValueError("Install the authorized local Quartz package for macOS idle state.") from None
    if not desktop_available():
        raise ValueError("Start the service in the local desktop session.")
    if not hasattr(Q, "CGPreflightListenEventAccess") or not hasattr(Q, "CGRequestListenEventAccess"):
        raise ValueError("The local Quartz package lacks the Input Monitoring permission API.")
    try:
        granted = Q.CGPreflightListenEventAccess() or Q.CGRequestListenEventAccess()
    except (OSError, RuntimeError, AttributeError):
        raise ValueError("The native Input Monitoring permission is unavailable.") from None
    if not granted:
        raise ValueError("Allow Input Monitoring in System Settings for local suggestions.")


def on_external_power():
    """Fail closed if the platform cannot report the power source."""
    if sys.platform == "win32":
        import ctypes as C
        from ctypes import wintypes as W

        class PowerStatus(C.Structure):
            _fields_ = [("ac", C.c_ubyte), ("flags", C.c_ubyte), ("percent", C.c_ubyte),
                        ("reserved", C.c_ubyte), ("life", W.DWORD), ("full_life", W.DWORD)]

        status = PowerStatus()
        return bool(C.windll.kernel32.GetSystemPowerStatus(C.byref(status)) and status.ac == 1)
    if sys.platform == "darwin":
        command = shutil.which("pmset")
        if command:
            result = subprocess.run([command, "-g", "batt"], capture_output=True, text=True,
                                    timeout=1, check=False, env=dict(os.environ, LC_ALL="C"))
            lines = result.stdout.splitlines()
            return result.returncode == 0 and bool(lines) and lines[0].strip() == "Now drawing from 'AC Power'"
        return False
    if sys.platform.startswith("linux"):
        return _linux_power()
    return False


def _linux_power():
    # Ignore peripheral batteries. Require a legible system power interface.
    batteries, external = [], []
    for supply in Path("/sys/class/power_supply").iterdir():
        scope = supply / "scope"
        if scope.is_file() and scope.read_text().strip() == "Device":
            continue
        kind = (supply / "type").read_text().strip()
        if kind == "Battery":
            present = supply / "present"
            if present.is_file() and present.read_text().strip() == "0":
                continue
            batteries.append(supply)
        elif (supply / "online").is_file():
            external.append((supply / "online").read_text().strip())
    if not batteries or "1" in external:
        return True
    return any((battery / "status").read_text().strip() == "Charging" for battery in batteries)


def _cpu_times():
    """Return aggregate and idle time for each currently permitted CPU."""
    if sys.platform.startswith("linux"):
        allowed = os.sched_getaffinity(0)
        times = {}
        with open("/proc/stat", encoding="ascii") as stream:
            for line in stream:
                fields = line.split()
                name = fields[0]
                if not name.startswith("cpu"):
                    break
                if name[3:].isdecimal() and int(name[3:]) in allowed:
                    ticks = [int(value) for value in fields[1:9]]
                    if len(ticks) < 4:
                        raise ValueError("CPU state is unavailable.")
                    # Guest time is already part of user and nice time.
                    idle = ticks[3] + (ticks[4] if len(ticks) > 4 else 0)
                    times[int(name[3:])] = (sum(ticks), idle)
        if set(times) != allowed:
            raise ValueError("The permitted CPU set changed.")
        return times
    import psutil
    samples = psutil.cpu_times(percpu=True)
    current = psutil.Process()
    allowed = current.cpu_affinity() if hasattr(current, "cpu_affinity") else range(len(samples))
    return {cpu: (sum(samples[cpu]), samples[cpu].idle) for cpu in allowed}


def _child_cpu(process):
    if process is None:
        return None, 0
    if sys.platform.startswith("linux"):
        try:
            # The command name can contain spaces and parentheses. Fields
            # after its final parenthesis begin at process stat field 3.
            fields = Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()
            return process.pid, (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
        except FileNotFoundError:
            return None, 0
    import psutil
    try:
        times = psutil.Process(process.pid).cpu_times()
        return process.pid, times.user + times.system
    except psutil.NoSuchProcess:
        return None, 0


class CpuLoad:
    """Measure other CPU activity on the permitted cores during inference."""

    def __init__(self):
        self.previous = None

    def _sample(self, process):
        times = _cpu_times()
        child_pid, child_cpu = _child_cpu(process)
        return time.monotonic(), times, time.process_time(), child_pid, child_cpu

    def percent(self, process=None):
        previous = self.previous or self._sample(process)
        before, before_times, before_service, before_pid, before_child = previous
        remaining = 0.1 - (time.monotonic() - before)
        if remaining > 0:
            time.sleep(remaining)
        now, times, service_cpu, child_pid, child_cpu = self._sample(process)
        self.previous = (now, times, service_cpu, child_pid, child_cpu)
        if not times or times.keys() != before_times.keys():
            raise ValueError("The permitted CPU set changed.")
        total = sum(value[0] - before_times[cpu][0] for cpu, value in times.items())
        idle = sum(value[1] - before_times[cpu][1] for cpu, value in times.items())
        if total <= 0 or now <= before:
            raise ValueError("CPU state is unavailable.")
        busy = 100 * (total - idle) / total
        own_cpu = max(0, service_cpu - before_service)
        if child_pid is not None:
            own_cpu += max(0, child_cpu - before_child) if before_pid == child_pid else child_cpu
        return max(0, min(100, busy - 100 * own_cpu / ((now - before) * len(times))))


def resource_reason(*, cpu_load, process=None):
    try:
        if not on_external_power():
            return "Connect external power. The power source must be available."
        if memory_capacity_mib() < MIN_FREE_MIB:
            return "Available memory is below 256 MiB."
        if cpu_load.percent(process) > MAX_CPU_PERCENT:
            return "CPU use exceeds the background limit."
    except Exception:
        # Native metrics and optional libraries can fail independently. A
        # failed measurement cannot grant a background resource budget.
        return "Local power or resource state is unavailable."
    return None


def idle_reason(*, cpu_load, process=None):
    elapsed = idle_seconds()
    if elapsed is None:
        return "Native idle state is unavailable. Check desktop support and permission."
    if elapsed < IDLE_SECONDS:
        return "Wait for 60 seconds of desktop inactivity."
    return resource_reason(cpu_load=cpu_load, process=process)


if __name__ == "__main__":
    if sys.platform.startswith("linux") and sys.argv[1:] == ["--x11-idle"]:
        try:
            elapsed = _x11_idle_milliseconds()
            if elapsed is not None:
                print(elapsed)
                sys.exit(0)
        except (OSError, AttributeError):
            pass
    sys.exit(1)
