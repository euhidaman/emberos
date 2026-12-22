"""Propose one action with the pinned offline Cactus CPU runtime."""
from dataclasses import dataclass
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

from emberos.config import Config, available_cpus
from emberos.model_catalog import (MIB, ModelError, checked_file, ensure_directory, load_catalog,
                                   native_arch, read_json_file, regular_file, require_disk_space, _identity)
from emberos.model_packs import memory_capacity_mib
from emberos.model_process import bounded_command, supervise
from emberos.model_runtime import check_native_binary
from emberos.platform_runtime import background_process_flags, protect_runtime_directory, rename_no_replace
from emberos.policy import PolicyError, digest, parse_json

MANIFEST = Path(__file__).with_name("needle_runtimes.json")
MANIFEST_SHA256 = "d603cff92d5e910a6e4fda6f6abe2c0859e4f42fbf97d7b72a0f7ea31dda6d67"
WORKER = Path(__file__).with_name("needle_worker.py")
WORKER_SHA256 = "a6aeee87b2c0c2857eb4f043db801080f95eefa2d6fa0e63041ecbbe7b41d58c"
MAX_TOOLS = 6
MAX_CAPABILITIES = 256
MAX_REQUEST_BYTES = 2048
MAX_FRAME_BYTES = 262144
MAX_RESPONSE_BYTES = 131072
MAX_MEMORY_MIB = 768
MIN_CONFIDENCE = 0.60
UNCERTAIN = "I could not verify a single action. Can you specify the action and its target?"
CONTEXT_REQUIRED = ("Needle 3 can propose one action from a single request. "
                    "Use a verified local text model for conversation context or documents. "
                    "Use New conversation while idle for an independent Needle request.")


@dataclass(frozen=True)
class RoutedProposal:
    proposal: dict
    registry_digest: str | None = None


def runtime():
    release = read_json_file(MANIFEST, expected=MANIFEST_SHA256)
    pin = release["platforms"].get(sys.platform + "-" + native_arch())
    if pin is None:
        raise ModelError("No verified Cactus library matches this CPU and system.")
    return pin


def _verified_bytes(path, expected, maximum, *, readonly=False, size=None):
    path, before = regular_file(path, readonly=readonly)
    if before.st_size > maximum or (size is not None and before.st_size != size):
        raise ModelError("The pinned Cactus file failed its byte count check.")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _identity(os.fstat(stream.fileno())) != _identity(before):
            raise ModelError("The Cactus file changed before verification.")
        data = stream.read(maximum + 1)
        _, after = regular_file(path, readonly=readonly)
        if (len(data) != before.st_size or _identity(after) != _identity(before)
                or _identity(os.fstat(stream.fileno())) != _identity(before)):
            raise ModelError("The Cactus file changed during verification.")
    if hashlib.sha256(data).hexdigest() != expected:
        raise ModelError("The pinned Cactus file failed verification.")
    return data


def worker_source(path=WORKER):
    # Pass the verified bytes to the isolated interpreter. No mutable source
    # path or Python code from the wheel enters the worker launch.
    return _verified_bytes(path, WORKER_SHA256, 16384).decode("utf-8")


def _wheel_member(wheel, pin):
    # Extract from the verified bytes, so a replacement of the wheel cannot
    # change the archive that the verifier opens.
    payload = _verified_bytes(wheel, pin["sha256"], pin["bytes"], readonly=True, size=pin["bytes"])
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            matches = [item for item in archive.infolist() if item.filename == pin["member"]]
            if len(matches) != 1:
                raise ModelError("The Cactus library member is absent or duplicated.")
            member = matches[0]
            kind = stat.S_IFMT(member.external_attr >> 16)
            if (member.is_dir() or kind not in (0, stat.S_IFREG)
                    or member.file_size != pin["library_bytes"]):
                raise ModelError("Invalid Cactus library member.")
            with archive.open(member) as stream:
                data = stream.read(pin["library_bytes"] + 1)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ModelError("Invalid Cactus wheel.") from exc
    if len(data) != pin["library_bytes"] or hashlib.sha256(data).hexdigest() != pin["library_sha256"]:
        raise ModelError("The Cactus library failed verification.")
    return data


