"""Native, model-free checks with temporary copies of actual project resources."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.bitnet_manager import BitNetManager
from emberos.config import Config, ROOT_DIR, available_cpus
from emberos.model_http import (MAX_RESPONSE_BYTES, RuntimeFailure, completion_payload,
                                completion_text, owned_request)
from emberos.model_packs import (ModelError, ModelTimeout, check_gguf, file_digest,
                                 read_pack, verify_files)
from emberos.model_process import ProcessMonitor, bounded_command, release_process, supervise


class LocalModels(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        for source in (ROOT_DIR / "README.md", ROOT_DIR / "config" / "default.json",
                       ROOT_DIR / "emberos" / "agent.py"):
            shutil.copy2(source, self.project / source.name)
        self.config = Config(
            model_path=str(self.root / "missing.gguf"),
            model_pack_dir=str(self.root / "packs"),
            memory_db_path=str(self.root / "memory.db"),
            vector_store_path=str(self.root / "vectors"),
        )
        self.messages = [{"role": "user", "content":
                          (self.project / "default.json").read_text(encoding="utf-8")}]

    def local_server(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        log = tempfile.TemporaryFile()
        self.addCleanup(log.close)
        child = subprocess.Popen(
            [sys.executable, "-B", "-m", "http.server", str(port), "--bind", "127.0.0.1",
             "--directory", str(self.project)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)
        self.addCleanup(release_process, child)
        monitor = ProcessMonitor(child)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                result = owned_request(monitor, port, "GET", "/default.json",
                                       deadline=min(deadline, time.monotonic() + 0.5))
                self.assertEqual(result, (200, (self.project / "default.json").read_bytes()))
                return child, port, monitor, log
            except RuntimeFailure:
                if child.poll() is not None:
                    raise
                time.sleep(0.02)
        self.fail("The local file server did not become ready.")

    def test_pack_checks_actual_files(self):
        path = self.project / "README.md"
        expected = hashlib.sha256((ROOT_DIR / "README.md").read_bytes()).hexdigest()
        self.assertEqual(file_digest(path, lambda: None), expected)
        verify_files({path: expected}, lambda: None)
        path.write_bytes((self.project / "default.json").read_bytes())
        with self.assertRaisesRegex(ModelError, "SHA-256"):
            verify_files({path: expected}, lambda: None)

    def test_non_model_project_files_fail_format_and_manifest_checks(self):
        with self.assertRaisesRegex(ModelError, "GGUF"):
            check_gguf(self.project / "README.md")
        shutil.copy2(self.project / "default.json", self.project / "pack.json")
        with self.assertRaisesRegex(ModelError, "incompatible"):
            read_pack(self.project)

    def test_generation_input_limits_and_invalid_reply(self):
        payload = completion_payload(self.messages, 0.7, 24, self.config.context_size)
        self.assertEqual(payload["messages"], self.messages)
        self.assertEqual(payload["max_tokens"], 24)
        with self.assertRaisesRegex(ModelError, "input limit"):
            completion_payload([{"role": "user", "content":
                                 (self.project / "agent.py").read_text(encoding="utf-8")}],
                               0.7, 24, self.config.context_size)
        with self.assertRaisesRegex(ModelError, "generation limits"):
            completion_payload(self.messages, 0.7, self.config.context_size,
                               self.config.context_size)
        with self.assertRaisesRegex(ModelError, "Invalid or incomplete"):
            completion_text((self.project / "default.json").read_bytes())

    def test_native_cpu_command_limits(self):
        manager = BitNetManager(self.config)
        # Inspect the actual command without creating a model or running it.
        arguments = manager._command(self.config.abs_model_path,
                                     manager.server_binary, self.root / "key", 0)
        self.assertEqual(arguments[arguments.index("--n-gpu-layers") + 1], "0")
        self.assertEqual(arguments[arguments.index("--host") + 1], "127.0.0.1")
        self.assertLessEqual(int(arguments[arguments.index("--threads") + 1]),
                             min(2, available_cpus()))
        self.assertEqual(arguments[arguments.index("--parallel") + 1], "1")

    def test_missing_pack_stop_and_reset(self):
        manager = BitNetManager(self.config)
        with self.assertRaisesRegex(ModelError, "No compatible"):
            manager.complete(self.messages)
        self.assertFalse(manager.available())
        self.assertEqual(manager.get_server_status(), "stopped")
        manager.stop_server()
        with self.assertRaises(InterruptedError):
            manager.complete(self.messages)
        self.assertTrue(manager.restart_server())
        with self.assertRaisesRegex(ModelError, "No compatible"):
            manager.complete(self.messages)
        self.assertIsNone(manager._proc)

    def test_language_request_and_model_free_startup(self):
        old = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root / "journal"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", old)
        agent = EmberAgent(self.config)
        self.addCleanup(agent.stop)
        agent.start()
        self.assertEqual(agent.bitnet.get_server_status(), "stopped")
        self.assertIsNone(agent.vector_store)
        response = agent.run_once(f'list files in "{self.project}"')
        self.assertIn("unavailable", response)
        self.assertIsNone(agent.pending_confirmation)
        preview = agent.run_operations([{"id": "list", "depends_on": [], "tool": "list_dir",
                                         "params": {"path": str(self.project)}}])
        self.assertIn(str(self.project), preview)
        response = agent.decide_preview("approve", agent.pending_confirmation["identity"])
        self.assertIn("README.md", response)
        self.assertIn("default.json", response)
        self.assertEqual(agent.bitnet.get_server_status(), "stopped")
        with self.assertRaisesRegex(ModelError, "No compatible"):
            agent.llm.chat(self.messages)
        self.assertEqual(agent.bitnet.get_server_status(), "stopped")

    def test_owned_transport_reads_actual_file_and_bounds_reply(self):
        child, port, monitor, _ = self.local_server()
        self.assertGreater(monitor.resident_bytes(), 0)
        self.assertFalse(monitor.has_children())
        archive = self.project / "source.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
            for source in (ROOT_DIR / "emberos" / "tools.py", ROOT_DIR / "emberos" / "snapshot.py"):
                output.write(source, source.name)
        self.assertGreater(archive.stat().st_size, MAX_RESPONSE_BYTES)
        self.assert_http_error_releases_socket(
            port, lambda: owned_request(monitor, port, "GET", "/source.zip", deadline=time.monotonic() + 2),
            ModelError, "size limit")
        self.assertIsNone(child.poll())

    def assert_http_error_releases_socket(self, port, request, error_type, message):
        def sockets():
            if not sys.platform.startswith("linux"):
                import psutil
                # A closed socket can remain in the TCP table until teardown ends.
                return {connection.laddr for connection in psutil.Process().net_connections(kind="tcp")
                        if connection.raddr and connection.raddr.port == port
                        and connection.status in (psutil.CONN_ESTABLISHED, psutil.CONN_CLOSE_WAIT)}
            # Match descriptors only to this child server's connected port.
            loopback = int.from_bytes(socket.inet_aton("127.0.0.1"), sys.byteorder)
            remote = f"{loopback:08X}:{port:04X}"
            with Path("/proc/self/net/tcp").open(encoding="ascii") as table:
                next(table)
                inodes = {f"socket:[{fields[9]}]" for line in table
                          if (fields := line.split())[2] == remote}
            result = set()
            for descriptor in Path("/proc/self/fd").iterdir():
                try:
                    target = str(descriptor.readlink())
                except FileNotFoundError:
                    continue
                if target in inodes:
                    result.add(target)
            return result

        before = sockets()
        try:
            request()
        except error_type as error:
            # Keep the traceback alive while the native socket check runs.
            self.assertIn(message, str(error))
            self.assertEqual(sockets(), before)
        else:
            self.fail("The HTTP request did not fail as expected.")

    def test_rejected_http_response_releases_socket_with_live_exception(self):
        child, port, monitor, _ = self.local_server()
        self.assert_http_error_releases_socket(
            port, lambda: owned_request(monitor, port, "GET", "/missing.gguf", deadline=time.monotonic() + 2),
            RuntimeFailure, "rejected the request")
        self.assertIsNone(child.poll())

    def test_unverified_control_listener_releases_socket_with_live_exception(self):
        from emberos.local_access import LocalAccess
        from emberos.voice import LocalTaskClient
        from unittest.mock import patch
        child, port, _, _ = self.local_server()
        with patch.dict(os.environ, {"EMBEROS_RUNTIME_DIR": str(self.root / "runtime")}):
            access = LocalAccess(port)
            try:
                self.assert_http_error_releases_socket(
                    port, LocalTaskClient(port).status, PermissionError, "did not prove its identity")
            finally:
                access.close()
        self.assertIsNone(child.poll())

    def test_unrelated_listener_receives_no_request(self):
        _, _, owner, _ = self.local_server()
        other, port, _, log = self.local_server()
        log.seek(0, os.SEEK_END)
        size = log.tell()
        with self.assertRaisesRegex(RuntimeFailure, "listener identity"):
            owned_request(owner, port, "GET", "/README.md",
                          deadline=time.monotonic() + 0.25)
        log.seek(0, os.SEEK_END)
        self.assertEqual(log.tell(), size)
        self.assertIsNone(other.poll())

    def test_legacy_client_never_sends_data_to_an_unapproved_listener(self):
        from emberos.llm_client import LLMClient
        child, port, _, log = self.local_server()
        client = LLMClient(port=port)
        client.runtime.config = self.config
        client.runtime.config.server_port = port
        log.seek(0, os.SEEK_END)
        size = log.tell()
        with self.assertRaisesRegex(ModelError, "No compatible"):
            client.chat(self.messages)
        log.seek(0, os.SEEK_END)
        self.assertEqual(log.tell(), size)
        self.assertIsNone(child.poll())

    def test_supervision_releases_live_child_on_stop(self):
        child, port, _, _ = self.local_server()
        started, stopped = threading.Event(), threading.Event()

        def operation(monitor):
            owned_request(monitor, port, "GET", "/README.md", deadline=time.monotonic() + 3)
            started.set()
            return child.wait()

        def checkpoint():
            if stopped.is_set():
                raise InterruptedError("Task stopped.")

        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(supervise, child, operation, checkpoint,
                                     self.config.model_memory_mib * 1024 * 1024)
            try:
                self.assertTrue(started.wait(5))
                self.assertIsNone(child.poll())
            finally:
                stopped.set()
            with self.assertRaises(InterruptedError):
                result.result(timeout=5)
        self.assertIsNotNone(child.poll())

    def test_model_connection_error_does_not_retry_a_stopped_job(self):
        child, port, _, _ = self.local_server()
        stopped = threading.Event()
        attempts = []

        def operation(monitor):
            attempts.append(port)
            release_process(child)
            try:
                owned_request(monitor, port, "GET", "/README.md",
                              deadline=time.monotonic() + 1)
            except RuntimeFailure:
                stopped.set()
                raise

        def checkpoint():
            if stopped.is_set():
                raise InterruptedError("Task stopped.")

        with self.assertRaises(InterruptedError):
            supervise(child, operation, checkpoint, self.config.model_memory_mib * 1024 * 1024)
        self.assertEqual(attempts, [port])
        self.assertIsNotNone(child.poll())

    def test_model_success_after_stop_discards_the_reply(self):
        child, port, _, _ = self.local_server()
        stopped = threading.Event()
        received = []

        def operation(monitor):
            _, body = owned_request(monitor, port, "GET", "/README.md",
                                    deadline=time.monotonic() + 2)
            received.append(body)
            stopped.set()
            return body

        def checkpoint():
            if stopped.is_set():
                raise InterruptedError("Task stopped.")

        with self.assertRaises(InterruptedError):
            supervise(child, operation, checkpoint, self.config.model_memory_mib * 1024 * 1024)
        self.assertEqual(received, [(self.project / "README.md").read_bytes()])
        self.assertIsNotNone(child.poll())

    def test_pause_and_resume_owned_process(self):
        from emberos.request_control import Job
        child, port, _, _ = self.local_server()
        job = Job("process-check", 1, True)
        started = threading.Event()

        def operation(monitor):
            owned_request(monitor, port, "GET", "/README.md", deadline=time.monotonic() + 3)
            started.set()
            return child.wait()

        def checkpoint():
            if job.cancelled.is_set():
                raise InterruptedError("Task stopped.")

        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(
                supervise, child, operation, checkpoint,
                self.config.model_memory_mib * 1024 * 1024,
                pause=lambda: job.state in ("pausing", "paused"), wait=job.checkpoint)
            try:
                self.assertTrue(started.wait(5))
                self.assertTrue(job.control("pause"))
                with job.condition:
                    self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=3))
                if sys.platform.startswith("linux"):
                    status = Path(f"/proc/{child.pid}/status").read_text()
                    state = next(line for line in status.splitlines() if line.startswith("State:"))
                    self.assertEqual(state.split()[1], "T")
                self.assertIsNone(child.poll())
                self.assertTrue(job.control("resume"))
                # The server must serve another actual file after resume.
                self.assertEqual(
                    owned_request(ProcessMonitor(child), port, "GET", "/default.json",
                                  deadline=time.monotonic() + 3)[1],
                    (self.project / "default.json").read_bytes())
            finally:
                job.control("interrupt")
            with self.assertRaises(InterruptedError):
                result.result(timeout=5)
        self.assertIsNotNone(child.poll())

    def test_paused_child_releases_at_model_deadline(self):
        from emberos.request_control import Job
        child, _, _, _ = self.local_server()
        job = Job("model-deadline", 1, True)
        manager = BitNetManager(self.config)
        manager.cancelled = job.cancelled.is_set
        manager.paused = lambda: job.state in ("pausing", "paused")
        manager.wait_at_pause = job.checkpoint
        self.assertTrue(job.control("pause"))
        deadline = time.monotonic() + 1
        try:
            with self.assertRaisesRegex(ModelTimeout, "time limit"):
                supervise(child, lambda owner: child.wait(),
                          lambda: manager._checkpoint(deadline),
                          self.config.model_memory_mib * 1024 * 1024,
                          pause=manager.paused, wait=lambda: manager._wait_paused(deadline))
            self.assertEqual(job.state, "paused")
            self.assertIsNotNone(child.poll())
        finally:
            job.control("interrupt")

    def test_supervision_releases_live_child_on_time_limit(self):
        child, _, _, _ = self.local_server()
        deadline = time.monotonic() + 0.15

        def checkpoint():
            if time.monotonic() >= deadline:
                raise ModelError("The local model request reached its time limit.")

        with self.assertRaisesRegex(ModelError, "time limit"):
            supervise(child, lambda monitor: child.wait(), checkpoint,
                      self.config.model_memory_mib * 1024 * 1024)
        self.assertIsNotNone(child.poll())

    def test_supervision_releases_child_that_exceeds_memory_limit(self):
        child, _, monitor, _ = self.local_server()
        limit = monitor.resident_bytes() // 2
        with self.assertRaisesRegex(RuntimeFailure, "memory limit"):
            supervise(child, lambda owner: child.wait(), lambda: None, limit)
        self.assertIsNotNone(child.poll())

    def test_native_address_space_command(self):
        if sys.platform.startswith("linux"):
            command = [sys.executable, "-B", "-c",
                       "import resource; print(resource.getrlimit(resource.RLIMIT_AS)[0])"]
            observed = int(subprocess.check_output(
                bounded_command(command, self.config.model_memory_mib), timeout=5))
            self.assertGreater(observed, 0)
            self.assertLessEqual(observed, self.config.model_memory_mib * 1024 * 1024)
        else:
            command = [sys.executable, "--version"]
            self.assertEqual(bounded_command(command, self.config.model_memory_mib), command)


if __name__ == "__main__":
    unittest.main()
