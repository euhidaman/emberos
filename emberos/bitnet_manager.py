"""Own the native loopback runtime for one local completion at a time."""
import logging
import os
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from emberos.config import Config, ROOT_DIR, available_cpus
from emberos.local_access import _private_directory
from emberos.model_http import (RuntimeFailure, completion_payload, completion_text,
                                owned_request)
from emberos.model_packs import (ModelError, ModelTimeout, MIB,
                                 discover_packs, memory_capacity_mib)
from emberos.model_process import bounded_command, release_process, supervise
from emberos.platform_runtime import (native_executable, background_process_flags,
                                     protect_runtime_directory)

logger = logging.getLogger("emberos.bitnet_manager")


def _find_free_port(host, start_port, max_attempts=5, exclude_ports=()):
    """Use an unused local port. Verify the accepted socket after launch."""
    for port in range(start_port, min(65536, start_port + max_attempts + len(exclude_ports))):
        if port in exclude_ports:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                if os.name == "nt":
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((host, port))
                return port
            except OSError:
                continue
    # A recently unloaded server can leave established sockets in TIME_WAIT.
    # Let the OS choose a port when the configured range has no free port.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        port = sock.getsockname()[1]
        if port not in exclude_ports:
            return port
    raise ModelError("No free local inference port is available.")