def install_engine(config, source):
    """Import the exact local wheel as data. Never install or import its code."""
    pin = runtime()
    if not isinstance(config.model_pack_dir, str) or not config.model_pack_dir:
        raise ModelError("Invalid local model pack directory configuration.")
    source, _ = regular_file(source)
    if source.name != pin["wheel"]:
        raise ModelError("The wheel filename does not match the trusted Cactus release.")
    verify = dict(size=pin["bytes"], expected=pin["sha256"])
    checked_file(source, lambda: None, **verify)
    root = ensure_directory(config.resolve_path(config.model_pack_dir) / "cactus")
    protect_runtime_directory(root)
    require_disk_space(root, pin["bytes"] + pin["library_bytes"])
    destination = root / pin["wheel"]
    with tempfile.TemporaryDirectory(prefix=".import-", dir=root) as stage:
        protect_runtime_directory(stage)
        copy = Path(stage) / pin["wheel"]
        checked_file(source, lambda: None, destination=copy, **verify)
        library = Path(stage) / Path(pin["member"]).name
        with library.open("xb") as stream:
            stream.write(_wheel_member(copy, pin))
        check_native_binary(library, shared_library=True)
        try:
            rename_no_replace(copy, destination)
        except FileExistsError:
            checked_file(destination, lambda: None, readonly=True, **verify)
    return destination


def _preflight(entry, config):
    if getattr(sys, "frozen", False) or not sys.executable or sys.maxsize <= 2**32:
        raise ModelError("Cactus requires an installed 64-bit Python interpreter.")
    if sys.platform.startswith("linux") and not all(hasattr(os, name) for name in ("waitid", "WNOWAIT")):
        raise ModelError("This Python installation cannot contain the Cactus process.")
    if not sys.platform.startswith("linux") and importlib.util.find_spec("psutil") is None:
        raise ModelError("Cactus process inspection requires the local psutil package.")
    if os.name == "nt" and importlib.util.find_spec("win32job") is None:
        raise ModelError("Cactus process containment requires the local pywin32 package.")
    root = config.resolve_path(config.model_pack_dir)
    pin = runtime()
    weights = entry.check_path(root / entry.family / entry.filename, readonly=True)
    wheel, info = regular_file(root / "cactus" / pin["wheel"], readonly=True)
    if info.st_size != pin["bytes"]:
        raise ModelError("The local Cactus wheel has an invalid byte count.")
    worker = worker_source()
    return weights, wheel, pin, worker


def select(config):
    """Select Needle only for an installed candidate or an explicit family choice."""
    if not isinstance(config.model_family, str):
        raise ModelError("Unknown local model family.")
    automatic = config.model_family == "auto"
    if automatic and config.model_path != Config().model_path:
        return None
    catalog = load_catalog()
    candidates = [entry for entry in catalog.values()
                  if entry.runtime == "cactus" and (automatic or entry.family == config.model_family)]
    for entry in sorted(candidates, key=lambda item: item.bytes):
        try:
            entry.check_path(config.resolve_path(config.model_pack_dir) / entry.family / entry.filename,
                             readonly=True)
        except FileNotFoundError as exc:
            if automatic:
                continue
            raise ModelError("Import the verified Needle model and Cactus CPU library first.") from exc
        # Absent optional media cannot select a model in automatic mode.
        # Once both files exist, verification or compatibility failures stop
        # the request instead of causing a different model attempt.
        pin = runtime()
        try:
            regular_file(config.resolve_path(config.model_pack_dir) / "cactus" / pin["wheel"],
                         readonly=True)
        except FileNotFoundError as exc:
            if automatic:
                continue
            raise ModelError("Import the verified Needle model and Cactus CPU library first.") from exc
        _preflight(entry, config)
        return entry
    return None


