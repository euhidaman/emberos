"""Measure real model-free service operations in disposable source copies."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import requests

from benchmarks.metrics import environment, linux_runtime_state, process_sample, summary
from emberos.local_access import api_get, api_post

ROOT = Path(__file__).resolve().parents[1]
STARTUP_TIMEOUT = 30
REQUEST_TIMEOUT = 15
POLL_INTERVAL = 0.01


class BenchmarkError(RuntimeError):
    pass


def copy_project(root, destination):
    """Use source and public project documentation only."""
    paths = [root / "config" / "default.json", root / "CONTRIBUTING.md"]
    for package in ("emberos", "use_cases"):
        paths.extend(path for path in (root / package).rglob("*")
                     if path.suffix in (".py", ".json") and "__pycache__" not in path.parts)
    digest = hashlib.sha256()
    size = 0
    for path in sorted(paths):
        relative = path.relative_to(root)
        if path.is_symlink() or not path.is_file() or path.resolve() != root / relative:
            raise BenchmarkError("The source copy contains a redirected file.")
        data = path.read_bytes()
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        digest.update(relative.as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
        size += len(data)
    return digest.hexdigest(), size


@contextmanager
def private_runtime(root):
    """Use the product API client with a private credential directory."""
    directory = root / "runtime"
    directory.mkdir(mode=0o700)
    override = os.environ.get("EMBEROS_RUNTIME_DIR")
    os.environ["EMBEROS_RUNTIME_DIR"] = str(directory)
    try:
        yield directory
    finally:
        if override is None:
            os.environ.pop("EMBEROS_RUNTIME_DIR", None)
        else:
            os.environ["EMBEROS_RUNTIME_DIR"] = override


def child_environment(root):
    # Retain only interpreter, locale and native system settings. Do not
    # inherit proxy settings, account tokens or desktop session addresses.
    keys = ("PATH", "SystemRoot", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
            "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "LANG", "TZ", "PYTHONHASHSEED",
            "EMBEROS_RUNTIME_DIR")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update({key: value for key, value in os.environ.items() if key.startswith("LC_")})
    for key in ("TMPDIR", "TEMP", "TMP"):
        env[key] = str(root)
    home = root / "home"
    home.mkdir()
    for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "XDG_DATA_HOME",
                "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[key] = str(home)
    return env


def shutdown(process):
    forced = False
    if process.poll() is None:
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        except OSError:
            if process.poll() is None:
                forced = True
                process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            forced = True
            process.kill()
            process.wait(timeout=5)
    return process.returncode, forced


def ready(process, directory, started):
    """Wait for status after the product's authenticated listener proof."""
    deadline = started + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise BenchmarkError("The service exited before authenticated readiness.")
        tokens = list(directory.glob("api-*.token"))
        if len(tokens) == 1:
            port = int(tokens[0].stem.removeprefix("api-"))
            base = f"http://127.0.0.1:{port}"
            try:
                response = api_get(base + "/status", timeout=1)
                if response.status_code == 200:
                    status = response.json()
                    if (status["service"] != "running" or status["busy"]
                            or status["gpu_mode"] != "cpu" or status["runtime_server"] != "stopped"):
                        raise BenchmarkError("The service did not start in CPU model-free mode.")
                    return base, status
            except requests.ConnectionError:
                pass
            except requests.Timeout:
                pass
        time.sleep(POLL_INTERVAL)
    raise BenchmarkError("Authenticated service readiness timed out.")


