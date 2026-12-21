"""Resolve OS folder locations without a language grammar."""

import os
from pathlib import Path
import shlex
import sys


# Native Windows Known Folder identifiers.
_WINDOWS_FOLDER_IDS = {
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
}


def _windows_folder(ident):
    import ctypes
    import uuid
    from ctypes import wintypes

    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(ident).bytes_le)
    result = ctypes.c_void_p()
    lookup = ctypes.windll.shell32.SHGetKnownFolderPath
    lookup.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                       ctypes.POINTER(ctypes.c_void_p)]
    try:
        if lookup(ctypes.byref(guid), 0x4000, None, ctypes.byref(result)) != 0 or not result.value:
            raise OSError("The Windows folder is unavailable.")
        return Path(ctypes.wstring_at(result.value))
    finally:
        if result.value:
            ctypes.windll.ole32.CoTaskMemFree(result)


def _xdg_locations():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not config.is_absolute():
        return
    path = config / "user-dirs.dirs"
    try:
        with path.open(encoding="utf-8") as stream:
            text = stream.read(16385)
    except (OSError, UnicodeError):
        return
    if len(text) > 16384:
        return
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not key.startswith("XDG_") or not key.endswith("_DIR"):
            continue
        try:
            words = shlex.split(value)
        except ValueError:
            continue
        if len(words) != 1:
            continue
        value = words[0]
        if value == "$HOME":
            folder = Path.home()
        elif value.startswith("$HOME/"):
            folder = Path.home() / value[6:]
        elif Path(value).is_absolute() and "$" not in value:
            folder = Path(value)
        else:
            continue
        yield key[4:-4], folder


def user_folder(name):
    """Legacy callers pass an OS folder label, never user prose."""
    if os.name == "nt":
        ident = next((ident for label, ident in _WINDOWS_FOLDER_IDS.items()
                      if label.casefold() == name.casefold()), None)
        if ident is not None:
            return str(_windows_folder(ident))
    if sys.platform.startswith("linux"):
        locations = dict(_xdg_locations())
        if name.upper() in locations:
            return str(locations[name.upper()])
    return str(Path.home() / name)


def list_locations():
    """Return current accessible folder paths without reading folder contents."""
    from emberos.policy import local_path, PolicyError
    locations = [("Home", Path.home())]
    if os.name == "nt":
        for name, ident in _WINDOWS_FOLDER_IDS.items():
            try:
                locations.append((name, _windows_folder(ident)))
            except OSError:
                continue
    elif sys.platform.startswith("linux"):
        locations.extend(_xdg_locations())
    elif sys.platform == "darwin":
        # These standard folders are offered only if they exist for this user.
        locations.extend((name, Path.home() / name)
                         for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Movies"))
    result = []
    for name, folder in locations:
        try:
            path = Path(local_path(str(folder)))
            if path.is_dir() and os.access(path, os.R_OK | os.X_OK):
                result.append({"name": name, "path": str(path)})
        except (PolicyError, OSError):
            continue
    return result
