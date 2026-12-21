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
