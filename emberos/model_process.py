"""Native process inspection for CPU resource and listener ownership checks."""
import os
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from emberos.model_packs import ModelError


RSS_RETRY_SECONDS = 0.05
RSS_RETRY_INTERVAL = 0.005


class MissingResidentSample(ModelError):
    """Linux status exists but has no VmRSS entry."""


class ProcessMonitor:
    """Inspect only the native child that the service owns."""

    def __init__(self, process, *, retain_leader=False):
        self.process = process
        self.pid = process.pid
        self.retain_leader = retain_leader and os.name != "nt"
        self.waitid = self.retain_leader and all(hasattr(os, name) for name in ("waitid", "WNOWAIT"))
        if not sys.platform.startswith("linux"):
            try:
                import psutil
            except ImportError as exc:
                raise ModelError("Native model inspection requires the local psutil package.") from exc
            self._native = None
            if (self.retain_leader and not self.waitid) or self.is_running():
                try:
                    self._native = psutil.Process(self.pid)
                except psutil.Error as exc:
                    if self.retain_leader or self.is_running():
                        raise ModelError("Cannot inspect the native model process.") from exc

    def is_running(self):
        if self.waitid:
            # Retain the child PID until the private group has been terminated.
            # No other process can acquire that PID while the child is a zombie.
            status = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            return status is None or status.si_pid == 0
        if self.retain_leader:
            # Some macOS Python builds lack waitid. Inspect the unreaped child
            # through the required native process package instead.
            import psutil
            try:
                return self._native.status() != psutil.STATUS_ZOMBIE
            except psutil.Error as exc:
                raise ModelError("Cannot inspect the private model process.") from exc
        return self.process.poll() is None

    def resident_bytes(self):
        if sys.platform.startswith("linux"):
            with open(f"/proc/{self.pid}/status", encoding="ascii") as stream:
                for line in stream:
                    if line.startswith("VmRSS:"):
                        fields = line.split()
                        if len(fields) != 3 or fields[2] != "kB" or not fields[1].isdecimal():
                            raise ModelError("Invalid local model memory reading.")
                        return int(fields[1]) * 1024
            raise MissingResidentSample("Cannot inspect the local model memory.")
        try:
            return self._native.memory_info().rss
        except Exception as exc:
            raise ModelError("Cannot inspect the local model memory.") from exc

    def has_children(self):
        if sys.platform.startswith("linux"):
            tasks = Path(f"/proc/{self.pid}/task")
            for thread in tasks.iterdir():
                try:
                    if (thread / "children").read_text(encoding="ascii").strip():
                        return True
                except FileNotFoundError:
                    # A thread may exit after enumeration. A live thread with
                    # no children file is an inspection failure.
                    try:
                        thread.stat()
                    except FileNotFoundError:
                        continue
                    raise
            return False
        try:
            return bool(self._native.children())
        except Exception as exc:
            raise ModelError("Cannot inspect the native model child processes.") from exc

    def owns_connection(self, local, remote):
        """Match both connected endpoints to an accepted socket of this child."""
        if not self.is_running():
            return False
        if sys.platform.startswith("linux"):
            return self._linux_connection(local, remote)
        try:
            import psutil
            return any(c.status == psutil.CONN_ESTABLISHED and c.laddr == remote
                       and c.raddr == local for c in self._native.net_connections(kind="tcp"))
        except psutil.Error as exc:
            raise ModelError("Cannot verify the local model listener identity.") from exc

    def pause(self):
        if self.is_running():
            if os.name == "nt":
                self._native.suspend()
            else:
                os.kill(self.pid, signal.SIGSTOP)
                deadline = time.monotonic() + 1
                while self.is_running() and time.monotonic() < deadline:
                    if sys.platform.startswith("linux"):
                        status = Path(f"/proc/{self.pid}/status").read_text(encoding="ascii")
                        state = next(line.split()[1] for line in status.splitlines()
                                     if line.startswith("State:"))
                        if state in ("T", "t"):
                            return
                    else:
                        import psutil
                        if self._native.status() == psutil.STATUS_STOPPED:
                            return
                    time.sleep(0.005)
                if self.is_running():
                    raise ModelError("Cannot pause the native model process.")

    def resume(self):
        if self.is_running():
            if os.name == "nt":
                self._native.resume()
            else:
                os.kill(self.pid, signal.SIGCONT)

    def _linux_connection(self, local, remote):
        def endpoint(value):
            address, port = value.split(":")
            return socket.inet_ntoa(int(address, 16).to_bytes(4, sys.byteorder)), int(port, 16)

        # The TCP table supplies the socket inode. The child's file descriptors
        # prove ownership of that exact connected socket, rather than its port.
        proc = Path(f"/proc/{self.pid}")
        inodes = set()
        with (proc / "net" / "tcp").open(encoding="ascii") as table:
            next(table)
            for line in table:
                fields = line.split()
                if (fields[3] == "01" and endpoint(fields[1]) == remote
                        and endpoint(fields[2]) == local):
                    inodes.add(f"socket:[{fields[9]}]")
        if not inodes:
            return False
        for descriptor in (proc / "fd").iterdir():
            try:
                if str(descriptor.readlink()) in inodes:
                    return self.is_running()
            except FileNotFoundError:
                continue
        return False


