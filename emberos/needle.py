"""Propose one action with the pinned offline Cactus CPU runtime."""
from dataclasses import dataclass
import hashlib
import importlib.util
from importlib.machinery import PathFinder
import io
import json
import math
import re
import os
from pathlib import Path
import stat
import subprocess
import sys
import sysconfig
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
from emberos.policy import PATH_KEYS, PATH_LIST_KEYS, PolicyError, absolute_path_syntax, digest, parse_json

MANIFEST = Path(__file__).with_name("needle_runtimes.json")
MANIFEST_SHA256 = "d603cff92d5e910a6e4fda6f6abe2c0859e4f42fbf97d7b72a0f7ea31dda6d67"
WORKER = Path(__file__).with_name("needle_worker.py")
WORKER_SHA256 = "15b76c7421bc699d41cd68b4402333fec10d1ff9b3fbff7eeb9e49373705aaac"
# Verified quantized MiniLM data from revision 751bff37182d3f1213fa05d7196b954e230abad9.
# The optional directory supplies data only, never a runtime or trust manifest.
EMBEDDING_FILES = (
    ("onnx/model_quantized.onnx", 22972370,
     "afdb6f1a0e45b715d0bb9b11772f032c399babd23bfc31fed1c170afc848bdb1"),
    ("tokenizer.json", 711661,
     "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0"),
)
MAX_TOOLS = 6
MAX_CAPABILITIES = 256
MAX_REQUEST_BYTES = 2048
MAX_FRAME_BYTES = 262144
MAX_RESPONSE_BYTES = 131072
MAX_MEMORY_MIB = 768
MIN_CONFIDENCE = 0.60
UNCERTAIN = ("What would you like me to do, and with what? "
             "Start a new conversation with one request.")
PATH_REQUIRED = ("Which file or folder do you mean? Start a new conversation. "
                 "For a file, select Choose file. For a folder, include its full location.")
CONTEXT_REQUIRED = ("I need a new conversation for a separate request. "
                    "For follow-up questions or attachments, select a local chat model.")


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


def embedding_spec(config):
    if not isinstance(config.needle_embedding_dir, str):
        raise ModelError("Invalid local semantic retrieval directory.")
    if not config.needle_embedding_dir:
        return None
    # Check the data before inspecting the optional runtime packages. The copy
    # step verifies the full digests, even if the files change after preflight.
    root = config.resolve_path(config.needle_embedding_dir)
    for path, size, _ in EMBEDDING_FILES:
        try:
            _, info = regular_file(root / path)
        except FileNotFoundError as exc:
            raise ModelError("The local semantic retrieval pack is incomplete. Supply verified model data "
                             "or clear needle_embedding_dir.") from exc
        if info.st_size != size:
            raise ModelError("The semantic retrieval data does not match the trusted byte count.")
    # Only use packages installed in the selected interpreter's environment.
    # The isolated worker does not process PYTHONPATH or site .pth files.
    package_dirs = sorted({sysconfig.get_path(name) for name in ("purelib", "platlib")})
    for name in ("numpy", "onnxruntime", "tokenizers"):
        if PathFinder.find_spec(name, package_dirs) is None:
            raise ModelError(f"The local {name} package is unavailable for semantic retrieval. "
                             "Install approved CPU wheels or clear needle_embedding_dir.")
    return {"package_dirs": package_dirs,
            "files": [dict(name=Path(path).name, bytes=size, sha256=sha)
                      for path, size, sha in EMBEDDING_FILES]}


def verify_embeddings(config, checkpoint, directory=None):
    root = config.resolve_path(config.needle_embedding_dir)
    if directory is not None:
        require_disk_space(directory, sum(size for _, size, _ in EMBEDDING_FILES))
    for path, size, sha in EMBEDDING_FILES:
        destination = None if directory is None else directory / Path(path).name
        try:
            checked_file(root / path, checkpoint, expected=sha, size=size, destination=destination)
        except FileNotFoundError as exc:
            raise ModelError("The local semantic retrieval pack is incomplete. Supply verified model data "
                             "or clear needle_embedding_dir.") from exc


def require_ready(config, entry, checkpoint):
    """Verify installed data without a native process or a model load."""
    weights, wheel, pin, _ = _preflight(entry, config)
    capacity_mib(config, entry, pin)
    entry.verify(weights, checkpoint, readonly=True)
    checked_file(wheel, checkpoint, expected=pin["sha256"], size=pin["bytes"], readonly=True)
    if embedding_spec(config) is not None:
        verify_embeddings(config, checkpoint)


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


def _scope_supported(tool, first):
    # With no parameters there are no argument spans to check. A different
    # first choice can veto the proposal, but it cannot replace the action.
    return bool(tool["parameters"]) or tool["name"] == first


def _conflicting_subject(tool, registry, request):
    """A competing subject can veto an action. It can never select one."""
    if tool["parameters"] or not request:
        return False

    def words(text):
        return set(re.findall(r"[^\W_]{3,}", text.casefold()))

    terms = words(request)
    if terms & words(tool["name"]):
        return False
    # Compare the subjects of live actions, without the initial verb of
    # each description. Ignore words that several actions have in common.
    matches = {}
    for name, other in registry.items():
        if not other["parameters"]:
            subject = other["description"].partition(" ")[2]
            for word in terms & (words(name) | words(subject)):
                matches.setdefault(word, set()).add(name)
    return any(len(names) == 1 and tool["name"] not in names for names in matches.values())


