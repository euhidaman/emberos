"""Discover installed applications and launch exact native targets."""

import configparser
from dataclasses import dataclass
import os
from pathlib import Path
import plistlib
import shutil
import shlex
import stat
import subprocess
import sys


@dataclass(frozen=True)
class Application:
    ident: str
    name: str
    target: str
    identity_paths: tuple[str, ...]

    def observation(self):
        versions = []
        for name in self.identity_paths:
            path = Path(name)
            resolved = path.resolve(strict=True)
            info = resolved.stat()
            versions.append((name, str(resolved), info.st_dev, info.st_ino,
                             info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode))
        return self.ident, self.target, versions


def desktop_available():
    if os.name == "nt":
        # A service in session zero has no interactive desktop.
        import ctypes
        session = ctypes.c_ulong()
        return bool(ctypes.windll.kernel32.ProcessIdToSessionId(
            os.getpid(), ctypes.byref(session)) and session.value)
    if sys.platform == "darwin":
        try:
            return bool(shutil.which("open") and Path("/dev/console").stat().st_uid == os.getuid())
        except OSError:
            return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return False


def _windows_apps():
    import winreg
    branch = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, branch, 0,
                                winreg.KEY_READ | view) as root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        name = winreg.EnumKey(root, index)
                        with winreg.OpenKey(root, name) as key:
                            value, kind = winreg.QueryValueEx(key, None)
                        if kind == winreg.REG_EXPAND_SZ:
                            value = os.path.expandvars(value)
                        path = Path(value)
                        if path.is_absolute() and path.suffix.lower() == ".exe" and path.is_file():
                            path = path.resolve(strict=True)
                            yield Application(str(path), path.stem, str(path), (str(path),))
                    except (OSError, TypeError, ValueError):
                        continue
        except OSError:
            continue


def _mac_apps():
    for directory in (Path("/Applications"), Path("/System/Applications"),
                      Path("/System/Applications/Utilities")):
        if not directory.is_dir():
            continue
        for bundle in sorted(directory.glob("*.app")):
            try:
                if bundle.is_symlink():
                    continue
                info_path = bundle / "Contents" / "Info.plist"
                with info_path.open("rb") as stream:
                    info = plistlib.load(stream)
                if info.get("CFBundlePackageType") != "APPL":
                    continue
                executable = info.get("CFBundleExecutable")
                if not isinstance(executable, str) or Path(executable).name != executable:
                    continue
                binary = bundle / "Contents" / "MacOS" / executable
                if not binary.is_file() or not os.access(binary, os.X_OK):
                    continue
                name = info.get("CFBundleDisplayName") or info.get("CFBundleName") or bundle.stem
                if isinstance(name, str):
                    yield Application(str(bundle), name, str(bundle),
                                      (str(bundle), str(info_path), str(binary)))
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue


def _linux_apps():
    if not shutil.which("gio"):
        return
    roots = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    desktops = set(os.environ.get("XDG_CURRENT_DESKTOP", "").split(":"))
    for root in roots.split(os.pathsep):
        directory = Path(root) / "applications"
        if not directory.is_absolute() or not directory.is_dir():
            continue
        for entry in sorted(directory.glob("*.desktop")):
            try:
                # Only system-installed launch descriptors. Do not trust user
                # documents or a desktop file supplied in a request.
                path = entry.resolve(strict=True)
                info = path.stat()
                if (entry.is_symlink() or not stat.S_ISREG(info.st_mode) or
                        info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 65536):
                    continue
                parser = configparser.ConfigParser(interpolation=None, strict=False)
                parser.read(path, encoding="utf-8")
                item = parser["Desktop Entry"]
                if (item.get("Type") != "Application" or not item.get("Exec") or
                        item.getboolean("Hidden", fallback=False) or
                        item.getboolean("NoDisplay", fallback=False) or
                        item.getboolean("Terminal", fallback=False) or
                        item.getboolean("DBusActivatable", fallback=False)):
                    continue
                only = set(item.get("OnlyShowIn", "").strip(";").split(";")) - {""}
                excluded = set(item.get("NotShowIn", "").strip(";").split(";")) - {""}
                if (only and not desktops & only) or desktops & excluded:
                    continue
                try_exec = item.get("TryExec")
                if try_exec and shutil.which(try_exec) is None:
                    continue
                # The native opener interprets the installed descriptor. The
                # model never supplies any part of Exec or its arguments.
                tokens = shlex.split(item["Exec"])
                executable = shutil.which(tokens[0]) if tokens else None
                if not executable:
                    continue
                binary = Path(executable).resolve(strict=True)
                binary_info = binary.stat()
                if (binary_info.st_uid != 0 or binary_info.st_mode & 0o022
                        or not stat.S_ISREG(binary_info.st_mode)):
                    continue
                yield Application(str(path), item["Name"], str(path),
                                  (str(path), str(binary)))
            except (OSError, ValueError, KeyError, configparser.Error):
                continue


def installed_apps():
    """Return a bounded catalog only when a native desktop is available."""
    if not desktop_available():
        return {}
    discover = _windows_apps if os.name == "nt" else _mac_apps if sys.platform == "darwin" else _linux_apps
    result = {}
    for app in discover():
        if len(result) >= 512:
            break
        result[app.ident] = app
    return result


def list_apps():
    return [{"id": app.ident, "name": app.name} for app in installed_apps().values()]


def resolve_app(app_id):
    app = installed_apps().get(app_id)
    if app is None:
        raise ValueError("The installed application is unavailable. Refresh the application list.")
    return app


def launch_app(app_id: str, *, expected=None):
    app = resolve_app(app_id)
    if expected is None or app.observation() != expected:
        raise ValueError("The application changed. Request a new preview.")
    if os.name == "nt":
        command = [app.target]
    elif sys.platform == "darwin":
        opener = shutil.which("open")
        if not opener:
            raise OSError("The native app launcher is unavailable.")
        command = [opener, "-a", app.target]
    else:
        opener = shutil.which("gio")
        if not opener:
            raise OSError("The native app launcher is unavailable.")
        command = [opener, "launch", app.target]
    process = subprocess.Popen(command, shell=False, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    return f"Requested application launch: {app.name} (launcher PID {process.pid})"


def open_file_with_default_app(path: str) -> str:
    p = Path(path)
    if not p.exists() or not desktop_available():
        raise OSError("The file or native desktop opener is unavailable.")
    if os.name == "nt":
        os.startfile(str(p))
    else:
        command = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
        if not command:
            raise OSError("The native file opener is unavailable.")
        subprocess.Popen([command, str(p)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, shell=False)
    return f"Requested file open: {p}"