def capacity_mib(config, entry, pin):
    # Budget for the worker, a bounded weight buffer and native allocations.
    # This is an engineering bound, not a measured minimum.
    capacity = min(MAX_MEMORY_MIB, config.model_memory_mib, memory_capacity_mib())
    minimum = max(256, math.ceil((2 * entry.bytes + pin["library_bytes"]) / MIB) + 128)
    if capacity < minimum:
        raise ModelError("The memory budget is too small for the Cactus process.")
    return capacity


def require_ready(config, entry, checkpoint):
    """Verify installed data without a native process or a model load."""
    weights, wheel, pin, _ = _preflight(entry, config)
    capacity_mib(config, entry, pin)
    entry.verify(weights, checkpoint, readonly=True)
    checked_file(wheel, checkpoint, expected=pin["sha256"], size=pin["bytes"], readonly=True)


def stage_files(entry, weights, wheel, pin, directory, checkpoint):
    require_disk_space(directory, entry.bytes + pin["bytes"] + pin["library_bytes"])
    staged_weights = directory / entry.filename
    entry.verify(weights, checkpoint, destination=staged_weights, readonly=True)
    staged_wheel = directory / pin["wheel"]
    checked_file(wheel, checkpoint, size=pin["bytes"], expected=pin["sha256"],
                 destination=staged_wheel, readonly=True)
    checkpoint()
    data = _wheel_member(staged_wheel, pin)
    library = directory / Path(pin["member"]).name
    with library.open("xb") as stream:
        stream.write(data)
    library.chmod(0o500)
    check_native_binary(library, shared_library=True)
    checkpoint()


def schemas(descriptors):
    """Encode the live registry's complete typed arguments as JSON Schema."""
    tools = []
    for tool in descriptors:
        props, required = {}, []
        for name, spec in tool["parameters"].items():
            prop = {"type": spec["type"], "description": spec.get("description", "")}
            if "default" in spec:
                prop["default"] = spec["default"]
                if spec["default"] is None:
                    prop["type"] = [spec["type"], "null"]
            if spec.get("constraint"):
                prop["description"] += " " + spec["constraint"]
            for key in ("items", "maxLength", "maxItems", "enum"):
                if key in spec:
                    prop[key] = spec[key]
            for key, field in (("min", "minimum"), ("max", "maximum")):
                if key in spec:
                    prop[field] = spec[key]
            if spec["required"]:
                required.append(name)
            props[name] = prop
        tools.append({"name": tool["name"], "description": tool["description"],
                      "parameters": {"type": "object", "properties": props,
                                     "required": required, "additionalProperties": False}})
    return tools


def decode(raw, descriptors, measurement=None):
    from emberos.interpreter import validate_steps

    envelope = parse_json(raw.decode("utf-8"))
    if not isinstance(envelope, dict) or set(envelope) != {"offered", "raw"}:
        raise PolicyError("Invalid Cactus envelope.")
    names = envelope["offered"]
    registry = {tool["name"]: tool for tool in descriptors}
    if (not isinstance(names, list) or len(names) != min(MAX_TOOLS, len(registry))
            or any(not isinstance(n, str) or n not in registry for n in names)
            or len(set(names)) != len(names) or not isinstance(envelope["raw"], str)):
        raise PolicyError("Invalid Cactus capability list.")
    if measurement is not None:
        # The private worker returns its real ranked shortlist in order.
        # Record the names and the size of the schemas sent to Cactus.
        measurement["offered"] = tuple(names)
        schema = json.dumps(schemas([registry[name] for name in names]), ensure_ascii=False,
                            separators=(",", ":")).encode("utf-8")
        measurement["schema_bytes"] = len(schema)
    reply = parse_json(envelope["raw"])
    if not isinstance(reply, dict) or reply.get("success") is not True or reply.get("error") or reply.get("error_code"):
        raise ModelError("The Cactus engine did not return a valid result.")
    calls, confidence = reply.get("function_calls"), reply.get("confidence")
    validation = reply.get("validation")
    if (reply.get("type") != "call" or reply.get("suppressed_calls") != []
            or not isinstance(validation, dict)
            or set(validation) != {"ungrounded", "negation", "rules"}
            or validation["ungrounded"] != [] or validation["negation"] is not False or validation["rules"] != []
            or type(confidence) not in (float, int) or not MIN_CONFIDENCE <= confidence <= 1
            or not isinstance(calls, list) or len(calls) != 1):
        return {"clarification": UNCERTAIN}
    call = calls[0]
    if not isinstance(call, dict) or set(call) != {"name", "arguments"}:
        raise PolicyError("Invalid Cactus proposal.")
    offered = {name: registry[name] for name in names}
    steps = [{"id": "1", "depends_on": [], "tool": call["name"], "params": call["arguments"]}]
    validate_steps(steps, offered)
    return {"steps": steps}


