"""Needle trust and typed control checks with real project files and processes."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from xml.etree import ElementTree

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config, ROOT_DIR, NEEDLE_TRUST_FILES
from emberos.interpreter import validate_steps
from emberos.model_catalog import MIB, ModelError, load_catalog, read_json_file, native_arch
from emberos.model_http import RuntimeFailure
from emberos.model_process import (MissingResidentSample, ProcessMonitor, bounded_command,
                                   check_resident, release_process, supervise)
from emberos.model_runtime import check_native_binary
from emberos.needle import (MANIFEST, MANIFEST_SHA256, WORKER, WORKER_SHA256, MAX_CAPABILITIES,
                            capacity_mib, decode, embedding_spec, install_engine, propose, runtime, schemas,
                            worker_source, _explicit_path, _needs_path, _scope_supported, _suppression_hint, UNCERTAIN)
from emberos.needle_worker import retrieval_text
from emberos.platform_runtime import background_process_flags
from emberos.policy import PolicyError, digest, local_path
from emberos.request_control import AgentServer, Job
from emberos.service import AgentAPIHandler


class NeedleBoundary(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "README.md"
        shutil.copyfile(ROOT_DIR / "README.md", self.source)
        previous = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root / "journal"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", previous)
        self.config = Config(model_family="needle-3", model_pack_dir=str(self.root / "packs"),
                             memory_db_path=str(self.root / "memory.db"))
        self.agent = EmberAgent(self.config)
        self.addCleanup(self.agent.stop)
        self.entry = load_catalog()["needle-3"]

    def offer(self):
        return {item["name"]: item for item in self.agent.tools.list_tools()}

    def preview(self, name, params, *, offered=None):
        descriptors = self.agent.tools.list_tools() if offered is None else offered
        steps = [{"id": "1", "depends_on": [], "tool": name, "params": params}]
        return self.agent._run(lambda: self.agent._dispatch_proposals(
            steps, force_preview=True, expected_registry=digest(descriptors)))

    def test_release_and_worker_pins_are_in_package(self):
        manifest = read_json_file(MANIFEST, expected=MANIFEST_SHA256)
        self.assertEqual(manifest["version"], "4.2.2")
        self.assertEqual(manifest["revision"], "7a7cdaecce37d83bea9060a1b8be81daba02c00c")
        self.assertEqual(manifest["publisher_manifest_sha256"],
                         "bf121e6c66e933b0a310d39e36606509aff1e1aa4ff63aa7544683ee32b5e1a7")
        self.assertEqual(set(manifest["platforms"]),
                         {system + "-" + arch for system in ("darwin", "linux", "win32")
                          for arch in ("arm64", "x86_64")})
        self.assertEqual(runtime(), manifest["platforms"][sys.platform + "-" + native_arch()])
        self.assertEqual(hashlib.sha256(worker_source().encode()).hexdigest(), WORKER_SHA256)
        wix = ElementTree.parse(ROOT_DIR / "installer" / "emberos.wxs")
        sources = [node.attrib["Source"].replace("\\", "/") for node in
                   wix.findall(".//{http://schemas.microsoft.com/wix/2006/wi}File")]
        for name in ("needle.py", "needle_worker.py", "needle_runtimes.json", "interpreter.py"):
            self.assertIn(f"$(var.ProjectRoot)/emberos/{name}", sources)
        script = self.root / "emberos.nsi"
        icon = self.root / "EmberOS Setup.ico"
        subprocess.run([sys.executable, "-B", str(ROOT_DIR / "scripts/generate_icon.py"), str(icon)],
                       cwd=self.root, check=True, capture_output=True, timeout=20)
        subprocess.run([sys.executable, "-B", str(ROOT_DIR / "installer/package.py"),
                        "nsis", str(script), str(self.root / "EmberOS Setup.exe"), "--icon", str(icon)],
                       cwd=self.root, check=True, capture_output=True, timeout=20)
        nsis = script.read_text(encoding="utf-8-sig")
        resources = [ROOT_DIR / "emberos" / name for name in
                     ("needle.py", "needle_worker.py", "needle_runtimes.json", "interpreter.py")]
        for path in resources:
            quoted = str(path).replace("$", "$$").replace('"', r'$\"')
            self.assertIn(f'File "{quoted}"', nsis)

    def test_worker_substitution_and_links_rejected(self):
        copied = self.root / WORKER.name
        shutil.copyfile(WORKER, copied)
        self.assertEqual(worker_source(copied), worker_source())
        alias = self.root / "linked-worker.py"
        os.link(copied, alias)
        with self.assertRaisesRegex(ModelError, "one link"):
            worker_source(alias)
        alias.unlink()
        if os.name != "nt":
            alias.symlink_to(copied)
            try:
                with self.assertRaisesRegex(ModelError, "Links"):
                    worker_source(alias)
            finally:
                alias.unlink()
        shutil.copyfile(self.source, copied)
        with self.assertRaisesRegex(ModelError, "verification"):
            worker_source(copied)
        for path in NEEDLE_TRUST_FILES:
            with self.assertRaisesRegex(PolicyError, "model trust files"):
                local_path(str(path))

    def test_offline_cactus_import_rejects_wrong_media(self):
        pin = runtime()
        with self.assertRaisesRegex(ModelError, "filename"):
            install_engine(self.config, self.source)
        wrong = self.root / pin["wheel"]
        shutil.copyfile(self.source, wrong)
        with self.assertRaisesRegex(ModelError, "byte count"):
            install_engine(self.config, wrong)
        self.assertFalse(Path(self.config.model_pack_dir).exists())
        with self.assertRaisesRegex(ModelError, "native shared library"):
            check_native_binary(wrong, shared_library=True)

    def test_missing_explicit_needle_never_starts_text_runtime(self):
        self.assertFalse(self.agent.bitnet.available("proposals"))
        result = self.agent.run_once("List my pending tasks.")
        self.assertIn("Import the verified Needle model", result)
        self.assertIsNone(self.agent.pending_confirmation)
        self.assertEqual(self.agent.bitnet.get_server_status(), "stopped")
        self.assertIsNone(self.agent.bitnet._proc)

    def test_incompatible_model_media_rejected_before_inference(self):
        path = Path(self.config.model_pack_dir) / self.entry.family / self.entry.filename
        path.parent.mkdir(parents=True)
        shutil.copyfile(self.source, path)
        path.chmod(0o444)
        self.addCleanup(path.chmod, 0o644)
        self.assertFalse(self.agent.bitnet.available("proposals"))
        response = self.agent.run_once("List my pending tasks.")
        self.assertIn("byte count", response)
        self.assertIsNone(self.agent.pending_confirmation)
        self.assertIsNone(self.agent.bitnet._proc)

    def test_live_schema_defaults_and_constraints(self):
        offered = self.offer()
        native = {item["name"]: item["parameters"] for item in schemas(list(offered.values()))}
        self.assertEqual(set(native), set(offered))
        show = native["list_tasks"]["properties"]["show_all"]
        self.assertEqual(show["type"], "boolean")
        self.assertIs(show["default"], False)
        self.assertNotIn("show_all", native["list_tasks"]["required"])
        find = native["find_files"]
        self.assertIn("search_root", find["required"])
        days = find["properties"]["modified_within_days"]
        self.assertEqual(days["type"], ["integer", "null"])
        self.assertIsNone(days["default"])
        self.assertEqual(days["minimum"], 0)
        self.assertEqual(days["maximum"], offered["find_files"]["parameters"]["modified_within_days"]["max"])
        folders = native["batch_read_folder"]["properties"]["extensions"]
        self.assertEqual(folders["items"], offered["batch_read_folder"]["parameters"]["extensions"]["items"])
        self.assertIsNone(folders["default"])
        self.assertFalse(native["list_tasks"]["additionalProperties"])

        params = {"search_root": str(self.root), "modified_within_days": 0, "file_type": None}
        steps = [{"id": "find", "depends_on": [], "tool": "find_files", "params": params}]
        validate_steps(steps, offered)
        effective, _, _ = self.agent.tools.prepare("find_files", params)
        self.assertEqual(type(effective["modified_within_days"]), int)
        self.assertEqual(effective["modified_within_days"], 0)
        self.assertIsNone(effective["file_type"])
        args, _, _ = self.agent.tools.prepare("list_tasks", {})
        self.assertIs(args["show_all"], False)
        for value in (False, -1, days["maximum"] + 1):
            with self.subTest(value=value):
                with self.assertRaises(PolicyError):
                    validate_steps([{**steps[0], "params": {**params, "modified_within_days": value}}], offered)

    def test_retrieval_preserves_live_capabilities(self):
        descriptors = self.agent.tools.list_tools()
        native = schemas(descriptors)
        original = digest(native)
        for schema, tool in zip(native, descriptors, strict=True):
            with self.subTest(tool=tool["name"]):
                expected = tool["description"]
                if tool["parameters"]:
                    expected = tool["name"].replace("_", " ") + " " + expected
                self.assertEqual(retrieval_text(schema), expected)
        self.assertEqual(digest(native), original)

    def test_parameterless_calls_require_retrieval_agreement(self):
        offered = self.offer()
        other = offered["read_file"]["name"]
        self.assertTrue(any(not tool["parameters"] for tool in offered.values()))
        for tool in offered.values():
            with self.subTest(tool=tool["name"]):
                self.assertTrue(_scope_supported(tool, tool["name"]))
                self.assertEqual(_scope_supported(tool, other), bool(tool["parameters"]))
        self.assertIsNone(self.agent.pending_confirmation)

    def test_suppression_hint_rejects_non_proposal_data(self):
        offered = self.offer()
        native = schemas(list(offered.values()))
        first = native[0]["name"]
        for data in (native, native[:1], native[0], None):
            self.assertEqual(_suppression_hint(data, offered, str(self.source), first), UNCERTAIN)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_path_evidence_requires_the_entire_local_path(self):
        source = str(self.source)
        self.assertTrue(_explicit_path(source, source))
        self.assertTrue(_explicit_path(source, f'"{source}"'))
        self.assertFalse(_explicit_path(str(self.root), source))
        self.assertFalse(_explicit_path(self.source.name, self.source.name))
        self.assertFalse(_explicit_path(source, self.source.name))
        self.assertFalse(_explicit_path(source, self.source.read_text(encoding="utf-8")))

    def test_path_evidence_checks_each_target_and_optional_defaults(self):
        source = str(self.source)
        manifest = str(MANIFEST)
        params, _, _ = self.agent.tools.prepare("find_files", {"search_root": str(self.root)})
        self.assertFalse(_needs_path(params, str(self.root)))
        self.assertTrue(_needs_path(params, source))
        self.assertFalse(_needs_path({"paths": [source]}, source))
        self.assertTrue(_needs_path({"paths": [source, manifest]}, source))
        self.assertTrue(_needs_path({"src": source, "dst": manifest}, source))
        self.assertFalse(_needs_path({"src": source, "dst": None}, source))
        self.assertFalse(_needs_path({"title": self.source.name}, source))
        self.assertIsNone(self.agent.pending_confirmation)

    def test_semantic_retrieval_is_explicit(self):
        self.assertEqual(self.config.needle_embedding_dir, "")
        self.assertIsNone(embedding_spec(self.config))
        self.config.needle_embedding_dir = None
        with self.assertRaisesRegex(ModelError, "directory"):
            embedding_spec(self.config)
        self.assertIsNone(self.agent.bitnet._proc)

    def test_semantic_retrieval_missing_or_incompatible_pack(self):
        folder = self.root / "embedding"
        self.config.needle_embedding_dir = str(folder)
        with self.assertRaisesRegex(ModelError, "incomplete"):
            embedding_spec(self.config)
        onnx = folder / "onnx"
        onnx.mkdir(parents=True)
        shutil.copyfile(self.source, onnx / "model_quantized.onnx")
        with self.assertRaisesRegex(ModelError, "byte count"):
            embedding_spec(self.config)
        self.assertIsNone(self.agent.bitnet._proc)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_semantic_retrieval_schemas_cannot_grant_a_proposal(self):
        descriptors = self.agent.tools.list_tools()
        offered = json.dumps(schemas(descriptors)).encode()
        with self.assertRaises(PolicyError):
            decode(offered, descriptors, semantic=True)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_actual_non_proposal_data_rejected(self):
        with self.assertRaises(PolicyError):
            decode(MANIFEST.read_bytes(), self.agent.tools.list_tools())

    def test_preflight_bounds_without_native_launch(self):
        descriptors = self.agent.tools.list_tools()
        with self.assertRaisesRegex(ModelError, "input limit"):
            propose(self.agent.bitnet, self.entry, self.source.read_text(), descriptors)
        with self.assertRaisesRegex(ModelError, "bounded set"):
            propose(self.agent.bitnet, self.entry, "List my pending tasks.",
                    descriptors * (MAX_CAPABILITIES // len(descriptors) + 1))
        with self.assertRaisesRegex(ModelError, "memory budget"):
            capacity_mib(Config(model_memory_mib=128), self.entry, runtime())
        self.assertIsNone(self.agent.bitnet._proc)

    def test_preview_required_even_for_current_system_metric(self):
        description = self.offer()["cpu_info"]["description"]
        result = self.preview("cpu_info", {})
        self.assertIn(description, result)
        self.assertIn("Please check this action.", result)
        self.assertNotIn("CPU:", result)
        pending = self.agent.pending_confirmation
        self.assertIsNotNone(pending)
        self.assertEqual(self.agent.decide_preview("cancel", pending["identity"]), "Preview canceled.")

    def test_read_preview_preserves_default_and_executes_only_after_approval(self):
        task = self.agent._task_mgr.add(self.source.name)
        result = self.preview("list_tasks", {})
        self.assertIn("Show all: No", result)
        self.assertIs(self.agent.pending_confirmation["params"]["calls"][0]["params"]["show_all"], False)
        self.assertIn("Please check this action.", result)
        self.assertNotIn(task["title"], result)
        pending = self.agent.pending_confirmation
        response = self.agent.decide_preview("approve", pending["identity"])
        self.assertIn(task["title"], response)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_file_review_shows_exact_values_without_command_syntax(self):
        result = self.preview("rename_file", {"path": str(self.source), "new_name": "Trip notes.md"})
        self.assertIn(str(self.source), result)
        self.assertIn('New name: "Trip notes.md"', result)
        self.assertNotIn("rename_file", result)
        self.assertNotIn("new_name", result)
        self.assertTrue(self.source.exists())
        pending = self.agent.pending_confirmation
        self.assertEqual(self.agent.decide_preview("cancel", pending["identity"]), "Preview canceled.")
        self.assertTrue(self.source.exists())
        self.assertFalse((self.root / "Trip notes.md").exists())

    def test_registry_change_before_preview_rejects_offer(self):
        descriptors = self.agent.tools.list_tools()
        self.agent.tools._tools.pop("cpu_info")
        self.assertIn("capabilities changed", self.preview("cpu_info", {}, offered=descriptors))
        self.assertIsNone(self.agent.pending_confirmation)

    def test_registry_change_after_preview_rejects_approval(self):
        self.preview("cpu_info", {})
        pending = self.agent.pending_confirmation
        self.agent.tools._tools.pop("cpu_info")
        self.assertIn("capabilities changed", self.agent.decide_preview("approve", pending["identity"]))
        self.assertIsNone(self.agent.pending_confirmation)

    def test_specialized_delete_preview_rechecks_current_targets(self):
        self.preview("delete_files", {"paths": [str(self.source)]})
        pending = self.agent.pending_confirmation
        self.assertTrue(self.source.is_file())
        self.assertEqual(pending["action"], "registry")
        shutil.copyfile(MANIFEST, self.source)
        actual = self.source.read_bytes()
        response = self.agent.decide_preview("approve", pending["identity"])
        self.assertIn("changed", response)
        self.assertEqual(self.source.read_bytes(), actual)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_speech_pause_invalidates_preview_at_service_completion(self):
        previous = os.environ.get("EMBEROS_RUNTIME_DIR")
        os.environ["EMBEROS_RUNTIME_DIR"] = str(self.root / "runtime")
        try:
            server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, self.agent)
            self.addCleanup(server.server_close)
            job = server.start_job("needle-preview")
            self.assertIsNotNone(job)
            result = self.preview("cpu_info", {})
            self.assertTrue(server.control("voice_pause", job.ident, job.generation, "voice-event"))
            self.assertTrue(server.control("resume", job.ident, job.generation))
            code, data = server.finish_job(job, 200, {"response": result, "pending_confirmation": True})
            self.assertEqual(code, 200)
            self.assertFalse(data["pending_confirmation"])
            self.assertIn("expired", data["response"])
            self.assertIsNone(self.agent.pending_confirmation)
        finally:
            if previous is None:
                os.environ.pop("EMBEROS_RUNTIME_DIR", None)
            else:
                os.environ["EMBEROS_RUNTIME_DIR"] = previous

    def child(self):
        # A real file reader waits for the private pipe frame. No model or
        # adapter is installed, launched or substituted in this process check.
        code = ("from pathlib import Path\n"
                "import sys\n"
                "path = sys.stdin.buffer.readline().decode().strip()\n"
                "sys.stdout.buffer.write(Path(path).read_bytes())\n"
                "sys.stdout.buffer.flush()\n")
        command = [sys.executable, "-I", "-B", "-S", "-c", code]
        return subprocess.Popen(bounded_command(command, 256), cwd=self.root,
                                env=self.agent.bitnet._runtime_env(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=os.name != "nt", creationflags=background_process_flags())

    def test_private_process_gate_and_pipe_cleanup(self):
        deadline = time.monotonic() + 10

        def checkpoint():
            if time.monotonic() >= deadline:
                raise ModelError("File read time limit.")

        with self.child() as child:
            def exchange(monitor):
                child.stdin.write((str(self.source) + "\n").encode())
                child.stdin.flush()
                contents = child.stdout.read(self.source.stat().st_size + 1)
                while monitor.is_running():
                    checkpoint()
                    time.sleep(0.005)
                return contents

            response = supervise(child, exchange, checkpoint, 256 * MIB,
                                 private_session=True, cpu_seconds=10)
            self.assertEqual(child.returncode, 0)
            self.assertEqual(response, self.source.read_bytes())
        self.assertTrue(child.stdin.closed)
        self.assertTrue(child.stdout.closed)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux retained process RSS check")
    def test_normal_exit_has_no_rss_and_retains_the_leader(self):
        deadline = time.monotonic() + 10

        def checkpoint():
            if time.monotonic() >= deadline:
                raise ModelError("File read time limit.")

        with self.child() as child:
            monitor = ProcessMonitor(child, retain_leader=True)
            try:
                check_resident(monitor, 256 * MIB, checkpoint)
                child.stdin.write((str(self.source) + "\n").encode())
                child.stdin.flush()
                self.assertEqual(child.stdout.read(), self.source.read_bytes())
                while monitor.is_running():
                    checkpoint()
                    check_resident(monitor, 256 * MIB, checkpoint)
                status = Path(f"/proc/{child.pid}/status").read_text(encoding="ascii")
                self.assertNotIn("VmRSS:", status)
                self.assertIsNone(child.returncode)
                with self.assertRaises(MissingResidentSample):
                    monitor.resident_bytes()
                check_resident(monitor, 256 * MIB, checkpoint)
                self.assertFalse(monitor.is_running())
            finally:
                release_process(child, private_session=True)
            self.assertEqual(child.returncode, 0)
            with self.assertRaises(ChildProcessError):
                os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux retained process identity check")
    def test_reaped_leader_does_not_prove_exit_through_waitid(self):
        with self.child() as child:
            monitor = ProcessMonitor(child, retain_leader=True)
            contents, _ = child.communicate((str(self.source) + "\n").encode(), timeout=10)
            self.assertEqual(contents, self.source.read_bytes())
            self.assertEqual(child.returncode, 0)
            with self.assertRaises(ChildProcessError):
                check_resident(monitor, 256 * MIB, lambda: None)

    def test_private_file_read_failure_retains_nonzero_exit(self):
        deadline = time.monotonic() + 10

        def checkpoint():
            if time.monotonic() >= deadline:
                raise ModelError("File read time limit.")

        with self.child() as child:
            def exchange(monitor):
                # The file reader rejects a real directory.
                child.stdin.write((str(self.root) + "\n").encode())
                child.stdin.flush()
                contents = child.stdout.read()
                while monitor.is_running():
                    checkpoint()
                    time.sleep(0.005)
                return contents

            result = supervise(child, exchange, checkpoint, 256 * MIB,
                               private_session=True, cpu_seconds=10)
            self.assertEqual(result, b"")
            self.assertIsNotNone(child.returncode)
            self.assertNotEqual(child.returncode, 0)
        self.assertTrue(child.stdin.closed)
        self.assertTrue(child.stdout.closed)

    def test_monitor_rejects_a_live_child_process(self):
        reader = ("import hashlib, sys; from pathlib import Path; "
                  "print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest(), flush=True); "
                  "sys.stdin.buffer.read(1)")
        parent_code = """
