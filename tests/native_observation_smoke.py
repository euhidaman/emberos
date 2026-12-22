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
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def linux_isolated(expiry):
    """Start a private X11 display and a new local accessibility session."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("The private Xvfb test requires Linux.")
    import resource
    import select

    tools = {name: shutil.which(name) for name in ("Xvfb", "xauth", "dbus-run-session", "zenity")}
    if not all(tools.values()):
        raise RuntimeError("Install the local Xvfb, xauth, D-Bus and Zenity packages.")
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


def native_checks(pid, protected_pid, launch_linux, expiry):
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
            metrics["cpu_cores"] = len(os.sched_getaffinity(0))
        try:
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
    args = parser.parse_args()
    if args.linux:
        linux_isolated(args.expiry)
    elif args.isolated_desktop and (args.pid or (args.launch_linux_app and sys.platform.startswith("linux"))):
        native_checks(args.pid, args.protected_pid, args.launch_linux_app, args.expiry)
    else:
        parser.error("Use --linux or an isolated desktop with --pid.")


if __name__ == "__main__":
    main()
