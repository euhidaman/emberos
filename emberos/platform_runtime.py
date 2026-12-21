"""Native executable and process selection for local desktop components."""
import os
from pathlib import Path
import subprocess
import sys


def native_executable(name):
    return name + ".exe" if os.name == "nt" else name


def background_process_flags():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def runtime_python(root):
    if os.name == "nt":
        for candidate in (root / "env" / "python-embed" / "python.exe",
                          root / "env" / "venv" / "Scripts" / "python.exe"):
            if candidate.is_file():
                return candidate
    return Path(sys.executable)


def rename_no_replace(source, target):
    """Use the native atomic operation that refuses an occupied destination."""
    if os.name == "nt":
        os.rename(source, target)
        return

    import ctypes
    import errno
    library = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(target)
    if sys.platform.startswith("linux") and hasattr(library, "renameat2"):
        rename = library.renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                           ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        # AT_FDCWD and RENAME_NOREPLACE are Linux API constants.
        result = rename(-100, src, -100, dst, 1)
    elif sys.platform == "darwin" and hasattr(library, "renamex_np"):
        rename = library.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        result = rename(src, dst, 0x00000004)  # RENAME_EXCL
    else:
        raise OSError(errno.ENOTSUP, "The native exclusive rename is unavailable.", str(target))
    if result != 0:
        error = ctypes.get_errno()
        message = os.strerror(error)
        if error in (errno.ENOSYS, errno.ENOTSUP, errno.EINVAL):
            message = "The filesystem does not support an exclusive rename."
        raise OSError(error, message, str(target))
