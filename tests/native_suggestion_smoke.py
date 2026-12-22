"""Opt-in idle smoke test on a private Linux X11 server."""

import json
import os
from pathlib import Path
import secrets
import select
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    if not sys.platform.startswith("linux"):
        raise RuntimeError("This smoke test requires Linux.")
    xvfb, xauth = shutil.which("Xvfb"), shutil.which("xauth")
    if not xvfb or not xauth:
        raise RuntimeError("Install the local Xvfb and xauth utilities.")
    with tempfile.TemporaryDirectory(prefix="ember-idle-native-") as directory:
        root = Path(directory)
        home = root / "profile"
        home.mkdir(mode=0o700)
        runtime = root / "runtime"
        runtime.mkdir(mode=0o700)
        env = dict(os.environ, HOME=str(home), XAUTHORITY=str(root / "auth"),
                   XDG_RUNTIME_DIR=str(runtime), XDG_CONFIG_HOME=str(home / "config"),
                   XDG_DATA_HOME=str(home / "data"), XDG_CACHE_HOME=str(home / "cache"),
                   XDG_SESSION_TYPE="x11", DBUS_SYSTEM_BUS_ADDRESS="unix:path=" + str(root / "absent-bus"))
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_ID", "DBUS_SESSION_BUS_ADDRESS",
                     "AT_SPI_BUS_ADDRESS", "SESSION_MANAGER", "PYTHONPATH"):
            env.pop(name, None)
        cookie = secrets.token_hex(16)

        def authorize(display):
            subprocess.run([xauth, "-f", env["XAUTHORITY"], "add", display, ".", cookie],
                           env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        # Xvfb reads the private authorization file. The allocated display
        # number comes from the server, not the user's display environment.
        authorize(":0")
        read, write = os.pipe()
        server = subprocess.Popen([xvfb, "-displayfd", str(write), "-auth", env["XAUTHORITY"],
                                   "-screen", "0", "640x480x24", "-nolisten", "tcp", "-noreset"],
                                  pass_fds=(write,), env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(write)
        try:
            with os.fdopen(read) as stream:
                if not select.select([stream], [], [], 10)[0]:
                    raise RuntimeError("The private X11 server did not start.")
                number = stream.readline().strip()
            if not number.isdecimal():
                raise RuntimeError("The private X11 server did not return a display.")
            env["DISPLAY"] = ":" + number
            authorize(env["DISPLAY"])
            code = """
import json
import time
from emberos.suggestion_idle import IDLE_SECONDS, CpuLoad, idle_reason, idle_seconds
first = idle_seconds()
initial_reason = idle_reason(cpu_load=CpuLoad())
if first is None:
    raise RuntimeError("The native idle counter is unavailable.")
time.sleep(max(0, IDLE_SECONDS + 0.5 - first))
second = idle_seconds()
final_reason = idle_reason(cpu_load=CpuLoad())
print(json.dumps({"first_idle_seconds": first, "second_idle_seconds": second,
                  "initial_reason": initial_reason, "final_reason": final_reason,
                  "idle_limit_seconds": IDLE_SECONDS}))
"""
            result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env,
                                    capture_output=True, text=True, check=True, timeout=90)
            observed = json.loads(result.stdout)
            first, second, limit = (observed[key] for key in
                                    ("first_idle_seconds", "second_idle_seconds", "idle_limit_seconds"))
            if (second is None or not 0 <= first < limit or second < limit
                    or observed["initial_reason"] != "Wait for 60 seconds of desktop inactivity."
                    or observed["final_reason"] in (observed["initial_reason"],
                        "Native idle state is unavailable. Check desktop support and permission.")):
                raise RuntimeError("The actual idle counter did not pass the idle limit.")
            print(json.dumps(observed))
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)



if __name__ == "__main__":
    main()
