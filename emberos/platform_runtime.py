"""Native executable and process selection for local desktop components."""
import os
from pathlib import Path
import subprocess
import sys


def native_executable(name):
    return name + ".exe" if os.name == "nt" else name


def background_process_flags():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def installed_windows_python(root):
    for candidate in (root / "env" / "python-embed" / "python.exe",
                      root / "env" / "venv" / "Scripts" / "python.exe"):
        if candidate.is_file():
            return candidate
    return None


def runtime_python(root):
    if os.name == "nt":
        installed = installed_windows_python(root)
        if installed is not None:
            return installed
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


def protect_runtime_directory(path):
    """Restrict native runtime key files to the current Windows user."""
    if os.name != "nt":
        return
    try:
        import ntsecuritycon
        import pywintypes
        import win32api
        import win32con
        import win32security
    except ImportError as exc:
        raise PermissionError("The Windows model runtime requires the local pywin32 package.") from exc

    token = None
    try:
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                                               win32con.TOKEN_QUERY)
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        acl = win32security.ACL()
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION,
                                  0x01 | 0x02,  # OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE
                                  ntsecuritycon.FILE_ALL_ACCESS, sid)
        win32security.SetNamedSecurityInfo(
            str(path), win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, acl, None)
    except pywintypes.error as exc:
        raise PermissionError("Cannot restrict the Windows model key directory.") from exc
    finally:
        if token is not None:
            token.Close()