class _Paused(ModelError):
    pass


def _bounded_text(text):
    return (isinstance(text, str) and 1 <= len(text) <= MAX_REQUEST_BYTES
            and bool(text.strip()) and "\0" not in text and len(text.encode("utf-8")) <= MAX_REQUEST_BYTES)


def propose(manager, entry, text, descriptors, measurements=None):
    if not _bounded_text(text):
        raise ModelError("The request exceeds the Needle input limit.")
    if (not 1 <= len(descriptors) <= MAX_CAPABILITIES
            or len({tool["name"] for tool in descriptors}) != len(descriptors)):
        raise ModelError("Needle requires a bounded set of distinct capabilities.")
    manager._limits()
    config = manager.config
    deadline = time.monotonic() + config.model_timeout_seconds

    pause_generation = manager.pause_generation() if manager.pause_generation else 0

    def checkpoint():
        manager._checkpoint(deadline)
        if ((manager.paused and manager.paused()) or
                (manager.pause_generation and manager.pause_generation() != pause_generation)):
            raise _Paused("The interrupted Needle proposal expired. Submit a new request.")

    try:
        with manager._request_lock(deadline):
            weights, wheel, pin, worker = _preflight(entry, config)
            capacity = capacity_mib(config, entry, pin)
            requested = config.threads if type(config.threads) is int and config.threads > 0 else 2
            threads = min(2, requested, available_cpus())
            cpu_seconds = config.model_timeout_seconds * threads
            body = dict(text=text, tools=schemas(descriptors), limit=MAX_TOOLS,
                        library=dict(name=Path(pin["member"]).name, bytes=pin["library_bytes"],
                                     sha256=pin["library_sha256"]),
                        weights=dict(name=entry.filename, bytes=entry.bytes, sha256=entry.sha256),
                        tokens=min(config.max_tokens, 192), threads=threads,
                        memory_bytes=capacity * MIB, cpu_seconds=cpu_seconds)
            frame = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(frame) > MAX_FRAME_BYTES:
                raise ModelError("The available capabilities exceed the Needle input limit.")
            checkpoint()
            # Use the verified installation filesystem, outside RAM-backed temp storage.
            # TemporaryDirectory removes read-only files on Windows as well.
            with tempfile.TemporaryDirectory(prefix=".needle-", dir=wheel.parent) as folder:
                directory = ensure_directory(folder)
                protect_runtime_directory(directory)
                stage_files(entry, weights, wheel, pin, directory, checkpoint)
                capacity = capacity_mib(config, entry, pin)
                body["memory_bytes"] = capacity * MIB
                frame = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
                checkpoint()
                command = [sys.executable, "-I", "-B", "-S", "-c", worker]
                env = manager._runtime_env()
                for name in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS",
                             "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
                    env[name] = str(threads)
                if sys.platform == "darwin":
                    env.update(DYLD_FALLBACK_LIBRARY_PATH="/usr/lib",
                               DYLD_FALLBACK_FRAMEWORK_PATH="/System/Library/Frameworks")
                manager.active_family, manager.active_backend = entry.family, "cpu"
                manager.active_runtime = "cactus"
                try:
                    with subprocess.Popen(bounded_command(command, capacity), cwd=directory, env=env,
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          start_new_session=os.name != "nt",
                                          creationflags=background_process_flags()) as child:
                        manager._proc = child

                        measurement = {"backend": "needle", "input_bytes": len(frame),
                                       "offered": None, "schema_bytes": None,
                                       "runtime_digests": [pin["sha256"]]}

                        def exchange(monitor):
                            # Windows job assignment and the first process check precede this frame.
                            checkpoint()
                            if measurements is not None:
                                measurements.append(measurement)
                            child.stdin.write(frame + b"\n")
                            child.stdin.flush()
                            data = child.stdout.read(MAX_RESPONSE_BYTES + 1)
                            if len(data) > MAX_RESPONSE_BYTES:
                                raise ModelError("The Cactus response exceeds its limit.")
                            while monitor.is_running():
                                checkpoint()
                                time.sleep(0.005)
                            return data

                        response = supervise(child, exchange, checkpoint, capacity * MIB,
                                             private_session=True, cpu_seconds=cpu_seconds)
                        if child.returncode != 0:
                            raise ModelError("The Cactus CPU process failed.")
                finally:
                    manager._proc = None
                    manager.active_family = manager.active_backend = manager.active_runtime = None
                checkpoint()
                try:
                    return decode(response, descriptors, measurement if measurements is not None else None)
                except (PolicyError, ValueError, RecursionError) as exc:
                    raise ModelError("The local proposal failed validation.") from exc
    except InterruptedError:
        raise
    except _Paused:
        # End native execution before the task waits at a speech/manual pause.
        # This also prevents a suspended worker from surviving parent exit.
        manager._wait_paused(deadline)
        raise
    except (OSError, UnicodeError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        raise ModelError("The verified Cactus CPU process or local files are unavailable.") from exc


def route(agent, text, attachments=(), *, measurements=None):
    """None selects the text path before any native Needle proposal attempt."""
    config = agent.config
    if agent.llm is None:
        return None
    agent.bitnet._limits()
    if not isinstance(config.model_family, str):
        raise ModelError("Unknown local model family.")
    automatic = config.model_family == "auto"
    if not automatic and config.model_family not in {
            entry.family for entry in load_catalog().values() if entry.runtime == "cactus"}:
        return None
    contextual = bool(attachments or agent.conv_store.get_session_count(agent.session_id))
    try:
        bounded = _bounded_text(text)
    except UnicodeError as exc:
        raise ModelError("Invalid local request text.") from exc
    if automatic and (contextual or not bounded) and agent.llm.available("text"):
        return None
    try:
        entry = select(config)
        if entry is None:
            return None
        if contextual:
            return RoutedProposal({"clarification": CONTEXT_REQUIRED})
        if not bounded:
            return RoutedProposal({"clarification": "Use a local text model for this request. "
                                                    "Needle accepts at most 2048 UTF-8 bytes."})
        if agent._cancelled():
            raise InterruptedError("Stopped.")
        identity = agent._identity()
        pause_generation = agent._pause_generation()
        descriptors = agent.tools.list_tools()
        result = propose(agent.bitnet, entry, text, descriptors, measurements)
        if agent._cancelled() or identity != agent._identity():
            raise InterruptedError("Stopped.")
        if pause_generation != agent._pause_generation():
            raise ModelError("The interrupted Needle proposal expired. Submit a new request.")
        if descriptors != agent.tools.list_tools():
            raise PolicyError("The available capabilities changed. Request a new proposal.")
        return RoutedProposal(result, digest(descriptors))
    except InterruptedError:
        raise
    except (OSError, UnicodeError) as exc:
        raise ModelError("The local Cactus runtime or model files are unavailable.") from exc