class BitNetManager:
    """Retain the BitNet entry point and select a compatible CPU model on demand."""

    def __init__(self, config: Config):
        if config.server_host not in ("127.0.0.1", "localhost"):
            raise ValueError("Local inference requires the IPv4 loopback address.")
        self.config = config
        self._proc = None
        self._server_port = config.server_port
        self._lock = threading.RLock()
        self._closing = threading.Event()
        self.cancelled = None
        self.paused = None
        self.wait_at_pause = None
        self.pause_generation = None
        self.active_family = None
        self.active_backend = None
        self.active_runtime = None

    @property
    def server_binary(self) -> Path:
        name = native_executable("llama-server")
        # Retain the legacy diagnostic path. Discovery never executes it.
        return ROOT_DIR / "bitnet" / "cpu" / name

    @property
    def server_port(self):
        return self._server_port

    def get_server_status(self):
        # The private Cactus monitor retains its session leader until cleanup.
        # A status request must never reap that process.
        if self.active_runtime == "cactus":
            return "running" if self._proc is not None else "stopped"
        process = self._proc
        return "running" if process is not None and process.poll() is None else "stopped"

    def _checkpoint(self, deadline):
        if self._closing.is_set() or (self.cancelled and self.cancelled()):
            raise InterruptedError("Task stopped.")
        if time.monotonic() >= deadline:
            raise ModelTimeout("The local model request reached its time limit.")

    def _wait_paused(self, deadline):
        while self.paused and self.wait_at_pause and self.paused():
            self._checkpoint(deadline)
            self.wait_at_pause(min(0.1, max(0, deadline - time.monotonic())))
        self._checkpoint(deadline)

    @contextmanager
    def _request_lock(self, deadline):
        while not self._lock.acquire(timeout=0.05):
            self._wait_paused(deadline)
        try:
            self._wait_paused(deadline)
            yield
        finally:
            self._lock.release()

    def _limits(self):
        config = self.config
        for value, minimum, maximum, label in (
            (config.context_size, 512, 8192, "context"),
            (config.max_tokens, 1, 2048, "output"),
            (config.model_timeout_seconds, 1, 600, "time"),
            (config.model_memory_mib, 128, 32768, "memory"),
            (config.server_port, 1, 65535, "port"),
        ):
            if type(value) is not int or not minimum <= value <= maximum:
                raise ModelError(f"Invalid local model {label} limit.")
        for value in (config.model_path, config.model_pack_dir):
            if not isinstance(value, str):
                raise ModelError("Invalid local model path configuration.")
        if not config.model_path or not config.model_pack_dir:
            raise ModelError("Invalid local model path configuration.")
        if config.max_tokens >= config.context_size:
            raise ModelError("The model output limit must fit inside its context.")

    def _command(self, model_path, binary, key_file, layers, device=None):
        requested = self.config.threads
        threads = requested if type(requested) is int and requested > 0 else 2
        command = [
            str(binary), "--model", str(model_path),
            "--host", "127.0.0.1", "--port", str(self._server_port),
            "--ctx-size", str(self.config.context_size),
            "--threads", str(min(threads, available_cpus())),
            "--threads-batch", str(min(threads, available_cpus())),
            "--batch-size", "256", "--parallel", "1", "--n-gpu-layers", str(layers),
            "--api-key-file", str(key_file),
        ]
        if device is not None:
            command.extend(("--device", device))
        return command

    def _runtime_env(self):
        # Do not inherit library injection, proxy, remote model or
        # interpreter startup settings. The executable and its private
        # release directory supply the approved runtime files.
        env = {"PATH": os.defpath}
        if os.name == "nt":
            system_root = os.environ.get("SystemRoot")
            if not system_root:
                raise ModelError("The Windows system directory is unavailable.")
            env.update(SystemRoot=system_root, WINDIR=system_root,
                       PATH=str(Path(system_root) / "System32"))
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        requested = self.config.threads
        threads = requested if type(requested) is int and requested > 0 else 2
        for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            env[name] = str(min(threads, available_cpus()))
        return env

    def _accelerator(self, pack, directory, identity, deadline, capacity):
        """Use an explicitly configured CUDA build only after its native probe."""
        config = self.config
        if (os.environ.get("EMBEROS_ENABLE_CUDA") != "1" or config.gpu_mode != "cuda"
                or type(config.gpu_layers) is not int or config.gpu_layers < 1):
            return None
        try:
            release = pack.accelerator
            if release is None or release.models[pack.family]["memory_mib"] > capacity:
                return None
            build = pack.cuda_build(directory, identity, lambda: self._wait_paused(deadline))
            if build is None:
                return None
            binary, required = build
            probe_deadline = min(deadline, time.monotonic() + 5)

            def probe_checkpoint():
                self._checkpoint(deadline)
                if time.monotonic() >= probe_deadline:
                    raise RuntimeFailure("The accelerator probe exceeded its time limit.")

            self._wait_paused(probe_deadline)
            release.require_approval()
            command = bounded_command([str(binary), "--list-devices"], None)
            with subprocess.Popen(command,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, env=self._runtime_env(),
                                  cwd=binary.parent, creationflags=background_process_flags(),
                                  start_new_session=os.name != "nt") as process:
                def read_probe(_monitor):
                    data = process.stdout.read(65537)
                    if len(data) > 65536 or process.wait(timeout=1) != 0:
                        raise RuntimeFailure("The accelerator probe failed.")
                    return data.decode("utf-8", errors="replace")

                text = supervise(process, read_probe, probe_checkpoint,
                                 self.config.model_memory_mib * MIB,
                                 pause=self.paused, wait=lambda: self._wait_paused(probe_deadline))
        except InterruptedError:
            raise
        except (OSError, ModelError, subprocess.TimeoutExpired):
            self._checkpoint(deadline)
            return None
        # An unknown device report or missing memory information selects CPU.
        for device, free in re.findall(r"(CUDA\d+):[^\n]*?(\d+)\s+MiB free", text):
            if int(free) >= required:
                return binary, config.gpu_layers, device
        return None

    def _ready_and_complete(self, process, port, token, payload, deadline, measurement=None):
        # Each request uses a fresh socket. Health checks do not send private
        # task data and the owner check precedes every HTTP request.
        while time.monotonic() < deadline:
            try:
                status, _ = owned_request(process, port, "GET", "/health", token=token,
                                          deadline=min(deadline, time.monotonic() + 1))
                if status == 200:
                    break
            except RuntimeFailure:
                if not process.is_running():
                    raise
            time.sleep(0.1)
        else:
            raise RuntimeFailure("The local runtime did not become ready.")

        # Check that an unauthenticated client cannot submit a completion.
        status, _ = owned_request(process, port, "POST", "/v1/chat/completions",
                                  deadline=deadline, payload={})
        if status not in (401, 403):
            raise RuntimeFailure("The local runtime does not enforce API authentication.")
        if measurement is not None:
            measurement["native_attempts"] += 1
        status, body = owned_request(process, port, "POST", "/v1/chat/completions",
                                     deadline=deadline, token=token, payload=payload)
        if status != 200:
            raise RuntimeFailure("The local runtime rejected inference.")
        return completion_text(body, measurement)

    def _run(self, pack, model, binary, layers, device, payload, deadline, capacity, measurement=None):
        self._checkpoint(deadline)
        release = pack.accelerator if layers else pack.runtime
        self._server_port = _find_free_port("127.0.0.1", self.config.server_port,
                                            exclude_ports=(self.config.agent_api_port,))
        port = self._server_port
        token = secrets.token_hex(32)
        # The file is private to the current account, and the command line
        # contains only its path. The native server reads the file at startup.
        with tempfile.TemporaryDirectory(prefix="model-", dir=_private_directory()) as directory:
            protect_runtime_directory(directory)
            key_file = Path(directory) / "key"
            with os.fdopen(os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="ascii") as stream:
                stream.write(token + "\n")
            command = self._command(model, binary, key_file, layers, device)
            command = bounded_command(command, capacity if layers == 0 else None)
            try:
                self._wait_paused(deadline)
                try:
                    release.require_approval()
                except (OSError, ModelError) as exc:
                    raise RuntimeFailure("The native runtime approval is unavailable or changed.") from exc
                self._proc = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, cwd=binary.parent,
                    env=self._runtime_env(), creationflags=background_process_flags(),
                    start_new_session=os.name != "nt",
                )
                self.active_family = pack.family
                self.active_runtime = release.runtime
                self.active_backend = "cuda" if layers else "cpu"
                if measurement is not None:
                    measurement["runtime_digests"].append(release.digest)
                return supervise(
                    self._proc,
                    lambda process: self._ready_and_complete(process, port, token, payload, deadline,
                                                             measurement),
                    lambda: self._checkpoint(deadline), capacity * MIB,
                    pause=self.paused, wait=lambda: self._wait_paused(deadline),
                )
            except InterruptedError:
                raise
            except OSError as exc:
                raise RuntimeFailure("Cannot start or inspect the native model process.") from exc
            finally:
                self._release_process()
                self.active_family = self.active_backend = self.active_runtime = None

    def _release_process(self):
        process = self._proc
        if process is not None:
            release_process(process)
            self._proc = None

    def require_available(self, purpose="text"):
        """Check local pack and runtime availability without model startup."""
        self._limits()
        deadline = time.monotonic() + min(5, self.config.model_timeout_seconds)
        if purpose == "proposals":
            from emberos.needle import require_ready, select
            entry = select(self.config)
            if entry is not None:
                require_ready(self.config, entry, lambda: self._wait_paused(deadline))
                return
        discover_packs(self.config, lambda: self._wait_paused(deadline), purpose)

    def available(self, purpose="text"):
        try:
            self.require_available(purpose)
            return True
        except InterruptedError:
            raise
        except (ModelError, OSError):
            return False

    def complete(self, messages, *, temperature=None, max_tokens=None, purpose="proposals",
                 deadline=None, measurement=None):
        self._limits()
        config = self.config
        limit = config.max_tokens if max_tokens is None else max_tokens
        if type(limit) is not int or limit < 1:
            raise ModelError("Invalid local model output limit.")
        payload = completion_payload(messages,
                                     config.temperature if temperature is None else temperature,
                                     min(limit, config.max_tokens), config.context_size)
        limit_deadline = time.monotonic() + config.model_timeout_seconds
        deadline = min(limit_deadline, deadline) if deadline is not None else limit_deadline
        with self._request_lock(deadline):
            packs = discover_packs(config,
                                   lambda: self._wait_paused(deadline), purpose)
            last_failure = None
            for pack in packs:
                # A pack never supplies executable paths. Verify and copy
                # the exact data and approved runtime into a private launch
                # directory so replacement on the source media cannot change
                # the bytes the native server opens.
                # Use installation storage for large verified copies. The OS
                # runtime directory can have a small RAM-backed filesystem.
                try:
                    pack.runtime.require_approval()
                except (OSError, ModelError) as exc:
                    last_failure = exc
                    continue
                with tempfile.TemporaryDirectory(prefix=".launch-",
                                                 dir=pack.runtime.root.parent) as directory:
                    protect_runtime_directory(directory)
                    directory = Path(directory).resolve()
                    try:
                        model, cpu_binary, identity = pack.stage(
                            directory, lambda: self._wait_paused(deadline))
                    except InterruptedError:
                        raise
                    except (OSError, ModelError) as exc:
                        self._checkpoint(deadline)
                        last_failure = exc
                        continue

                    capacity = min(config.model_memory_mib, memory_capacity_mib())
                    if pack.memory_mib > capacity:
                        last_failure = ModelError("Available memory changed before model startup.")
                        continue

                    # Reserve time for CPU retry even if the accelerator stalls.
                    accelerator_deadline = time.monotonic() + max(
                        0, (deadline - time.monotonic()) / 2)
                    try:
                        accelerated = self._accelerator(pack, directory, identity,
                                                        accelerator_deadline, capacity)
                        if accelerated is not None:
                            return self._run(pack, model, *accelerated, payload,
                                             accelerator_deadline, capacity, measurement)
                    except (RuntimeFailure, ModelTimeout):
                        self._checkpoint(deadline)
                        logger.warning("The optional accelerator failed. Retry inference on the CPU.")
                    try:
                        return self._run(pack, model, cpu_binary, 0, None, payload,
                                         deadline, capacity, measurement)
                    except RuntimeFailure as exc:
                        self._checkpoint(deadline)
                        last_failure = exc
            raise ModelError(f"The local model is unavailable. {last_failure}")

    def chat(self, messages, **kwargs):
        return self.complete(messages, purpose="text", **kwargs)

    def stop_server(self):
        self._closing.set()
        with self._lock:
            self._release_process()

    def restart_server(self):
        """Reset the lazy runtime. Do not load weights during a restart."""
        with self._lock:
            self._release_process()
            self._closing.clear()
            return True