def bounded_command(command, capacity_mib):
    """Apply the Linux parent lifetime and CPU address-space cap before exec."""
    if not sys.platform.startswith("linux"):
        return command
    code = (
        "import ctypes, os, resource, signal, sys\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]\n"
        "if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:\n"
        "    raise OSError(ctypes.get_errno(), 'Cannot set model parent lifetime')\n"
        "if os.getppid() != int(sys.argv[1]):\n"
        "    sys.exit(1)\n"
        "if sys.argv[2]:\n"
        "    limit = int(sys.argv[2]) * 1024 * 1024\n"
        "    soft, hard = resource.getrlimit(resource.RLIMIT_AS)\n"
        "    for existing in (soft, hard):\n"
        "        if existing != resource.RLIM_INFINITY:\n"
        "            limit = min(limit, existing)\n"
        "    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))\n"
        "os.execv(sys.argv[3], sys.argv[3:])\n"
    )
    capacity = "" if capacity_mib is None else str(capacity_mib)
    if getattr(sys, "frozen", False):
        raise ModelError("The model runtime requires a separate Python interpreter.")
    return [sys.executable, "-I", "-B", "-S", "-c", code, str(os.getpid()), capacity, *command]



def release_process(process, *, private_session=False):
    if private_session and os.name != "nt":
        if process.returncode is not None:
            raise ModelError("The private process identity expired before cleanup.")
        # The gated worker owns this group from launch. Its leader has not
        # been reaped, even if it exited before a descendant closed a pipe.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)
        return
    if process.poll() is None:
        # Model launches own a native session on POSIX. Signal only that
        # session when its leader is still the owned child.
        try:
            if os.name != "nt" and os.getpgid(process.pid) == process.pid:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
            else:
                process.terminate()
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)


def check_resident(monitor, capacity_bytes, checkpoint):
    from emberos.model_http import RuntimeFailure
    if not monitor.is_running():
        return
    retry_deadline = None
    while True:
        try:
            resident = monitor.resident_bytes()
            break
        except MissingResidentSample:
            # Linux can release the address space before waitid reports exit.
            # Only an absent VmRSS entry permits this bounded retry.
            if retry_deadline is None:
                retry_deadline = time.monotonic() + RSS_RETRY_SECONDS
            checkpoint()
            if not monitor.is_running():
                return
            remaining = retry_deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(RSS_RETRY_INTERVAL, remaining))
            checkpoint()
            if not monitor.is_running():
                return
            if time.monotonic() >= retry_deadline:
                raise
    if resident > capacity_bytes:
        raise RuntimeFailure("The local model exceeded its resident memory limit.")
    if monitor.is_running() and monitor.has_children():
        raise RuntimeFailure("The local model started an unsupported child process.")


def windows_job(process, capacity_bytes, *, cpu_seconds=None):
    """Bind the native child to a Windows job with a memory limit."""
    if os.name != "nt":
        return None
    try:
        import pywintypes
        import win32api
        import win32con
        import win32job
    except ImportError as exc:
        raise ModelError("The Windows model runtime requires the local pywin32 package.") from exc

    handle = None
    try:
        handle = win32job.CreateJobObject(None, None)
        limits = win32job.QueryInformationJobObject(
            handle, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS)
        limits["BasicLimitInformation"]["ActiveProcessLimit"] = 1
        limits["ProcessMemoryLimit"] = capacity_bytes
        if cpu_seconds is not None:
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_PROCESS_TIME
            limits["BasicLimitInformation"]["PerProcessUserTimeLimit"] = cpu_seconds * 10_000_000
        win32job.SetInformationJobObject(handle, win32job.JobObjectExtendedLimitInformation, limits)
        child = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE,
                                     False, process.pid)
        try:
            win32job.AssignProcessToJobObject(handle, child)
        finally:
            child.Close()
        return handle
    except pywintypes.error as exc:
        if handle is not None:
            handle.Close()
        if process.poll() is not None:
            return None
        raise ModelError("Cannot apply the Windows model process limits.") from exc


def supervise(process, operation, checkpoint, capacity_bytes, *, pause=None, wait=None,
              private_session=False, cpu_seconds=None):
    """Wait for real child I/O while the caller checks Stop and memory."""
    results = queue.Queue(maxsize=1)
    worker = None
    job_handle = None
    try:
        monitor = ProcessMonitor(process, retain_leader=private_session)
        checkpoint()
        check_resident(monitor, capacity_bytes, checkpoint)
        if monitor.is_running():
            job_handle = windows_job(process, capacity_bytes, cpu_seconds=cpu_seconds)
        if private_session and os.name == "nt" and job_handle is None:
            raise ModelError("Cannot contain the private model process.")

        def request():
            try:
                results.put((True, operation(monitor)))
            except Exception as exc:
                results.put((False, exc))

        checkpoint()
        worker = threading.Thread(target=request, daemon=True)
        worker.start()
        while True:
            checkpoint()
            if pause is not None and wait is not None and pause():
                monitor.pause()
                try:
                    wait()
                finally:
                    monitor.resume()
                checkpoint()
            try:
                success, result = results.get(timeout=0.05)
            except queue.Empty:
                check_resident(monitor, capacity_bytes, checkpoint)
                continue
            checkpoint()
            check_resident(monitor, capacity_bytes, checkpoint)
            if not success:
                raise result
            return result
    finally:
        try:
            release_process(process, private_session=private_session)
        finally:
            if job_handle is not None:
                job_handle.Close()
            if worker is not None:
                worker.join(timeout=2)
