"""Opt-in native smoke test. Use only an isolated desktop and project copy."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def linux_isolated(expiry, execute):
    """Start a private X11 display and a new local accessibility session."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("The private Xvfb test requires Linux.")
    import resource
    import select

    tools = {name: shutil.which(name) for name in ("Xvfb", "xauth", "dbus-run-session", "zenity")}
    if not all(tools.values()):
        raise RuntimeError("Install the local Xvfb, xauth, D-Bus and Zenity packages.")
    if execute and not shutil.which("xprop"):
        raise RuntimeError("Install the local xprop tool for the X11 identity check.")
    os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[:2])
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    limit = min([4 * 1024**3] + [value for value in (soft, hard) if value != resource.RLIM_INFINITY])
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    with tempfile.TemporaryDirectory(prefix="ember-native-") as temp:
        root = Path(temp)
        home, runtime = root / "home", root / "runtime"
        home.mkdir(mode=0o700)
        runtime.mkdir(mode=0o700)
        env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
               "XDG_DATA_HOME": str(home / "data"), "XDG_CACHE_HOME": str(home / "cache"),
               "XDG_RUNTIME_DIR": str(runtime), "XAUTHORITY": str(root / "auth"),
               "XDG_SESSION_TYPE": "x11", "NO_AT_BRIDGE": "0", "GTK_A11Y": "atspi",
               "GDK_BACKEND": "x11", "GIO_USE_VFS": "local", "GTK_USE_PORTAL": "0",
               "GSETTINGS_BACKEND": "memory"}
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS",
                    "SESSION_MANAGER", "DBUS_SYSTEM_BUS_ADDRESS"):
            env.pop(key, None)
        env["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=" + str(root / "absent-system-bus")
        cookie = secrets.token_hex(16)

        def authorize(display):
            status = subprocess.run([tools["xauth"], "-f", env["XAUTHORITY"], "add", display, ".", cookie],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if status.returncode:
                raise RuntimeError("The private X11 authorization failed.")

        authorize(":0")
        read, write = os.pipe()
        xserver = subprocess.Popen([tools["Xvfb"], "-displayfd", str(write), "-auth",
                                    env["XAUTHORITY"], "-screen", "0", "1600x1000x24",
                                    "-nolisten", "tcp"], pass_fds=(write,), env=env,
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
            command = [tools["dbus-run-session"], "--", sys.executable, "-B",
                       str(Path(__file__).resolve()), "--isolated-desktop", "--launch-linux-app"]
            if expiry:
                command.append("--expiry")
            if execute:
                command.append("--execute")
            subprocess.run(command, env=env, cwd=ROOT, timeout=270 if expiry else 150, check=True)
        finally:
            xserver.terminate()
            xserver.wait(timeout=5)


def request(server, method, path, payload=None):
    from emberos.local_access import authorization_headers
    connection = HTTPConnection(*server.server_address, timeout=35)
    try:
        headers = authorization_headers(server.server_port)
        body = json.dumps(payload) if payload is not None else None
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def checked(server, method, path, payload=None):
    status, result = request(server, method, path, payload)
    if status != 200:
        raise RuntimeError(result.get("error", "The local service request failed."))
    return result


def choose(server, pid):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = checked(server, "POST", "/desktop-scope", {"action": "list"})["scope"]
        matches = [row for row in result["windows"] if row["process"]["pid"] == pid]
        if len(matches) == 1 and not matches[0]["ambiguous"]:
            return matches[0]
        time.sleep(0.2)
    raise RuntimeError("The isolated app has no unique native window.")


def grant(server, pid):
    row = choose(server, pid)
    response = checked(server, "POST", "/desktop-scope", {
        "action": "grant", "window_id": row["window_id"], "non_private": True})
    assert response["scope"]["window_id"] == row["window_id"]
    return row


def preview(server):
    return checked(server, "POST", "/operations", {"steps": [
        {"id": "read", "depends_on": [], "tool": "observe_desktop", "params": {}}]})


def approve(server, review):
    assert review["pending_confirmation"]
    return checked(server, "POST", "/approval", {
        "decision": "approve", "approval_id": review["approval_id"],
        "preview_request_id": review["request_id"], "preview_generation": review["generation"]})


def observation(server):
    review = preview(server)
    assert review["pending_confirmation"]
    assert "observation_id" not in review["response"]
    assert "Shared scope" in review["response"]
    result = approve(server, review)
    assert result["task_state"] == "completed", result.get("response")
    record = server.agent._outcomes[-1]
    assert record["tool"] == "observe_desktop" and record["status"] == "settled"
    evidence = record["result"]
    assert evidence["controls"], "The native app has no observed controls."
    return evidence


def checkbox_call(observation, control, checked):
    return {"steps": [{"id": "checkbox", "depends_on": [], "tool": "set_desktop_checkbox",
                       "params": {"observation_id": observation["observation_id"],
                                  "control_id": control["control_id"], "checked": checked}}]}


def checkbox_target(evidence):
    assert evidence["complete"] and evidence["placement"] == "clear", evidence
    assert evidence["checkbox_execution"], evidence
    targets = [item for item in evidence["controls"] if type(item.get("checked")) is bool]
    assert len(targets) == 1, targets
    return targets[0]


def x11_takeover(evidence, click=False, button_down=None):
    """Deliver a real XInput event to the private test display."""
    import ctypes as C
    x = C.CDLL("libX11.so.6")
    test = C.CDLL("libXtst.so.6")
    x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [C.c_char_p], C.c_void_p
    x.XCloseDisplay.argtypes = [C.c_void_p]
    x.XSync.argtypes = [C.c_void_p, C.c_int]
    test.XTestFakeMotionEvent.argtypes = [C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_ulong]
    test.XTestFakeMotionEvent.restype = C.c_int
    test.XTestFakeButtonEvent.argtypes = [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]
    test.XTestFakeButtonEvent.restype = C.c_int
    display = x.XOpenDisplay(None)
    if not display:
        raise RuntimeError("The private X11 display is unavailable.")
    try:
        bounds = checkbox_target(evidence)["bounds"] if click else evidence["window"]["bounds"]
        left, top, width, height = bounds
        assert test.XTestFakeMotionEvent(display, -1, int(left + width / 2), int(top + height / 2), 0)
        if click:
            assert test.XTestFakeButtonEvent(display, 1, 1, 0)
            assert test.XTestFakeButtonEvent(display, 1, 0, 0)
        elif button_down is not None:
            assert test.XTestFakeButtonEvent(display, 1, int(button_down), 0)
        x.XSync(display, 0)
    finally:
        x.XCloseDisplay(display)


def x11_client_windows(pids, bounds):
    """Find the actual Zenity client windows on the private Xvfb root."""
    import ctypes as C

    x = C.CDLL("libX11.so.6")
    D, W, I = C.c_void_p, C.c_ulong, C.c_int
    windows = C.POINTER(W)
    x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [C.c_char_p], D
    x.XCloseDisplay.argtypes = [D]
    x.XDefaultRootWindow.argtypes, x.XDefaultRootWindow.restype = [D], W
    x.XQueryTree.argtypes = [D, W, C.POINTER(W), C.POINTER(W),
                             C.POINTER(windows), C.POINTER(C.c_uint)]
    x.XQueryTree.restype = I
    x.XGetGeometry.argtypes = [D, W, C.POINTER(W), C.POINTER(I), C.POINTER(I),
                               *([C.POINTER(C.c_uint)] * 4)]
    x.XGetGeometry.restype = I
    x.XFree.argtypes = [D]
    display = x.XOpenDisplay(None)
    assert display, "The private X11 display is unavailable."
    children, count = windows(), C.c_uint()
    try:
        root, parent = W(), W()
        assert x.XQueryTree(display, x.XDefaultRootWindow(display), C.byref(root),
                            C.byref(parent), C.byref(children), C.byref(count))
        matches = {}
        for index in range(count.value):
            window = children[index]
            left, top = I(), I()
            width, height, border, depth = (C.c_uint() for _ in range(4))
            assert x.XGetGeometry(display, window, C.byref(root), C.byref(left), C.byref(top),
                                  C.byref(width), C.byref(height), C.byref(border), C.byref(depth))
            if (left.value + border.value, top.value + border.value,
                    width.value, height.value) != tuple(bounds):
                continue
            value = subprocess.run(["xprop", "-id", hex(window), "-notype", "_NET_WM_PID"],
                                   capture_output=True, text=True, check=True, timeout=5).stdout.strip()
            prefix, _, pid = value.partition(" = ")
            if prefix == "_NET_WM_PID" and pid.isdecimal() and int(pid) in pids:
                assert int(pid) not in matches, "The test app has multiple client windows."
                matches[int(pid)] = window
        assert set(matches) == set(pids), matches
        return matches
    finally:
        if children:
            x.XFree(children)
        x.XCloseDisplay(display)


def test_x11_forged_window_pid(server, pid, launch, project, verifier, metrics):
    """Reject false placement after a real X11 window property change."""
    grant(server, pid)
    observed = observation(server)
    control = checkbox_target(observed)
    review = checked(server, "POST", "/operations",
                     checkbox_call(observed, control, not control["checked"]))
    assert review["pending_confirmation"]
    overlay = launch("--text-info", "--filename=" + str(project / "README.md"),
                     "--checkbox=" + (project / "README.md").name)
    try:
        deadline = time.monotonic() + 10
        while True:
            rows = verifier.list_windows()["windows"]
            matches = [row for row in rows if row["process"]["pid"] == overlay.pid]
            if len(matches) == 1:
                break
            if time.monotonic() >= deadline:
                raise AssertionError("The second native window did not appear.")
            time.sleep(0.05)
        assert tuple(matches[0]["bounds"]) == tuple(observed["window"]["bounds"])
        windows = x11_client_windows((pid, overlay.pid), observed["window"]["bounds"])

        def set_pid(window, owner):
            subprocess.run(["xprop", "-id", hex(window), "-f", "_NET_WM_PID", "32c",
                            "-set", "_NET_WM_PID", str(owner)], check=True, timeout=5)

        count = len(server.agent.snapshot_mgr.desktop_action_history())
        try:
            # Exchange the two actual process IDs. The upper window now
            # declares ownership by the lower window's process.
            set_pid(windows[pid], overlay.pid)
            set_pid(windows[overlay.pid], pid)
            result = approve(server, review)
            assert result["task_state"] == "failed", result
            assert len(server.agent.snapshot_mgr.desktop_action_history()) == count
        finally:
            set_pid(windows[pid], pid)
            set_pid(windows[overlay.pid], overlay.pid)
    finally:
        overlay.terminate()
        overlay.wait(timeout=5)
    assert independent_checkbox(verifier, pid, control) is control["checked"]
    metrics["forged_x11_pid_rejected"] = True


def test_blocked_observation_cannot_arm(server, pid, launch, project, verifier, metrics):
    """Require a new observation after an overlap ends."""
    from emberos.native_observation import ObservationError

    overlay = launch("--text-info", "--filename=" + str(project / "README.md"),
                     "--checkbox=" + (project / "README.md").name)
    try:
        choose(server, overlay.pid)
        grant(server, pid)
        blocked = observation(server)
        assert blocked["placement"] == "blocked" and not blocked["checkbox_execution"]
        control = next(item for item in blocked["controls"] if type(item.get("checked")) is bool)
    finally:
        overlay.terminate()
        overlay.wait(timeout=5)
    scope = server.agent.tools.desktop
    try:
        scope._call("prepare_checkbox", observation_id=blocked["observation_id"],
                    control_id=control["control_id"], checked=not control["checked"],
                    expires=time.monotonic() + 10)
    except ObservationError as exc:
        assert "does not permit" in str(exc), str(exc)
    else:
        raise AssertionError("The blocked observation armed an action.")
    finally:
        scope.close()
    assert independent_checkbox(verifier, pid, control) is control["checked"]
    metrics["blocked_observation_rejected_after_clearance"] = True


def test_x11_held_button_blocks_action(server, pid, verifier, metrics):
    """Reject an action while a pointer button is already down."""
    grant(server, pid)
    observed = observation(server)
    control = checkbox_target(observed)
    review = checked(server, "POST", "/operations",
                     checkbox_call(observed, control, not control["checked"]))
    assert review["pending_confirmation"]
    count = len(server.agent.snapshot_mgr.desktop_action_history())
    x11_takeover(observed, button_down=True)
    try:
        result = approve(server, review)
        assert result["task_state"] == "failed", result
        assert len(server.agent.snapshot_mgr.desktop_action_history()) == count
    finally:
        x11_takeover(observed, button_down=False)
    assert independent_checkbox(verifier, pid, control) is control["checked"]
    metrics["held_pointer_button_rejected"] = True


def independent_checkbox(observer, pid, target):
    rows = observer.list_windows()["windows"]
    matches = [row for row in rows if row["process"]["pid"] == pid]
    assert len(matches) == 1
    observer.grant(matches[0]["window_id"])
    fresh = checkbox_target(observer.observe())
    assert tuple(fresh["bounds"]) == tuple(target["bounds"]) and fresh["label"] == target["label"]
    return fresh["checked"]


def prepared_record(journal, pending):
    deadline = time.monotonic() + 5
    while not pending.done() and time.monotonic() < deadline:
        try:
            records = journal._desktop_records()
        except FileNotFoundError:
            continue  # The completed action can remove its atomic intent.
        if records and records[-1]["state"] == "prepared":
            return records[-1]
        time.sleep(0.001)
    return None


def local_cli(server, root):
    client = root / "client"
    for name in ("emberos", "use_cases"):
        shutil.copytree(ROOT / name, client / name, ignore=shutil.ignore_patterns("__pycache__"))
    (client / "config").mkdir()
    config = json.loads((ROOT / "config" / "default.json").read_text())
    config["agent_api_port"] = server.server_port
    (client / "config" / "default.json").write_text(json.dumps(config))

    def run(*args, check=True):
        return subprocess.run([sys.executable, "-B", "-m", "emberos.cli", *args], cwd=client,
                              text=True, capture_output=True, timeout=20, check=check)

    return run


def stop_execution(server, pid, metrics, verifier, cli):
    """Stop a real approved action at the durable native dispatch boundary."""
    from emberos.snapshot import SnapshotManager

    scope = server.agent.tools.desktop
    journal = server.agent.snapshot_mgr
    # An effect can settle before a concurrent Stop. Only try again after a
    # new observation and a new approval of the actual opposite state.
    for _ in range(3):
        grant(server, pid)
        observed = observation(server)
        control = checkbox_target(observed)
        review = checked(server, "POST", "/operations",
                         checkbox_call(observed, control, not control["checked"]))
        helper = scope._process
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(approve, server, review)
            prepared = prepared_record(journal, pending)
            if prepared is None:
                result = pending.result(timeout=10)
                assert result["task_state"] == "completed", result
                continue
            try:
                helper.send_signal(signal.SIGSTOP)
                state = checked(server, "GET", "/task-status")
                if state["busy"]:
                    start = time.monotonic()
                    code, _ = request(server, "POST", "/control", {
                        "action": "interrupt", "request_id": state["request_id"],
                        "generation": state["generation"]})
                    metrics["action_stop_ack_ms"] = round((time.monotonic() - start) * 1000, 2)
                    assert code in (200, 409)
                else:
                    code = 409
            finally:
                if helper.poll() is None:
                    try:
                        helper.send_signal(signal.SIGCONT)
                    except ProcessLookupError:
                        pass
            result = pending.result(timeout=10)
        records = journal.desktop_action_history()
        newest = records[0]
        assert newest["id"] == prepared["id"]
        if newest["state"] == "committed":
            assert result["task_state"] in ("completed", "stopped")
            continue
        assert code == 200 and result["task_state"] == "stopped", result
        assert newest["state"] == "uncertain", newest
        assert result["progress"]["exceptions"] == 1
        assert "Review desktop action" in result["response"]
        helper.wait(timeout=5)
        assert not scope.available
        assert SnapshotManager().desktop_action_blocked()
        metrics["stop_uncertain_record"] = newest["state"]
        metrics["stop_actual_state"] = independent_checkbox(verifier, pid, control)
        grant(server, pid)
        observed = observation(server)
        assert "action_blocked" in observed
        current = checkbox_target(observed)
        result = checked(server, "POST", "/operations",
                         checkbox_call(observed, current, not current["checked"]))
        assert result["task_state"] == "failed" and not result["pending_confirmation"]
        metrics["uncertain_repeat_blocked"] = True
        code, _ = request(server, "POST", "/desktop-scope", {
            "action": "review_action", "record_id": newest["id"], "reviewed": False})
        assert code == 400
        history = json.loads(cli("desktop-scope", "actions").stdout)["records"]
        assert history[0]["id"] == newest["id"] and history[0]["state"] == "uncertain"
        reviewed = json.loads(cli("desktop-scope", "review_action", newest["id"], "--reviewed").stdout)
        assert reviewed["state"] == "reviewed"
        metrics["cli_manual_review_verified"] = True
        assert not SnapshotManager().desktop_action_blocked()
        metrics["manual_review_saved"] = True
        assert not scope.available
        return
    raise AssertionError("The isolated native action settled before all Stop attempts.")


def crash_execution(server, pid, root, metrics, verifier):
    """Kill a real service with a prepared action and recover its journal."""
    import select
    from http.client import HTTPException
    from types import SimpleNamespace
    from emberos.snapshot import SnapshotManager

    bootstrap = """
from pathlib import Path
import sys
from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config
from emberos.request_control import AgentServer
from emberos.service import AgentAPIHandler

root = Path(sys.argv[1])
snapshot.BACKUP_DIR = root / "journal"
agent = EmberAgent(Config(memory_db_path=str(root / "crash-memory.db"),
                          model_pack_dir=str(root / "absent-models"),
                          model_path=str(root / "absent.gguf")))
server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, agent)
print(server.server_port, flush=True)
server.serve_forever()
"""
    journal = server.agent.snapshot_mgr
    for _ in range(3):
        child = subprocess.Popen([sys.executable, "-B", "-c", bootstrap, str(root)],
                                 cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        prepared = None
        try:
            assert select.select([child.stdout], [], [], 10)[0]
            port = int(child.stdout.readline())
            endpoint = SimpleNamespace(server_port=port, server_address=("127.0.0.1", port))
            grant(endpoint, pid)
            # The remote service returns its real observation result in the
            # approved response and history. The original test server has no
            # access to the child agent's in-process outcome list.
            review = preview(endpoint)
            result = approve(endpoint, review)
            assert result["task_state"] == "completed", result
            history = checked(endpoint, "GET", "/history")["records"]
            evidence = next(json.loads(row["tool_calls"])["result"] for row in reversed(history)
                            if row["role"] == "tool_result" and row["tool_calls"])
            control = checkbox_target(evidence)
            review = checked(endpoint, "POST", "/operations",
                             checkbox_call(evidence, control, not control["checked"]))
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(approve, endpoint, review)
                prepared = prepared_record(journal, pending)
                if prepared is not None:
                    child.send_signal(signal.SIGSTOP)
                    helpers = set()
                    for task in (Path("/proc") / str(child.pid) / "task").iterdir():
                        try:
                            helpers.update((task / "children").read_text().split())
                        except FileNotFoundError:
                            pass
                    child.kill()
                    child.wait(timeout=5)
                    assert helpers, "No native helper was visible at the prepared boundary."
                    deadline = time.monotonic() + 5
                    while helpers and time.monotonic() < deadline:
                        for helper in tuple(helpers):
                            path = Path("/proc") / helper / "stat"
                            try:
                                if path.read_text().rsplit(")", 1)[1].split()[0] in ("Z", "X"):
                                    helpers.remove(helper)
                            except FileNotFoundError:
                                helpers.remove(helper)
                        if helpers:
                            time.sleep(0.02)
                    assert not helpers, "The native helper did not exit after the service crash."
                    metrics["crash_helper_exited"] = True
                try:
                    result = pending.result(timeout=10)
                except (OSError, HTTPException):
                    assert prepared is not None
                else:
                    assert result["task_state"] == "completed", result
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()
        if prepared is None:
            continue
        records = SnapshotManager()._desktop_records()
        if records[-1]["state"] == "committed":
            continue
        assert records[-1]["id"] == prepared["id"] and records[-1]["state"] == "prepared"
        metrics["crash_prepared_record"] = records[-1]["state"]
        assert SnapshotManager().desktop_action_blocked()
        recovered = checked(server, "POST", "/desktop-scope", {"action": "actions"})["scope"]["records"][0]
        assert recovered["id"] == prepared["id"] and recovered["state"] == "uncertain"
        metrics["crash_reconciled_state"] = recovered["state"]
        metrics["crash_actual_state"] = independent_checkbox(verifier, pid, control)
        review = checked(server, "POST", "/desktop-scope", {
            "action": "review_action", "record_id": recovered["id"], "reviewed": True})
        assert review["scope"]["state"] == "reviewed"
        assert not SnapshotManager().desktop_action_blocked()
        return
    raise AssertionError("All isolated desktop actions settled before the process crash.")


def journal_write_failure(server, pid, metrics, verifier):
    """Deny a real journal result write after a durable intent."""
    journal = server.agent.snapshot_mgr
    original_mode = stat.S_IMODE(journal.root.stat().st_mode)
    for _ in range(3):
        grant(server, pid)
        observed = observation(server)
        control = checkbox_target(observed)
        review = checked(server, "POST", "/operations",
                         checkbox_call(observed, control, not control["checked"]))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(approve, server, review)
            prepared = prepared_record(journal, pending)
            if prepared is None:
                assert pending.result(timeout=10)["task_state"] == "completed"
                continue
            try:
                journal.root.chmod(0o500)
                assert not os.access(journal.root, os.W_OK), "The disposable journal is still writable."
                result = pending.result(timeout=10)
            finally:
                journal.root.chmod(original_mode)
        if result["task_state"] == "completed":
            continue
        assert result["task_state"] == "failed", result
        record = server.agent._outcomes[-1]
        assert record["status"] == "uncertain", record
        assert record["result"]["id"] == prepared["id"]
        assert "could not be saved" in record["result"]["detail"]
        assert journal.desktop_action_blocked()
        durable = journal._desktop_records()[-1]
        assert durable["id"] == prepared["id"] and durable["state"] == "prepared"
        metrics["failed_result_write_intent"] = durable["state"]
        metrics["failed_result_write_actual_state"] = independent_checkbox(verifier, pid, control)
        recovered = checked(server, "POST", "/desktop-scope", {"action": "actions"})["scope"]["records"][0]
        assert recovered["state"] == "uncertain"
        reviewed = checked(server, "POST", "/desktop-scope", {
            "action": "review_action", "record_id": recovered["id"], "reviewed": True})
        assert reviewed["scope"]["state"] == "reviewed"
        assert not journal.desktop_action_blocked()
        metrics["failed_result_write_reviewed"] = True
        return
    raise AssertionError("The isolated native action settled before all journal failure attempts.")


def execution_checks(server, pid, launch_linux, metrics, launch, project, root, expiry):
    from emberos.policy import PolicyError, digest
    from emberos.observation_worker import Observer
    from emberos.needle import MAX_TOOLS, schemas

    verifier = Observer()
    scope = server.agent.tools.desktop
    grant(server, pid)
    tools = lambda: {item["name"]: item for item in checked(server, "GET", "/capabilities")["capabilities"]}
    assert "set_desktop_checkbox" not in tools()
    first = observation(server)
    control = checkbox_target(first)
    name = "set_desktop_checkbox"
    desired = not control["checked"]
    payload = checkbox_call(first, control, desired)
    schema = tools()[name]
    assert schema["effect"] == "effect" and schema["approval_required"]
    assert schema["parameters"]["observation_id"]["enum"] == [first["observation_id"]]
    assert control["control_id"] in schema["parameters"]["control_id"]["enum"]
    offered = list(tools().values())
    largest = sorted(offered, key=lambda tool: len(json.dumps(schemas([tool]), separators=(",", ":"))),
                     reverse=True)[:MAX_TOOLS]
    metrics["registered_tools"] = len(offered)
    metrics["max_needle_offer_bytes"] = len(json.dumps(schemas(largest), separators=(",", ":")).encode())
    assert metrics["max_needle_offer_bytes"] <= 16384
    unchanged = checked(server, "POST", "/operations", checkbox_call(first, control, control["checked"]))
    assert unchanged["task_state"] == "failed" and not unchanged["pending_confirmation"]
    other = next((item for item in first["controls"] if item["control_id"] != control["control_id"]
                  and item["control_id"] not in schema["parameters"]["control_id"]["enum"]), None)
    if other is not None:
        outside = checked(server, "POST", "/operations", checkbox_call(first, other, desired))
        assert outside["task_state"] == "failed" and not outside["pending_confirmation"]
        metrics["outside_offer_rejected"] = True
    args = payload["steps"][0]["params"]
    direct = server.agent.tools.execute_tool(name, args, source="direct")
    assert not direct.success and "approval" in direct.error
    try:
        server.agent.tools.get_tool(name).func(**args)
    except PolicyError:
        pass
    else:
        raise AssertionError("The registered effect bypassed approval.")

    review = checked(server, "POST", "/operations", payload)
    assert review["pending_confirmation"] and "Exact checkbox" in review["response"]
    start = time.monotonic()
    result = approve(server, review)
    assert result["task_state"] == "completed", result
    metrics["approved_checkbox_ms"] = round((time.monotonic() - start) * 1000, 2)
    outcome = server.agent._outcomes[-1]
    assert outcome["status"] == "settled", outcome
    record = outcome["result"]
    assert record["state"] == "committed"
    assert record["authorization"]["request_id"] == result["request_id"]
    assert record["authorization"]["generation"] == result["generation"]
    assert record["authorization"]["plan_digest"] == digest({"tool": name, "params": args})
    assert record["authorization"]["target_digest"] == digest(record["before"])
    assert record["before"]["target"] == control
    assert record["after"]["target"]["checked"] is desired
    assert record["after"]["observation_id"] != first["observation_id"]
    assert "set_desktop_checkbox" not in tools()
    metrics["verified_checkbox_state"] = record["after"]["target"]["checked"]
    records = checked(server, "POST", "/desktop-scope", {"action": "actions"})["scope"]["records"]
    assert records[0] == record
    stale = checked(server, "POST", "/operations", payload)
    assert stale["task_state"] == "failed" and not stale["pending_confirmation"]
    metrics["stale_action_rejected"] = True

    second = observation(server)
    current = checkbox_target(second)
    assert current["checked"] is desired
    assert current["bounds"] == control["bounds"]
    assert current["label"] == control["label"]
    assert independent_checkbox(verifier, pid, control) is desired
    if launch_linux:
        # The actual native worker arms its input guard before the journal
        # write. Deliver an XInput event at that exact protocol boundary.
        armed = scope._call("prepare_checkbox", observation_id=second["observation_id"],
                            control_id=current["control_id"], checked=not desired,
                            expires=time.monotonic() + 10)
        x11_takeover(second)
        response = scope._call("execute_checkbox", ticket=armed["ticket"])
        assert response["state"] == "aborted", response
        metrics["native_input_takeover"] = response["detail"]
        grant(server, pid)
        second = observation(server)
        current = checkbox_target(second)
        assert current["checked"] is desired

    review = checked(server, "POST", "/operations", checkbox_call(second, current, not desired))
    assert review["pending_confirmation"]
    checked(server, "POST", "/desktop-scope", {"action": "revoke"})
    code, _ = request(server, "POST", "/approval", {
        "decision": "approve", "approval_id": review["approval_id"],
        "preview_request_id": review["request_id"], "preview_generation": review["generation"]})
    assert code == 409
    metrics["revoked_action_rejected"] = True

    grant(server, pid)
    second = observation(server)
    current = checkbox_target(second)
    assert current["checked"] is desired
    review = checked(server, "POST", "/operations", checkbox_call(second, current, not desired))
    assert review["pending_confirmation"]
    result = approve(server, review)
    assert result["task_state"] == "completed", result
    third = observation(server)
    assert checkbox_target(third)["checked"] is control["checked"]
    metrics["fresh_reverse_action_verified"] = True
    if launch_linux:
        proc = Path("/proc") / str(scope._process.pid)
        def ticks():
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            return int(fields[11]) + int(fields[12])
        before = ticks()
        idle_start = time.monotonic()
        time.sleep(1)
        metrics["helper_idle_ms"] = round((time.monotonic() - idle_start) * 1000, 2)
        metrics["helper_idle_ticks"] = ticks() - before
        metrics["ticks_per_second"] = os.sysconf("SC_CLK_TCK")
        metrics["helper_peak_rss_kib"] = int(next(
            line.split()[1] for line in (proc / "status").read_text().splitlines()
            if line.startswith("VmHWM:")))
        current = checkbox_target(third)
        review = checked(server, "POST", "/operations", checkbox_call(third, current, not current["checked"]))
        assert review["pending_confirmation"]
        overlay = launch("--text-info", "--filename=" + str(project / "README.md"),
                         "--checkbox=" + (project / "README.md").name)
        try:
            deadline = time.monotonic() + 10
            while not any(row["process"]["pid"] == overlay.pid for row in verifier.list_windows()["windows"]):
                if time.monotonic() >= deadline:
                    raise AssertionError("The second native window did not appear.")
                time.sleep(0.05)
            count = len(server.agent.snapshot_mgr.desktop_action_history())
            result = approve(server, review)
            assert result["task_state"] == "failed", result
            assert len(server.agent.snapshot_mgr.desktop_action_history()) == count
            metrics["overlapping_action_rejected"] = True
        finally:
            overlay.terminate()
            overlay.wait(timeout=5)
        assert independent_checkbox(verifier, pid, current) is current["checked"]
        test_x11_forged_window_pid(server, pid, launch, project, verifier, metrics)
        test_blocked_observation_cannot_arm(server, pid, launch, project, verifier, metrics)
        test_x11_held_button_blocks_action(server, pid, verifier, metrics)
        grant(server, pid)
        third = observation(server)
        current = checkbox_target(third)
        review = checked(server, "POST", "/operations", checkbox_call(third, current, not current["checked"]))
        assert review["pending_confirmation"]
        x11_takeover(third, click=True)
        deadline = time.monotonic() + 5
        while independent_checkbox(verifier, pid, current) is current["checked"]:
            if time.monotonic() >= deadline:
                raise AssertionError("The native checkbox did not receive the test input.")
            time.sleep(0.02)
        count = len(server.agent.snapshot_mgr.desktop_action_history())
        result = approve(server, review)
        assert result["task_state"] == "failed", result
        assert len(server.agent.snapshot_mgr.desktop_action_history()) == count
        assert independent_checkbox(verifier, pid, current) is not current["checked"]
        metrics["changed_checkbox_rejected"] = True
        stop_execution(server, pid, metrics, verifier, local_cli(server, root))
        crash_execution(server, pid, root, metrics, verifier)
        journal_write_failure(server, pid, metrics, verifier)
    if expiry:
        grant(server, pid)
        expired = observation(server)
        current = checkbox_target(expired)
        review = checked(server, "POST", "/operations",
                         checkbox_call(expired, current, not current["checked"]))
        assert review["pending_confirmation"]
        start = time.monotonic()
        time.sleep(expired["valid_for_seconds"] + 0.1)
        result = approve(server, review)
        assert result["task_state"] == "failed", result
        assert independent_checkbox(verifier, pid, current) is current["checked"]
        metrics["action_expiry_seconds"] = round(time.monotonic() - start, 2)


def native_checks(pid, protected_pid, launch_linux, expiry, execute):
    from emberos import snapshot
    from emberos.agent import EmberAgent
    from emberos.config import Config
    from emberos.native_observation import LinuxAccessibility, ObservationError
    from emberos.request_control import AgentServer
    from emberos.policy import PolicyError
    from emberos.service import AgentAPIHandler

    with tempfile.TemporaryDirectory(prefix="ember-native-data-") as temp:
        root = Path(temp).resolve()
        project = root / "project"
        project.mkdir()
        shutil.copy2(ROOT / "README.md", project / "README.md")
        os.environ["EMBEROS_RUNTIME_DIR"] = str(root / "api")
        snapshot.BACKUP_DIR = root / "journal"
        apps = []

        def launch(*args):
            child = subprocess.Popen(["zenity", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            apps.append(child)
            return child

        app = None
        if launch_linux:
            if execute:
                app = launch("--text-info", "--filename=" + str(project / "README.md"),
                             "--checkbox=" + (project / "README.md").name)
            else:
                app = launch("--file-selection", "--filename=" + str(project / "README.md"))
            pid = app.pid
        agent = EmberAgent(Config(memory_db_path=str(root / "memory.db"),
                                  model_pack_dir=str(root / "absent-models"),
                                  model_path=str(root / "absent.gguf")))
        server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, agent)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        scope = agent.tools.desktop
        metrics = {"platform": platform.platform(), "python": platform.python_version()}
        if hasattr(os, "sched_getaffinity"):
            import resource
            metrics["cpu_cores"] = len(os.sched_getaffinity(0))
            metrics["address_limit_bytes"] = resource.getrlimit(resource.RLIMIT_AS)[0]
        try:
            if execute:
                execution_checks(server, pid, launch_linux, metrics, launch, project, root, expiry)
                assert agent.bitnet._proc is None
                metrics["model_child_processes"] = 0
                print(json.dumps(metrics, indent=2), flush=True)
                return
            descriptors = checked(server, "GET", "/capabilities")["capabilities"]
            assert "observe_desktop" not in {item["name"] for item in descriptors}
            start = time.monotonic()
            row = grant(server, pid)
            metrics["list_and_grant_ms"] = round((time.monotonic() - start) * 1000, 2)
            descriptors = checked(server, "GET", "/capabilities")["capabilities"]
            schema = next(item for item in descriptors if item["name"] == "observe_desktop")
            assert schema["effect"] == "read" and schema["approval_required"]
            identity = agent._identity()
            _, _, decision = agent.tools.decision("observe_desktop", {}, identity, "direct")
            assert decision == "preview"
            unapproved = agent.tools.execute_tool("observe_desktop", {}, identity=identity, source="direct")
            assert not unapproved.success and "approval" in unapproved.error
            try:
                agent.tools.get_tool("observe_desktop").func()
            except PolicyError:
                pass
            else:
                raise AssertionError("The registered callable bypassed the approval.")
            metrics["unapproved_direct_read_rejected"] = True
            start = time.monotonic()
            first = observation(server)
            metrics["preview_and_observe_ms"] = round((time.monotonic() - start) * 1000, 2)
            assert first["window"]["window_id"] == row["window_id"]
            assert first["window"]["process"] == row["process"]
            target = first["controls"][0]
            metrics["controls"] = len(first["controls"])
            metrics["complete"] = first["complete"]
            metrics["placement"] = first["placement"]
            metrics["helper_rss_kib"] = scope._monitor.resident_bytes() // 1024
            if sys.platform.startswith("linux"):
                proc = Path("/proc") / str(scope._process.pid)

                def ticks():
                    fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
                    return int(fields[11]) + int(fields[12])

                before = ticks()
                idle_start = time.monotonic()
                time.sleep(1)
                metrics["helper_idle_ms"] = round((time.monotonic() - idle_start) * 1000, 2)
                metrics["helper_idle_ticks"] = ticks() - before
                metrics["ticks_per_second"] = os.sysconf("SC_CLK_TCK")
                metrics["helper_peak_rss_kib"] = int(next(
                    line.split()[1] for line in (proc / "status").read_text().splitlines()
                    if line.startswith("VmHWM:")))
            start = time.monotonic()
            evidence = scope.revalidate(first["observation_id"], target["control_id"])
            metrics["revalidate_ms"] = round((time.monotonic() - start) * 1000, 2)
            assert evidence["target"] == target
            assert evidence["process"] == row["process"]
            try:
                scope.revalidate(first["observation_id"], target["control_id"])
            except ObservationError:
                metrics["consumed_observation_rejected"] = True
            else:
                raise AssertionError("A consumed observation remained available.")

            grant(server, pid)
            if expiry:
                from emberos.observation_worker import OBSERVATION_SECONDS
                first = observation(server)
                start = time.monotonic()
                time.sleep(OBSERVATION_SECONDS + 0.1)
                try:
                    scope.revalidate(first["observation_id"], first["controls"][0]["control_id"])
                except ObservationError as exc:
                    assert "expired" in str(exc)
                    metrics["observation_expiry_seconds"] = round(time.monotonic() - start, 2)
                else:
                    raise AssertionError("The expired observation remained available.")
                grant(server, pid)
            old = preview(server)
            checked(server, "POST", "/desktop-scope", {"action": "revoke"})
            code, _ = request(server, "POST", "/approval", {
                "decision": "approve", "approval_id": old["approval_id"],
                "preview_request_id": old["request_id"], "preview_generation": old["generation"]})
            assert code == 409
            assert agent.pending_confirmation is None
            metrics["revoked_preview_rejected"] = True

            grant(server, pid)
            review = preview(server)
            checked(server, "POST", "/control", {"action": "discard_preview",
                    "request_id": review["request_id"], "generation": review["generation"]})
            assert not scope.available and agent.pending_confirmation is None
            metrics["discarded_preview_revoked_scope"] = True

            grant(server, pid)
            state = checked(server, "GET", "/task-status")
            checked(server, "POST", "/new-conversation", {"generation": state["generation"]})
            assert not scope.available
            metrics["new_conversation_revoked_scope"] = True

            if launch_linux:
                grant(server, pid)
                first = observation(server)
                assert first["placement"] == "clear"
                overlay = launch("--file-selection", "--filename=" + str(project / "README.md"))
                reader = LinuxAccessibility()
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if any(reader.describe(node, window=True).pid == overlay.pid for node in reader.windows()):
                        break
                    time.sleep(0.1)
                else:
                    raise RuntimeError("The second real file chooser did not appear.")
                evidence = scope.revalidate(first["observation_id"], first["controls"][0]["control_id"])
                assert evidence["placement"] == "blocked"
                metrics["overlap"] = evidence["placement"]
                overlay.terminate()
                overlay.wait(timeout=5)

                # A stopped test app cannot answer AT-SPI calls. The real
                # task control must terminate the private observation worker.
                grant(server, pid)
                helper = scope._process
                app.send_signal(signal.SIGSTOP)
                try:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pending = pool.submit(preview, server)
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            state = checked(server, "GET", "/task-status")
                            if state["busy"]:
                                break
                            time.sleep(0.01)
                        else:
                            raise RuntimeError("The native observation did not start.")
                        start = time.monotonic()
                        checked(server, "POST", "/control", {
                            "action": "interrupt", "request_id": state["request_id"],
                            "generation": state["generation"]})
                        metrics["stop_ack_ms"] = round((time.monotonic() - start) * 1000, 2)
                        assert pending.result(timeout=10)["task_state"] == "stopped"
                    helper.wait(timeout=5)
                    assert not scope.available
                    metrics["stop_closed_helper"] = True
                finally:
                    app.send_signal(signal.SIGCONT)

                grant(server, pid)
                first = observation(server)
                app.terminate()
                app.wait(timeout=5)
                try:
                    scope.revalidate(first["observation_id"], first["controls"][0]["control_id"])
                except ObservationError:
                    metrics["closed_target_rejected"] = True
                else:
                    raise AssertionError("The closed target remained available.")
                protected_pid = launch("--password").pid
            if protected_pid:
                protected = choose(server, protected_pid)
                code, answer = request(server, "POST", "/desktop-scope", {
                    "action": "grant", "window_id": protected["window_id"], "non_private": True})
                assert code == 409 and "protected field" in answer["error"]
                metrics["protected_window_rejected"] = True
            if expiry:
                from emberos.desktop_observation import LIST_SECONDS
                checked(server, "POST", "/desktop-scope", {"action": "list"})
                helper = scope._process
                start = time.monotonic()
                helper.wait(timeout=LIST_SECONDS + 5)
                assert not scope.available
                metrics["list_expiry_seconds"] = round(time.monotonic() - start, 2)
            assert agent.bitnet._proc is None
            metrics["model_child_processes"] = 0
            print(json.dumps(metrics, indent=2), flush=True)
        finally:
            server.stop_for_shutdown()
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
            agent.stop()
            for child in apps:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linux", action="store_true", help="Create a private X11 and D-Bus session.")
    parser.add_argument("--isolated-desktop", action="store_true", help="Confirm an isolated test desktop.")
    parser.add_argument("--pid", type=int, help="PID of the native app with a disposable project file.")
    parser.add_argument("--protected-pid", type=int, help="PID of a native empty password dialog.")
    parser.add_argument("--launch-linux-app", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--expiry", action="store_true", help="Wait for the real observation and list limits.")
    parser.add_argument("--execute", action="store_true", help="Check an actual native checkbox in the isolated app.")
    args = parser.parse_args()
    if args.linux:
        linux_isolated(args.expiry, args.execute)
    elif args.isolated_desktop and (args.pid or (args.launch_linux_app and sys.platform.startswith("linux"))):
        native_checks(args.pid, args.protected_pid, args.launch_linux_app, args.expiry, args.execute)
    else:
        parser.error("Use --linux or an isolated desktop with --pid.")


if __name__ == "__main__":
    main()