import subprocess
import sys
with subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", sys.argv[1], sys.argv[2]],
                      stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
    try:
        value = child.stdout.readline()
        sys.stdout.buffer.write(value)
        sys.stdout.buffer.flush()
        sys.stdin.buffer.read(1)
    finally:
        child.stdin.close()
        child.wait(timeout=5)
"""
        command = [sys.executable, "-I", "-B", "-S", "-c", parent_code, reader, str(self.source)]
        with subprocess.Popen(bounded_command(command, 256),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              start_new_session=os.name != "nt",
                              creationflags=background_process_flags()) as parent:
            try:
                monitor = ProcessMonitor(parent, retain_leader=True)
                deadline = time.monotonic() + 5
                while monitor.is_running() and not monitor.has_children() and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertTrue(monitor.is_running())
                self.assertTrue(monitor.has_children())
                with self.assertRaisesRegex(RuntimeFailure, "unsupported child process"):
                    check_resident(monitor, 256 * MIB, lambda: None)
            finally:
                # Close the control pipe so the parent reaps its own child.
                try:
                    observed, _ = parent.communicate(input=b"", timeout=5)
                    self.assertEqual(observed.decode().strip(),
                                     hashlib.sha256(self.source.read_bytes()).hexdigest())
                    self.assertEqual(parent.returncode, 0)
                finally:
                    release_process(parent)

    def test_stop_releases_private_process_before_file_request(self):
        job = Job("file-read", 1, True)
        entered = threading.Event()
        deadline = time.monotonic() + 10

        def checkpoint():
            if job.cancelled.is_set():
                raise InterruptedError("Stopped.")
            if time.monotonic() >= deadline:
                raise ModelError("File read time limit.")

        with self.child() as child, ThreadPoolExecutor(max_workers=1) as pool:
            def exchange(_monitor):
                entered.set()
                return child.stdout.read(1)

            future = pool.submit(supervise, child, exchange, checkpoint, 256 * MIB,
                                 private_session=True, cpu_seconds=10)
            try:
                self.assertTrue(entered.wait(5))
            finally:
                job.control("interrupt")
            with self.assertRaises(InterruptedError):
                future.result(timeout=5)
            self.assertIsNotNone(child.returncode)
        self.assertTrue(child.stdin.closed)
        self.assertTrue(child.stdout.closed)

    def test_file_copy_stop_after_destination_open(self):
        from emberos.model_catalog import checked_file
        destination = self.root / "copy"
        original = self.source.read_bytes()

        def checkpoint():
            if destination.exists():
                raise InterruptedError("Stopped.")

        with self.assertRaises(InterruptedError):
            checked_file(self.source, checkpoint, destination=destination,
                         expected=hashlib.sha256(original).hexdigest(), size=len(original))
        self.assertTrue(destination.exists())
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(destination.stat().st_size, 0)

    def test_preview_rejects_permission_change(self):
        self.preview("read_file", {"path": str(self.source)})
        pending = self.agent.pending_confirmation
        self.source.chmod(0o400)
        try:
            response = self.agent.decide_preview("approve", pending["identity"])
            self.assertIn("changed", response)
            self.assertIsNone(self.agent.pending_confirmation)
        finally:
            self.source.chmod(0o600)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux parent lifetime and group reaping check")
    def test_private_session_releases_descendant_after_leader_exit(self):
        # The isolated supervisor becomes a subreaper so the real descendant
        # cannot leave a zombie in the test environment.
        script = """
