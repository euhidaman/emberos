"""Service-side scope, expiry and process controls for desktop perception."""
import json
import queue
import subprocess
import sys
import threading
import time

from emberos.config import ROOT_DIR
from emberos.model_process import ProcessMonitor, bounded_command, check_resident, windows_job
from emberos.native_observation import ObservationError
from emberos.perception_ocr import CropGrant, approved_release
from emberos.model_catalog import ModelError
from emberos.observation_worker import MAX_MESSAGE
from emberos.platform_runtime import background_process_flags
from emberos.policy import digest

SCOPE_SECONDS = 300
LIST_SECONDS = 60
REQUEST_SECONDS = 8
MEMORY_MIB = 384
ADDRESS_SPACE_MIB = 768


class DesktopScope:
    """Keep one explicit grant and one native helper per service."""

    def __init__(self, cancelled=lambda: False):
        self._cancelled = cancelled
        self._lock = threading.RLock()
        self._process = None
        self._owner = None
        self._monitor = None
        self._job = None
        self._timer = None
        self._replies = None
        self._deadline = 0
        self._window = None
        self._crop = None
        self._revoked = threading.Event()

    @property
    def available(self):
        process = self._process
        return (not self._revoked.is_set() and self._window is not None and time.monotonic() < self._deadline
                and process is not None and process.poll() is None)

    @property
    def crop_available(self):
        if self._revoked.is_set() or self._crop is None or time.monotonic() >= self._deadline:
            return False
        try:
            approved_release()
            return True
        except (ModelError, OSError, ValueError):
            return False

    def _read(self, process, replies):
        try:
            while line := process.stdout.readline(MAX_MESSAGE + 1):
                if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
                    break
                replies.put_nowait(line)
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            try:
                replies.put_nowait(None)
            except queue.Full:
                pass

    def _start(self):
        from emberos.model_packs import memory_capacity_mib
        if memory_capacity_mib() < MEMORY_MIB:
            raise ObservationError("There is insufficient available RAM for desktop observation.")
        bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); "
                     "from emberos.observation_worker import main; main()")
        command = bounded_command([sys.executable, "-I", "-B", "-c", bootstrap, str(ROOT_DIR)],
                                  ADDRESS_SPACE_MIB)
        launched = queue.Queue(maxsize=1)
        handoff = threading.Event()
        abandoned = threading.Event()

        def own_process():
            # Linux parent-death signals follow the native thread which
            # created the child. The HTTP request thread cannot own it.
            try:
                process = subprocess.Popen(command, cwd=ROOT_DIR, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           creationflags=background_process_flags())
            except OSError as exc:
                launched.put(exc)
                return
            launched.put(process)
            handoff.wait()
            if abandoned.is_set():
                process.kill()
                process.wait()
                process.stdin.close()
                process.stdout.close()
            else:
                process.wait()

        owner = threading.Thread(target=own_process, daemon=True)
        owner.start()
        self._owner = owner
        try:
            end = time.monotonic() + REQUEST_SECONDS
            while True:
                if self._revoked.is_set() or self._cancelled():
                    raise ObservationError("The desktop observation stopped or paused.")
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise ObservationError("The native accessibility process did not start.")
                try:
                    process = launched.get(timeout=min(0.05, remaining))
                    break
                except queue.Empty:
                    continue
            if isinstance(process, OSError):
                raise process
            self._process = process
            handoff.set()
            self._job = windows_job(process, MEMORY_MIB * 1024 * 1024)
            self._monitor = ProcessMonitor(process)
            self._replies = queue.Queue(maxsize=1)
            threading.Thread(target=self._read, args=(process, self._replies),
                             daemon=True).start()
        except BaseException:
            if self._process is None:
                abandoned.set()
                handoff.set()
            self.close()
            raise

    def _expire(self, process, deadline):
        with self._lock:
            if process is self._process and deadline == self._deadline:
                self.close()

    def _set_expiry(self, seconds):
        if self._timer is not None:
            self._timer.cancel()
        self._deadline = time.monotonic() + seconds
        self._timer = threading.Timer(seconds, self._expire, args=(self._process, self._deadline))
        self._timer.daemon = True
        self._timer.start()

    def invalidate(self):
        # Stop and speech onset cannot wait for a native provider.
        if self._revoked.is_set():
            return
        self._revoked.set()
        process = self._process
        if process is not None:
            try:
                process.kill()
            except OSError:
                pass
        threading.Thread(target=self._reap_revoked, args=(process,), daemon=True).start()

    def _reap_revoked(self, process):
        with self._lock:
            if self._revoked.is_set() and process is self._process:
                try:
                    self.close()
                except (ObservationError, OSError):
                    pass

    def close(self):
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            process = self._process
            self._window = None
            self._crop = None
            self._deadline = 0
            if self._job is not None:
                self._job.Close()
                self._job = None
            if process is not None:
                if process.poll() is None:
                    process.kill()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired as exc:
                    self._revoked.set()
                    raise ObservationError("The native accessibility process did not exit.") from exc
                process.stdin.close()
                process.stdout.close()
                self._process = None
            if self._owner is not None:
                self._owner.join(timeout=2)
                if self._owner.is_alive():
                    self._revoked.set()
                    raise ObservationError("The native accessibility owner did not exit.")
                self._owner = None
            self._monitor = None
            self._replies = None

    def _checkpoint(self):
        if self._revoked.is_set() or self._cancelled():
            raise ObservationError("The desktop observation stopped or paused.")
        if time.monotonic() >= self._deadline:
            raise ObservationError("The desktop scope expired.")

    def _call(self, action, **arguments):
        if self._process is None:
            raise ObservationError("Refresh the desktop scope first.")
        try:
            self._checkpoint()
            deadline = time.monotonic() + REQUEST_SECONDS
            payload = json.dumps({"action": action, **arguments}, ensure_ascii=True).encode("ascii") + b"\n"
            if len(payload) > 4096:
                raise ObservationError("The native request exceeds its size limit.")
            self._process.stdin.write(payload)
            self._process.stdin.flush()
            while True:
                self._checkpoint()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ObservationError("The native accessibility request timed out.")
                check_resident(self._monitor, MEMORY_MIB * 1024 * 1024, self._checkpoint)
                try:
                    line = self._replies.get(timeout=min(0.05, remaining))
                    break
                except queue.Empty:
                    continue
            self._checkpoint()
            if line is None:
                raise ObservationError("The native accessibility process closed.")
            result = json.loads(line)
            if set(result) == {"error"}:
                raise ObservationError(result["error"])
            if set(result) != {"result"} or not isinstance(result["result"], dict):
                raise ObservationError("Invalid native accessibility response.")
            check_resident(self._monitor, MEMORY_MIB * 1024 * 1024, self._checkpoint)
            self._checkpoint()
            if time.monotonic() >= deadline:
                raise ObservationError("The native accessibility request timed out.")
            return result["result"]
        except Exception as exc:
            self.close()
            if isinstance(exc, ObservationError):
                raise
            raise ObservationError("The native accessibility process failed or exceeded its limits.") from exc

    def list_windows(self):
        with self._lock:
            self._revoked.clear()
            self.close()
            if self._revoked.is_set() or self._cancelled():
                raise ObservationError("The desktop observation stopped or paused.")
            self._start()
            self._set_expiry(LIST_SECONDS)
            return self._call("list")

    def grant(self, window_id):
        with self._lock:
            if (not isinstance(window_id, str) or len(window_id) != 32
                    or any(char not in "0123456789abcdef" for char in window_id)):
                raise ObservationError("Invalid window identity.")
            self._window = self._call("grant", window_id=window_id)
            self._set_expiry(SCOPE_SECONDS)
            return {**self._window, "valid_for_seconds": SCOPE_SECONDS}

    def binding(self):
        with self._lock:
            if not self.available:
                raise ObservationError("Share one non-private window first.")
            current = self._call("check")
            if current != self._window:
                self.close()
                raise ObservationError("The shared window changed.")
            return digest(current)

    def observe(self, expected):
        with self._lock:
            if self.binding() != expected:
                raise ObservationError("The desktop scope changed. Request a new preview.")
            result = self._call("observe")
            if result.get("window") != self._window or self.binding() != expected:
                self.close()
                raise ObservationError("The shared window changed during observation.")
            return result

    def share_crop(self, path, bounds):
        with self._lock:
            self._revoked.clear()
            self.close()
            if self._revoked.is_set() or self._cancelled():
                raise ObservationError("The desktop observation stopped or paused.")
            release = approved_release()
            self._set_expiry(SCOPE_SECONDS)
            try:
                self._checkpoint()
                self._crop = CropGrant.issue(path, bounds, self._checkpoint)
                self._checkpoint()
                return {**self._crop.public(), "language": release.model["language"],
                        "valid_for_seconds": SCOPE_SECONDS}
            except BaseException:
                self.close()
                raise

    def crop_binding(self):
        with self._lock:
            self._checkpoint()
            if self._crop is None:
                raise ObservationError("Share one non-private image crop first.")
            return self._crop.binding(approved_release())

    def read_crop(self, expected):
        with self._lock:
            if self.crop_binding() != expected:
                raise ObservationError("The crop or OCR approval changed. Request a new preview.")
            try:
                result = self._crop.read(approved_release(), self._checkpoint)
                if self.crop_binding() != expected:
                    raise ObservationError("The crop or OCR approval changed.")
                return result
            except BaseException:
                self.close()
                raise

    def review(self, name, expected):
        with self._lock:
            if name == "observe_desktop" and self.binding() == expected:
                return dict(self._window)
            if name == "ocr_shared_crop" and self.crop_binding() == expected:
                return {**self._crop.public(), "language": approved_release().model["language"]}
            raise ObservationError("The desktop scope changed. Request a new preview.")

    def revalidate(self, observation_id, control_id=None):
        """Return current evidence only. An effect needs independent policy checks."""
        with self._lock:
            self.binding()
            return self._call("revalidate", observation_id=observation_id, control_id=control_id)