def get(base, path):
    response = api_get(base + path, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def post(base, path, data):
    response = api_post(base + path, json=data, timeout=REQUEST_TIMEOUT)
    return response.status_code, response.json()


def read_preview(base, source):
    code, result = post(base, "/operations", {"steps": [{
        "id": "1", "depends_on": [], "tool": "read_file", "params": {"path": str(source)}
    }]})
    if code != 200 or not result.get("pending_confirmation") or result["task_state"] != "completed":
        raise BenchmarkError("The copied document did not receive its read review.")
    return result


def read_task(base, source, samples):
    started = time.monotonic()
    review = read_preview(base, source)
    samples["read_preview_ms"].append((time.monotonic() - started) * 1000)
    # The caller authorizes this exact read of the copied project document.
    code, result = post(base, "/approval", {
        "decision": "approve", "approval_id": review["approval_id"],
        "preview_request_id": review["request_id"], "preview_generation": review["generation"],
    })
    elapsed = (time.monotonic() - started) * 1000
    if (code != 200 or result["task_state"] != "completed"
            or result["response"] != "Step 1. " + source.read_text(encoding="utf-8")):
        raise BenchmarkError("The read result differs from the copied document.")
    samples["approved_read_ms"].append(elapsed)


def stop_preview(base, source, samples):
    review = read_preview(base, source)
    started = time.monotonic()
    code, _ = post(base, "/control", {"action": "discard_preview",
        "request_id": review["request_id"], "generation": review["generation"]})
    elapsed = (time.monotonic() - started) * 1000
    status = get(base, "/task-status")
    if (code != 200 or status["busy"] or status["has_preview"]
            or status["last_task"]["request_id"] != review["request_id"]
            or not status["last_task"].get("preview_discarded")):
        raise BenchmarkError("The service did not discard the exact preview.")
    samples["preview_stop_ack_ms"].append(elapsed)


def stop_submission(base, samples, counts):
    """Submit a real CPU diagnostic and race its trusted Stop control."""
    ident = uuid4().hex
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(post, base, "/operations", {"request_id": ident, "steps": [
            {"id": "1", "depends_on": [], "tool": "cpu_info", "params": {}}
        ]})
        started = time.monotonic()
        code, stop = post(base, "/cancel-submission", {"request_id": ident})
        acknowledged = (time.monotonic() - started) * 1000
        result_code, result = pending.result(timeout=REQUEST_TIMEOUT + 3)
        status = get(base, "/status")
        elapsed = (time.monotonic() - started) * 1000
    state = stop.get("state")
    if status["busy"] or status["has_preview"] or status["runtime_server"] != "stopped":
        counts["unexpected"] += 1
        raise BenchmarkError("The diagnostic did not settle.")
    if code != 200 or stop.get("request_id") != ident:
        counts["denied"] += 1
        raise BenchmarkError("The matching Stop request was denied.")
    elif state == "canceled" and result_code == 409:
        counts["before_admission"] += 1
        samples["queued_stop_ack_ms"].append(acknowledged)
    elif state == "stopping" and result_code == 200 and result.get("task_state") == "stopped":
        if status["last_task"]["request_id"] != ident or status["last_task"]["task_state"] != "stopped":
            raise BenchmarkError("The stopped diagnostic identity does not match.")
        counts["active"] += 1
        samples["active_stop_ack_ms"].append(acknowledged)
        samples["active_stop_to_observed_quiescence_ms"].append(elapsed)
    elif state == "ended" and result_code == 200 and result.get("task_state") == "completed":
        counts["already_ended"] += 1
    else:
        counts["unexpected"] += 1
        raise BenchmarkError("The Stop result and task state disagree.")


def model_free_request(base, source, samples):
    """Approve only a typed summary of the copied public project resource."""
    code, review = post(base, "/operations", {"steps": [{
        "id": "1", "depends_on": [], "tool": "summarize_file", "params": {"path": str(source)}
    }]})
    if code != 200 or not review.get("pending_confirmation"):
        raise BenchmarkError("The summary request did not receive its review.")
    started = time.monotonic()
    code, result = post(base, "/approval", {
        "decision": "approve", "approval_id": review["approval_id"],
        "preview_request_id": review["request_id"], "preview_generation": review["generation"],
    })
    elapsed = (time.monotonic() - started) * 1000
    if (code != 200 or result.get("task_state") != "failed"
            or "No compatible local model pack is available." not in result.get("response", "")
            or result.get("pending_confirmation") or get(base, "/status")["runtime_server"] != "stopped"):
        raise BenchmarkError("Absent inference did not stop the approved summary.")
    samples["missing_model_denial_ms"].append(elapsed)


@contextmanager
def attempt(samples, attempted, failures, *names):
    before = {name: len(samples[name]) for name in names}
    attempted.update(names)
    try:
        yield
    except BaseException:
        for name in names:
            if len(samples[name]) == before[name]:
                failures[name] += 1
        raise


def run_once(destination, samples, counts, warm_samples, idle_seconds,
             attempted=None, failures=None, cleanup=None):
    attempted = Counter() if attempted is None else attempted
    failures = Counter() if failures is None else failures
    cleanup = Counter() if cleanup is None else cleanup
    copied_digest, source_bytes = copy_project(ROOT, destination)
    config_path = destination / "config" / "default.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    # Let the actual listener choose an unused port. No existing service is used.
    config["agent_api_port"] = 0
    config_path.write_text(json.dumps(config), encoding="utf-8")
    source = destination / "CONTRIBUTING.md"
    result = {"source_sha256": copied_digest, "source_bytes": source_bytes}
    with private_runtime(destination) as directory:
        env = child_environment(destination)
        command = [sys.executable, "-I", "-B", "-c",
                   "import sys, signal; sys.path.insert(0, '.'); "
                   "signal.signal(signal.SIGBREAK, signal.default_int_handler) "
                   "if hasattr(signal, 'SIGBREAK') else None; "
                   "from emberos.service import run_standalone; run_standalone()"]
        started = time.monotonic()
        try:
            process = subprocess.Popen(command, cwd=destination, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       start_new_session=os.name != "nt",
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        except OSError:
            attempted["startup_to_authenticated_ready_ms"] += 1
            failures["startup_to_authenticated_ready_ms"] += 1
            raise
        try:
            with attempt(samples, attempted, failures, "startup_to_authenticated_ready_ms"):
                base, status = ready(process, directory, started)
                samples["startup_to_authenticated_ready_ms"].append((time.monotonic() - started) * 1000)
            with attempt(samples, attempted, failures, "idle_cpu_seconds_per_second", "idle_rss_bytes"):
                before = process_sample(process.pid)
                idle_start = time.monotonic()
                time.sleep(idle_seconds)
                after = process_sample(process.pid)
                idle_elapsed = time.monotonic() - idle_start
                if before["cpu_seconds"] is not None and after["cpu_seconds"] is not None:
                    samples["idle_cpu_seconds_per_second"].append(
                        (after["cpu_seconds"] - before["cpu_seconds"]) / idle_elapsed)
                if after["rss_bytes"] is not None:
                    samples["idle_rss_bytes"].append(after["rss_bytes"])
            result["idle_runtime_state"] = linux_runtime_state(process.pid)
            peaks = [p for p in (before["peak_rss_bytes"], after["peak_rss_bytes"],
                                  before["rss_bytes"], after["rss_bytes"]) if p is not None]
            for _ in range(warm_samples):
                with attempt(samples, attempted, failures, "warm_authenticated_status_ms"):
                    started = time.monotonic()
                    status = get(base, "/status")
                    if status["busy"] or status["runtime_server"] != "stopped":
                        raise BenchmarkError("The model-free service is not idle.")
                    samples["warm_authenticated_status_ms"].append((time.monotonic() - started) * 1000)
                with attempt(samples, attempted, failures, "read_preview_ms", "approved_read_ms"):
                    read_task(base, source, samples)
                with attempt(samples, attempted, failures, "preview_stop_ack_ms"):
                    stop_preview(base, source, samples)
                counts["attempted"] += 1
                stop_submission(base, samples, counts)
                current = process_sample(process.pid)
                peaks.extend(p for p in (current["peak_rss_bytes"], current["rss_bytes"]) if p is not None)
            with attempt(samples, attempted, failures, "missing_model_denial_ms"):
                model_free_request(base, source, samples)
            with attempt(samples, attempted, failures, "observed_peak_service_rss_bytes"):
                final = process_sample(process.pid)
                peaks.extend(p for p in (final["peak_rss_bytes"], final["rss_bytes"]) if p is not None)
                if peaks:
                    samples["observed_peak_service_rss_bytes"].append(max(peaks))
            result["peak_method"] = "native high-water mark" if final["peak_rss_bytes"] is not None else "sampled RSS"
            result["final_model_state"] = get(base, "/status")["runtime_server"]
            result["final_runtime_state"] = linux_runtime_state(process.pid)
            for state in (result["idle_runtime_state"], result["final_runtime_state"]):
                if state and (state["mapped_prefixes"] or state["direct_children"]):
                    raise BenchmarkError("The idle service retained a native model library or child.")
        finally:
            result["service_exit_code"], forced = shutdown(process)
            result["tokens_after_exit"] = len(list(directory.glob("api-*.token")))
            cleanup["exits"] += 1
            cleanup["forced"] += int(forced)
            cleanup["nonzero_exits"] += int(result["service_exit_code"] != 0)
            cleanup["remaining_tokens"] += result["tokens_after_exit"]
        if result["service_exit_code"] != 0 or result["tokens_after_exit"] or forced:
            raise BenchmarkError("The disposable service did not close cleanly.")
    result["runtime_data_bytes"] = sum(path.stat().st_size for name in ("data", "logs")
                                       for path in (destination / name).rglob("*") if path.is_file())
    return result


METRICS = ("startup_to_authenticated_ready_ms", "warm_authenticated_status_ms", "read_preview_ms",
           "approved_read_ms", "preview_stop_ack_ms", "queued_stop_ack_ms", "active_stop_ack_ms",
           "active_stop_to_observed_quiescence_ms", "missing_model_denial_ms",
           "idle_cpu_seconds_per_second", "idle_rss_bytes", "observed_peak_service_rss_bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cold-runs", type=int, default=5)
    parser.add_argument("--warm-samples", type=int, default=10)
    parser.add_argument("--idle-seconds", type=float, default=1)
    args = parser.parse_args()
    if not (1 <= args.cold_runs <= 100 and 1 <= args.warm_samples <= 100
            and 0.1 <= args.idle_seconds <= 60):
        parser.error("Use 1 to 100 runs or samples and 0.1 to 60 idle seconds.")
    samples = {name: [] for name in METRICS}
    counts = Counter()
    attempted, failures, cleanup = Counter(), Counter(), Counter()
    runs = []
    errors = Counter()
    for _ in range(args.cold_runs):
        with tempfile.TemporaryDirectory(prefix="emberos-eval-") as folder:
            try:
                runs.append(run_once(Path(folder).resolve(), samples, counts,
                                     args.warm_samples, args.idle_seconds,
                                     attempted, failures, cleanup))
            except (BenchmarkError, requests.RequestException, OSError, ValueError, KeyError,
                    subprocess.SubprocessError) as exc:
                # Do not print exception text, URLs, response bodies or private paths.
                errors[str(exc) if isinstance(exc, BenchmarkError) else type(exc).__name__] += 1
    expected = args.cold_runs * args.warm_samples
    counts["unclassified"] = counts["attempted"] - sum(counts[name] for name in
        ("active", "before_admission", "already_ended", "denied", "unexpected"))
    conditional = ("queued_stop_ack_ms", "active_stop_ack_ms", "active_stop_to_observed_quiescence_ms")
    for name in conditional:
        attempted[name] = len(samples[name])
    metrics = {name: {**summary(values, failures[name]), "attempted": attempted[name],
                      "unavailable": attempted[name] - len(values) - failures[name]}
               for name, values in samples.items()}
    report = {
        "environment": environment(ROOT), "model": None, "gpu_mode": "cpu",
        "cold_condition": "new process and data; operating system cache uncontrolled",
        "warm_condition": "same service process; authenticated request and response",
        "requested_cold_runs": args.cold_runs, "completed_cold_runs": len(runs),
        "requested_warm_samples": expected, "idle_interval_seconds": args.idle_seconds,
        "failures": dict(errors), "stop_outcomes": dict(counts), "cleanup": dict(cleanup),
        "metrics": metrics,
        "source": runs[0] if runs else None,
        "observed_idle_model_states": dict(Counter(run["final_model_state"] for run in runs)),
        "native_runtime_samples": sum(run["idle_runtime_state"] is not None
                                      for run in runs) + sum(run["final_runtime_state"] is not None for run in runs),
        "runtime_data_bytes": summary([run["runtime_data_bytes"] for run in runs]),
        "network_attempts": None, "physical_input": None, "speech_interruption": None,
        "first_inference": None, "language_task_success": None,
    }
    print(json.dumps(report, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