import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from emberos.model_process import ProcessMonitor, release_process

if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
    raise RuntimeError("Cannot set the test supervisor lifetime.")
reader = "from pathlib import Path; import sys; Path(sys.argv[1]).read_bytes(); sys.stdin.buffer.read(1)"
leader_code = (
    "import os, subprocess, sys; "
    "child = subprocess.Popen([sys.executable, '-I', '-B', '-S', '-c', sys.argv[1], sys.argv[2]]); "
    "print(child.pid, flush=True); os._exit(0)"
)
leader = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", leader_code, reader, sys.argv[1]],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
descendant = None
try:
    descendant = int(leader.stdout.readline())
    monitor = ProcessMonitor(leader, retain_leader=True)
    deadline = time.monotonic() + 5
    while monitor.is_running() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert not monitor.is_running()
    assert os.getpgid(descendant) == leader.pid
finally:
    release_process(leader, private_session=True)
    leader.stdin.close()
    leader.stdout.close()
    if descendant is not None:
        pid, status = os.waitpid(descendant, 0)
        assert pid == descendant and os.WIFSIGNALED(status)
        assert os.WTERMSIG(status) == signal.SIGKILL
"""
        subprocess.run([sys.executable, "-B", "-c", script, str(self.source)],
                       cwd=ROOT_DIR, env=self.agent.bitnet._runtime_env(), check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux parent death signal check")
    def test_parent_exit_releases_private_cpu_child(self):
        script = """