def _explicit_path(value, request):
    """Check the literal path before the policy inspects the target."""
    try:
        absolute_path_syntax(value)
    except PolicyError:
        return False
    start = request.find(value)
    while start >= 0:
        end = start + len(value)
        left = request[start - 1] if start else " "
        right = request[end] if end < len(request) else " "
        if (left.isspace() and right.isspace()) or (left == right and left in ('"', "'")):
            return True
        start = request.find(value, start + 1)
    return False


def _needs_path(params, request):
    for name, value in params.items():
        if name in PATH_KEYS and value is not None and not _explicit_path(value, request):
            return True
        if name in PATH_LIST_KEYS and (not value or any(not _explicit_path(v, request) for v in value)):
            return True
    return False


def _validated_step(call, offered):
    from emberos.interpreter import validate_steps

    if not isinstance(call, dict) or set(call) != {"name", "arguments"}:
        raise PolicyError("Invalid Cactus proposal.")
    step = {"id": "1", "depends_on": [], "tool": call["name"], "params": call["arguments"]}
    validate_steps([step], offered)
    return step


def _suppression_hint(suppressed, offered, request, first):
    # The worker can withhold a call even if a relative path passes the string schema.
    # Never return a suppressed action or repeat any value from the model.
    if not isinstance(suppressed, list) or len(suppressed) != 1:
        return UNCERTAIN
    try:
        step = _validated_step(suppressed[0], offered)
    except PolicyError:
        return UNCERTAIN
    params = step["params"]
    # An unrelated tool can also lack a path. Give the hint only if
    # retrieval agrees and the request supplies the invalid path text.
    if step["tool"] == first and any(
            key in PATH_KEYS and isinstance(value, str) and value and value in request
            and not _explicit_path(value, request)
            for key, value in params.items()):
        return PATH_REQUIRED
    return UNCERTAIN


def decode(raw, descriptors, measurement=None, *, semantic=False, request=""):
    envelope = parse_json(raw.decode("utf-8"))
    if semantic and envelope == {"embedding_error": "input_limit"}:
        if measurement is not None:
            measurement["input_limit"] = True
        return {"clarification": "Could you ask for one thing at a time? This request is too long."}
    if not isinstance(envelope, dict) or set(envelope) != {"offered", "raw"}:
        raise PolicyError("Invalid Cactus envelope.")
    names = envelope["offered"]
    registry = {tool["name"]: tool for tool in descriptors}
    if (not isinstance(names, list) or not names or len(names) != min(MAX_TOOLS, len(registry))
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
    if (reply.get("type") != "call" or not isinstance(validation, dict)
            or set(validation) != {"ungrounded", "negation", "rules"}
            or validation["ungrounded"] != [] or validation["negation"] is not False or validation["rules"] != []
            or type(confidence) not in (float, int) or not 0 <= confidence <= 1):
        return {"clarification": UNCERTAIN}
    offered = {name: registry[name] for name in names}
    suppressed = reply.get("suppressed_calls")
    if calls == []:
        return {"clarification": _suppression_hint(suppressed, offered, request, names[0])}
    if (suppressed != [] or confidence < MIN_CONFIDENCE
            or not isinstance(calls, list) or len(calls) != 1):
        return {"clarification": UNCERTAIN}
    step = _validated_step(calls[0], offered)
    if _needs_path(step["params"], request):
        return {"clarification": PATH_REQUIRED}
    selected = offered[step["tool"]]
    if not _scope_supported(selected, names[0]) or _conflicting_subject(selected, registry, request):
        return {"clarification": UNCERTAIN}
    return {"steps": [step]}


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
            embedding = embedding_spec(config)
            requested = config.threads if type(config.threads) is int and config.threads > 0 else 2
            threads = min(2, requested, available_cpus())
            cpu_seconds = config.model_timeout_seconds * threads
            body = dict(text=text, tools=schemas(descriptors), limit=MAX_TOOLS,
                        library=dict(name=Path(pin["member"]).name, bytes=pin["library_bytes"],
                                     sha256=pin["library_sha256"]),
                        weights=dict(name=entry.filename, bytes=entry.bytes, sha256=entry.sha256),
                        tokens=min(config.max_tokens, 192), threads=threads,
                        memory_bytes=capacity * MIB, cpu_seconds=cpu_seconds)
            if embedding is not None:
                body["embedding"] = embedding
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
                if embedding is not None:
                    verify_embeddings(config, checkpoint, directory)
                capacity = capacity_mib(config, entry, pin)
                body["memory_bytes"] = capacity * MIB
                frame = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
                checkpoint()
                command = [sys.executable, "-I", "-B", "-S", "-c", worker]
                env = manager._runtime_env()
                for name in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS",
                             "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
                    env[name] = str(threads)
                if embedding is not None:
                    env.update(TOKENIZERS_PARALLELISM="false", RAYON_NUM_THREADS="1",
                               OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                               CUDA_VISIBLE_DEVICES="", HIP_VISIBLE_DEVICES="")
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
                        if embedding is not None:
                            measurement["retrieval"] = "semantic"
                            measurement["embedding_digests"] = [sha for _, _, sha in EMBEDDING_FILES]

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
                            if embedding is not None:
                                raise ModelError("The semantic retrieval or proposal process failed. Check the local "
                                                 "CPU packages and resource limits.")
                            raise ModelError("The Cactus CPU process failed.")
                finally:
                    manager._proc = None
                    manager.active_family = manager.active_backend = manager.active_runtime = None
                checkpoint()
                try:
                    return decode(response, descriptors, measurement if measurements is not None else None,
                                  semantic=embedding is not None, request=text)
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
