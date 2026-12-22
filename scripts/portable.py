"""Offline setup and foreground entry points for the portable client."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / "env" / "venv"
PACKAGES = ("requests", "click", "rich", "prompt-toolkit", "psutil", "Pillow")
MODULES = {
    "start": ("emberos.service",),
    "cli": ("emberos.cli",),
    "gui": ("emberos.gui",),
    "compact": ("emberos.gui", "--compact"),
    "tray": ("emberos.tray",),
}


def venv_python():
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def local_python():
    python = venv_python()
    if python.is_file():
        return python
    if VENV.exists():
        raise FileNotFoundError("The virtual environment is incomplete. Run portable.py setup.")
    # An explicitly selected native interpreter can also run the installed app.
    return Path(sys.executable)


def invoke(python, arguments, *, env=None):
    return subprocess.run([str(python), "-B", *arguments], cwd=ROOT, env=env, check=True)


def setup(wheels):
    if sys.version_info[:2] != (3, 11):
        raise ValueError("Use native Python 3.11 for setup.")
    python = venv_python()
    wheel_directory = None
    if wheels:
        try:
            wheel_directory = Path(wheels).resolve(strict=True)
        except FileNotFoundError as exc:
            raise ValueError("The offline wheel directory is absent. Supply an existing directory.") from exc
        if not wheel_directory.is_dir():
            raise ValueError("The offline wheel path must be a directory.")
    if not python.is_file():
        if wheel_directory is None:
            raise ValueError("Supply --wheels or set EMBER_WHEELS to local Python 3.11 wheels.")
        invoke(sys.executable, ["-m", "venv", str(VENV)])
    invoke(python, ["-c", "import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) "
                     "else 'Native Python 3.11 is required.')"])
    # A system pip config can contain additional remote find-links locations.
    pip_env = dict(os.environ, PIP_CONFIG_FILE=os.devnull)
    if wheel_directory is not None:
        invoke(python, ["-m", "pip", "--isolated", "--disable-pip-version-check",
                        "install", "--no-index", "--only-binary=:all:",
                        "--find-links", str(wheel_directory), *PACKAGES], env=pip_env)
    invoke(python, ["-m", "pip", "--isolated", "--disable-pip-version-check", "check"],
           env=pip_env)
    invoke(python, ["-c", "import requests, click, rich, prompt_toolkit, psutil, PIL; "
                    "import emberos.service, emberos.cli"])
    invoke(python, ["-m", "emberos.model_packs", "catalog"])
    tk = subprocess.run([str(python), "-B", "-c", "import tkinter"],
                        cwd=ROOT, capture_output=True)
    if tk.returncode:
        print("Tk is unavailable. Install Tk for native Python 3.11 from local media.")
    print("Setup complete. Use portable.py start and portable.py cli status.")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        description="Set up or open the local service, CLI, desktop, compact control or tray.")
    parser.add_argument("action", choices=("setup", *MODULES))
    args = parser.parse_args(argv[:1])
    try:
        if (ROOT / ".emberos-update").exists():
            raise ValueError("A package operation is active or interrupted. Complete the update first.")
        if args.action == "setup":
            options = argparse.ArgumentParser(prog="portable.py setup")
            options.add_argument("--wheels", default=os.environ.get("EMBER_WHEELS"))
            setup(options.parse_args(argv[1:]).wheels)
            return 0

        python = local_python()
        command = ["-B", "-m", *MODULES[args.action], *argv[1:]]
        if os.name != "nt":
            # Preserve foreground signals and the exit code of the real client.
            os.chdir(ROOT)
            os.execv(str(python), [str(python), *command])
        return subprocess.run([str(python), *command], cwd=ROOT).returncode
    except subprocess.CalledProcessError as exc:
        print(f"Setup failed with exit code {exc.returncode}. "
              "Check native Python 3.11, venv, pip and the local wheel directory.",
              file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"EmberOS {args.action} failed. {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