import ctypes
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
    raise RuntimeError("Cannot set the test supervisor lifetime.")
parent_code = '''
import hashlib
from pathlib import Path
import signal
import subprocess
import sys
from emberos.model_process import bounded_command
reader = "import hashlib, sys; from pathlib import Path; print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest(), flush=True); sys.stdin.buffer.read(1)"
child = subprocess.Popen(bounded_command([sys.executable, "-I", "-B", "-S", "-c", reader, sys.argv[1]], 256),
                         stdin=sys.stdin, stdout=subprocess.PIPE, start_new_session=True)
assert child.stdout.readline().decode().strip() == hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest()
print(child.pid, flush=True)
signal.pause()
'''
parent = subprocess.Popen([sys.executable, "-B", "-c", parent_code, sys.argv[1]],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE)
descendant = None
try:
    descendant = int(parent.stdout.readline())
    assert os.getpgid(descendant) == descendant
    parent.kill()
    parent.wait(timeout=5)
    deadline = time.monotonic() + 5
    status = None
    while time.monotonic() < deadline:
        pid, observed = os.waitpid(descendant, os.WNOHANG)
        if pid == descendant:
            status = observed
            break
        time.sleep(0.005)
    if status is None:
        os.killpg(descendant, signal.SIGKILL)
        os.waitpid(descendant, 0)
        descendant = None
        raise RuntimeError("The child survived parent exit.")
    descendant = None
    assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL
finally:
    if parent.poll() is None:
        parent.kill()
        parent.wait(timeout=5)
    parent.stdin.close()
    parent.stdout.close()
    if descendant is not None:
        os.killpg(descendant, signal.SIGKILL)
        os.waitpid(descendant, 0)
"""
        subprocess.run([sys.executable, "-B", "-c", script, str(self.source)],
                       cwd=ROOT_DIR, env=self.agent.bitnet._runtime_env(), check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def test_concurrent_request_rejects_stop_while_waiting_for_lock(self):
        manager = self.agent.bitnet
        job = Job("waiting-request", 1, True)
        manager.cancelled = job.cancelled.is_set
        deadline = time.monotonic() + 5
        waiting = threading.Event()

        def request():
            waiting.set()
            with manager._request_lock(deadline):
                self.fail("A stopped request acquired the lock.")

        with manager._request_lock(deadline), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(request)
            try:
                self.assertTrue(waiting.wait(2))
            finally:
                job.control("interrupt")
            with self.assertRaises(InterruptedError):
                future.result(timeout=3)


if __name__ == "__main__":
    unittest.main()
