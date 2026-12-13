"""Windows Known Folder locations, including per-user folder redirection."""
import os
from pathlib import Path


def user_folder(name):
    if os.name == "nt" and name.casefold() == "downloads":
        import ctypes
        import uuid
        from ctypes import wintypes
        guid = (ctypes.c_byte * 16).from_buffer_copy(
            uuid.UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le)
        result = ctypes.c_void_p()
        lookup = ctypes.windll.shell32.SHGetKnownFolderPath
        lookup.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                           ctypes.POINTER(ctypes.c_void_p)]
        try:
            if lookup(ctypes.byref(guid), 0x4000, None, ctypes.byref(result)) != 0 or not result.value:
                raise OSError("Windows could not locate Downloads. Specify an absolute folder path.")
            return ctypes.wstring_at(result.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(result)
    return str(Path.home() / name)
