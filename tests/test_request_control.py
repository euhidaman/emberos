"""Separate legacy control fixtures from real service and file checks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
import shutil
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config, ROOT_DIR
from emberos.request_control import AgentServer
from emberos.service import AgentAPIHandler


class RequestControlFixtures(unittest.TestCase):
    def setUp(self):
        access = tempfile.TemporaryDirectory()
        self.addCleanup(access.cleanup)
        self.enterContext(patch.dict(os.environ, {"EMBEROS_RUNTIME_DIR": access.name}))
        self.agent = Mock(interrupt_flag=False, pending_confirmation=None)
        self.agent.config.gpu_mode = "cpu"
        self.agent.bitnet.server_port = 8765
        self.agent.bitnet.get_server_status.return_value = "ready"
        self.agent.snapshot_mgr.available.return_value = False
        self.agent.conv_store.get_session_count.return_value = 0
        self.server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, self.agent)
        t = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        t.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(t.join, 3)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stop_for_shutdown)

    def post(self, path, **fields):
        client = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            client.request("POST", path, json.dumps(fields), {"Content-Type":"application/json", "Authorization": "Bearer " + self.server.access.token})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_interrupt_during_query(self):
        entered, release = threading.Event(), threading.Event()

        def query(text):
            entered.set()
            self.assertTrue(release.wait(5))
            self.assertTrue(self.agent.interrupt_flag)
            self.agent.pending_confirmation = {"action": "delete_file"}
            return "Late reply"

        self.agent.run_once.side_effect = query
        with ThreadPoolExecutor(max_workers=1) as pool:
            answer = pool.submit(self.post, "/query", input="test", request_id="task-one")
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(self.post("/status")[1]["busy"])
                self.agent.snapshot_mgr.has_snapshots.assert_not_called()
                self.agent.snapshot_mgr.available.assert_not_called()
                self.agent.conv_store.get_session_count.assert_not_called()
                self.assertEqual(self.post("/query", input="later")[0], 409)
                self.assertEqual(self.post("/restart")[0], 409)
                self.assertEqual(self.post("/control", action="rollback")[0], 409)
                self.assertEqual(self.post("/control", action="interrupt", request_id="old", generation=1)[0], 409)
                self.assertEqual(self.post("/control", action="interrupt")[0], 409)
                for generation in (None, False, "1", 0, 2):
                    self.assertEqual(self.post("/control", action="interrupt", request_id="task-one",
                                               generation=generation)[0], 409)
                self.assertEqual(self.post("/control", action="interrupt", request_id="task-one")[0], 409)
                self.assertFalse(self.agent.interrupt_flag)
                self.assertEqual(self.post("/control", action="interrupt", request_id="task-one", generation=1)[0], 200)
            finally:
                release.set()
            result = answer.result()[1]
            self.assertEqual(result["task_state"], "stopped")
            self.assertTrue(result["response"].startswith("Stopped."))
            self.assertNotIn("Late reply", result["response"])
            self.assertFalse(result["pending_confirmation"])
            self.assertNotIn("approval_id", result)
        self.assertIsNone(self.agent.pending_confirmation)
        self.assertFalse(self.agent.interrupt_flag)
        self.assertIsNone(self.server.active_job())
        self.assertEqual(self.post("/control", action="interrupt")[0], 409)
        self.assertEqual(self.post("/status")[1]["last_task"]["task_state"], "stopped")
        self.assertEqual(self.post("/query", input="retry", request_id="task-one")[0], 409)

    def test_pause_resume_and_stop_at_checkpoints(self):
        entered, release, resumed, finish = (threading.Event() for _ in range(4))
        effects = []

        def query(text):
            entered.set()
            self.assertTrue(release.wait(5))
            if not self.agent.job_token.checkpoint():
                effects.append("first")
            resumed.set()
            self.assertTrue(finish.wait(5))
            if not self.agent.job_token.checkpoint():
                effects.append("second")
            return "Done"

        self.agent.run_once.side_effect = query
        with ThreadPoolExecutor(max_workers=1) as pool:
            answer = pool.submit(self.post, "/query", input="test", request_id="job")
            try:
                self.assertTrue(entered.wait(2))
                job = self.agent.job_token
                self.assertEqual(self.post("/control", action="pause", request_id="job", generation=1)[0], 200)
                self.assertEqual(self.post("/status")[1]["task_state"], "pausing")
                release.set()
                with job.condition:
                    self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=2))
                self.assertEqual(effects, [])
                self.assertEqual(self.post("/query", input="another")[0], 409)
                self.assertEqual(self.post("/control", action="resume", request_id="old", generation=1)[0], 409)
                self.assertEqual(self.post("/control", action="resume", request_id="job", generation=1)[0], 200)
                self.assertTrue(resumed.wait(2))
                self.assertEqual(effects, ["first"])
                self.assertEqual(self.post("/control", action="pause", request_id="job", generation=1)[0], 200)
                finish.set()
                with job.condition:
                    self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=2))
                self.assertEqual(self.post("/control", action="interrupt", request_id="job", generation=1)[0], 200)
                self.assertEqual(self.post("/control", action="resume", request_id="job", generation=1)[0], 409)
                self.assertEqual(answer.result()[1]["task_state"], "stopped")
                self.assertEqual(effects, ["first"])
            finally:
                self.post("/control", action="interrupt", request_id="job", generation=1)
                release.set()
                finish.set()

    def test_restart_rejects_stop_while_an_indivisible_action_runs(self):
        entered, release = threading.Event(), threading.Event()

        def restart():
            entered.set()
            self.assertTrue(release.wait(5))
            return True

        self.agent.bitnet.restart_server.side_effect = restart
        with ThreadPoolExecutor(max_workers=1) as pool:
            response = pool.submit(self.post, "/restart", request_id="restart")
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.post("/status")[1]["request_id"], "restart")
                for action in ("pause", "interrupt"):
                    self.assertEqual(self.post("/control", action=action, request_id="restart", generation=1)[0], 409)
                self.assertEqual(self.post("/query", input="busy")[0], 409)
            finally:
                release.set()
            self.assertEqual(response.result()[1]["status"], "restarted")

    def test_second_listener_cannot_evict_the_first(self):
        with self.assertRaises(OSError):
            AgentServer(self.server.server_address, AgentAPIHandler, self.agent)

    def test_malformed_id_cannot_start_work(self):
        self.assertEqual(self.post("/query", input="test", request_id=[])[0], 400)
        self.agent.run_once.assert_not_called()


class DiagnosticControl(unittest.TestCase):
    def test_stop_interrupts_paused_cpu_sample_without_resume(self):
        from uuid import uuid4
        from emberos.request_control import Job
        from use_cases.system_queries import _wait_for_cpu_sample

        job = Job(uuid4().hex, 1, True)
        self.assertTrue(job.control("pause"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(_wait_for_cpu_sample, job.checkpoint)
            try:
                self.assertTrue(job.wait_for_pause(job.pause_generation, timeout=3))
                self.assertFalse(pending.done())
            finally:
                job.control("interrupt")
            with self.assertRaises(InterruptedError):
                pending.result(timeout=3)
            self.assertTrue(job.cancelled.is_set())

    def test_cpu_checkpoint_stays_outside_the_tool_schema(self):
        from emberos.tools import ToolRegistry

        tools = ToolRegistry()
        rejected = tools.execute_tool("cpu_info", {"cancelled": False})
        self.assertFalse(rejected.success)
        self.assertIn("Invalid tool arguments", rejected.error)
        result = tools.execute_tool("cpu_info", {})
        self.assertTrue(result.success, result.error)
        self.assertIn("CPU:", result.result)


class RealRequestControl(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(patch.dict(os.environ, {"EMBEROS_RUNTIME_DIR": str(self.root / "runtime")}))
        self.enterContext(patch.object(snapshot, "BACKUP_DIR", self.root / "journal"))
        self.config = Config(memory_db_path=str(self.root / "memory.db"),
                             model_path=str(self.root / "absent.gguf"),
                             model_pack_dir=str(self.root / "packs"))
        self.service_cleanup = ExitStack()
        self.addCleanup(self.service_cleanup.close)
        self.start_service()

    def start_service(self, port=0):
        self.agent = EmberAgent(self.config)
        self.service_cleanup.callback(self.agent.stop)
        self.server = AgentServer(("127.0.0.1", port), AgentAPIHandler, self.agent)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.service_thread = thread
        self.service_cleanup.callback(self.server.server_close)
        self.service_cleanup.callback(thread.join, 5)
        self.service_cleanup.callback(self.server.shutdown)
        self.service_cleanup.callback(self.server.stop_for_shutdown)

    def post(self, path, **fields):
        client = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            client.request("POST", path, json.dumps(fields), {
                "Content-Type": "application/json", "Authorization": "Bearer " + self.server.access.token})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def preview(self, folder):
        return self.post("/operations", steps=[{"id": "organize", "depends_on": [],
                        "tool": "organize_folder", "params": {"folder": str(folder), "preview_only": False}}])

    def decide(self, preview, decision="approve", **fields):
        return self.post("/approval", decision=decision, approval_id=preview["approval_id"],
                         preview_request_id=preview["request_id"], preview_generation=preview["generation"],
                         **fields)

    def project_files(self, directory, count=2):
        directory.mkdir()
        sources = (ROOT_DIR / "README.md", ROOT_DIR / "emberos" / "config.py")[:count]
        for source in sources:
            shutil.copy2(source, directory)
        return [directory / source.name for source in sources]

    def test_new_preview_invalidates_old_approval_and_bare_text(self):
        first = self.project_files(self.root / "first", count=1)[0]
        second = self.project_files(self.root / "second", count=1)[0]
        _, old = self.preview(first.parent)
        _, missing = self.preview(self.root / "missing")
        self.assertFalse(missing["pending_confirmation"])
        self.assertFalse(self.post("/query", input="yes")[1]["pending_confirmation"])
        _, new = self.preview(second.parent)
        self.assertNotEqual(old["approval_id"], new["approval_id"])
        self.assertLess(old["generation"], new["generation"])
        self.assertEqual(self.decide(old)[0], 409)
        self.assertTrue(first.exists() and second.exists())
        code, result = self.decide(new)
        self.assertEqual(code, 200)
        self.assertIn("Moved 1", result["response"])
        self.assertTrue(first.exists())
        self.assertFalse(second.exists())
        moved, = list(second.parent.rglob(second.name))
        self.assertEqual(moved.read_bytes(), first.read_bytes())
        self.assertEqual(self.decide(new)[0], 409)

    def test_pause_and_resume_real_folder_moves_at_a_file_boundary(self):
        agent = self.agent
        folder = self.root / "inbox"
        self.project_files(folder)
        _, preview = self.preview(folder)
        committed, release = threading.Event(), threading.Event()
        commit = agent.snapshot_mgr.commit

        def commit_at_boundary(ident):
            commit(ident)
            if not committed.is_set():
                committed.set()
                self.assertTrue(release.wait(5))

        with patch.object(agent.snapshot_mgr, "commit", side_effect=commit_at_boundary):
            with ThreadPoolExecutor(max_workers=1) as pool:
                answer = pool.submit(self.decide, preview, request_id="move")
                try:
                    self.assertTrue(committed.wait(2))
                    job = agent.job_token
                    self.assertEqual(self.post("/control", action="pause", request_id="move", generation=2)[0], 200)
                    release.set()
                    with job.condition:
                        self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=2))
                    self.assertEqual(sum(path.is_file() for path in folder.iterdir()), 1)
                    self.assertEqual(sum(path.is_file() for path in folder.rglob("*") if path.parent != folder), 1)
                    from emberos.desktop_control import TaskEvents, progress_view
                    reader = TaskEvents(f"http://127.0.0.1:{self.server.server_port}")
                    task = reader.next()["task"]
                    self.assertEqual(task["display"]["state"],"paused")
                    self.assertEqual(progress_view(task["progress"]),(2,1,1,0,"files"))
                    self.assertTrue(task["display"]["can_resume"])
                    self.assertEqual(self.post("/new-conversation",generation=task["generation"])[0],409)
                    self.assertEqual(self.post("/control", action="resume", request_id="move", generation=2)[0], 200)
                    result = answer.result()[1]
                    self.assertIn("Moved 2",result["response"])
                    self.assertEqual(progress_view(result["progress"]),(2,2,2,0,"files"))
                finally:
                    self.post("/control", action="interrupt", request_id="move", generation=2)
                    release.set()
        self.assertEqual(sum(path.is_file() for path in folder.rglob("*") if path.parent != folder), 2)

    def test_resume_rejects_active_dialogue_at_real_file_boundary(self):
        folder = self.root / "dialogue-boundary"
        files = self.project_files(folder)
        original = {path.name: path.read_bytes() for path in files}
        _, preview = self.preview(folder)
        committed, release = threading.Event(), threading.Event()
        commit = self.agent.snapshot_mgr.commit
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")

        def commit_at_boundary(ident):
            commit(ident)
            if not committed.is_set():
                committed.set()
                self.assertTrue(release.wait(5))

        with patch.object(self.agent.snapshot_mgr, "commit", side_effect=commit_at_boundary):
            with ThreadPoolExecutor(max_workers=2) as pool:
                answer = pool.submit(self.decide, preview, request_id="dialogue-move")
                try:
                    self.assertTrue(committed.wait(2))
                    job = self.agent.job_token
                    target = {"request_id": job.ident, "generation": job.generation}
                    self.assertEqual(self.post("/control", action="pause", **target)[0], 200)
                    pause = self.server.task_status()["pause_generation"]
                    dialogue = pool.submit(self.post, "/dialogue", input=text,
                                           pause_generation=pause, dialogue_id="correction", **target)
                    deadline = time.monotonic() + 2
                    while not self.server.task_status()["dialogue_busy"] and time.monotonic() < deadline:
                        threading.Event().wait(0.01)
                    task = self.server.task_status()
                    self.assertTrue(task["dialogue_busy"])
                    self.assertFalse(task["display"]["can_resume"])
                    self.assertEqual(self.post("/control", action="resume",
                                               pause_generation=task["pause_generation"], **target)[0], 409)
                    self.assertEqual(self.post("/restart")[0], 409)
                    self.assertEqual(self.decide(preview)[0], 409)
                    release.set()
                    code, result = dialogue.result(timeout=5)
                    self.assertEqual(code, 200)
                    self.assertIn("unavailable", result["response"])
                    self.assertEqual(self.server.task_status()["task_state"], "paused")
                    self.assertFalse(answer.done())
                    self.assertEqual(self.post("/control", action="resume", pause_generation=pause,
                                               **target)[0], 409)
                    stop_code, stop = self.post("/control", action="interrupt", **target)
                    self.assertEqual(stop_code, 200)
                    self.assertEqual(stop["task_state"], "stopping")
                    self.assertEqual((stop["request_id"], stop["generation"]),
                                     (target["request_id"], target["generation"]))
                    self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
                finally:
                    release.set()
                    if not answer.done():
                        self.server.stop_for_shutdown()
        self.assertEqual(sum(path.is_file() for path in folder.iterdir()), 1)
        self.assertEqual({path.name: path.read_bytes() for path in folder.rglob("*") if path.is_file()},
                         original)
        _, recovery = self.post("/control", action="rollback")
        self.assertEqual(self.decide(recovery)[0], 200)
        self.assertEqual({path.name: path.read_bytes() for path in folder.iterdir()}, original)

    def test_stop_during_move_and_recover_conflict_after_service_restart(self):
        folder = self.root / "interrupted"
        originals = {path.name: path.read_bytes() for path in self.project_files(folder)}
        _, preview = self.preview(folder)
        moved, release = threading.Event(), threading.Event()
        move = snapshot.move_exclusive
        paths = []

        def move_at_boundary(source, target):
            move(source, target)
            paths.append((source, target))
            if not moved.is_set():
                moved.set()
                self.assertTrue(release.wait(5))

        with patch.object(snapshot, "move_exclusive", side_effect=move_at_boundary):
            with ThreadPoolExecutor(max_workers=4) as pool:
                answer = pool.submit(self.decide, preview, request_id="partial-move")
                try:
                    self.assertTrue(moved.wait(2))
                    task = self.post("/status")[1]
                    target = {"request_id": task["request_id"], "generation": task["generation"],
                              "service_epoch": task["service_epoch"]}
                    self.assertEqual(task["request_id"], "partial-move")
                    self.assertEqual(self.post("/restart")[0], 409)
                    self.assertEqual(self.decide(preview)[0], 409)
                    self.assertEqual(self.post("/control", action="interrupt",
                                               **{**target, "generation": task["generation"] - 1})[0], 409)
                    self.assertEqual(self.post("/control", action="pause", **target)[0], 200)
                    readers = [pool.submit(self.post, "/status") for _ in range(2)]
                    started = time.monotonic_ns()
                    code, reply = self.post("/control", action="interrupt", **target)
                    elapsed = (time.monotonic_ns() - started) / 1_000_000
                    self.assertEqual(code, 200)
                    self.assertEqual(reply["task_state"], "stopping")
                    self.assertEqual({key: reply[key] for key in target}, target)
                    self.assertFalse(answer.done())
                    for reader in readers:
                        self.assertTrue(reader.result(timeout=2)[1]["busy"])
                    self.assertEqual(self.post("/control", action="resume", **target)[0], 409)
                    self.assertEqual(self.post("/control", action="interrupt", **target)[0], 200)
                    released = time.monotonic_ns()
                    release.set()
                    result = answer.result(timeout=5)[1]
                    quiescence = (time.monotonic_ns() - released) / 1_000_000
                    self.assertEqual(result["task_state"], "stopped")
                    self.assertEqual(result["request_id"], task["request_id"])
                    self.assertFalse(self.post("/status")[1]["busy"])
                finally:
                    release.set()
                    if not answer.done():
                        self.server.stop_for_shutdown()
        print(f"Stop acknowledgement during a real file move: {elapsed:.3f} ms")
        print(f"Time from file barrier release to stopped reply: {quiescence:.3f} ms")
        (source, destination), = paths
        self.assertFalse(source.exists())
        self.assertEqual(destination.read_bytes(), originals[source.name])
        self.assertEqual(sum(path.is_file() for path in folder.iterdir()), 1)
        record, = self.agent.snapshot_mgr.list_snapshots()
        self.assertEqual(record["state"], "committed")
        self.assertEqual(self.post("/operations", steps=[], request_id="partial-move")[0], 409)
        self.assertEqual(self.decide(preview)[0], 409)
        self.assertEqual(self.post("/restart")[0], 200)
        status = self.post("/status")[1]
        self.assertEqual(status["gpu_mode"], "cpu")
        self.assertEqual(status["runtime_server"], "stopped")
        self.assertIsNone(status["active_model_backend"])

        # Open a fresh service on the same port with the same durable journal.
        port = self.server.server_port
        credential = self.server.access.path
        self.service_cleanup.close()
        self.assertFalse(self.service_thread.is_alive())
        self.assertFalse(credential.exists())
        self.start_service(port)
        self.assertEqual(self.decide(preview)[0], 409)
        self.assertEqual(self.post("/control", action="interrupt", **target)[0], 409)
        self.assertEqual(self.post("/new-conversation", generation=0,
                                   service_epoch=target["service_epoch"])[0], 409)
        self.assertEqual(self.post("/operations", steps=[
            {"id": "ram", "depends_on": [], "tool": "ram_status", "params": {}}],
            request_id="partial-move", service_epoch=target["service_epoch"])[0], 409)
        self.assertEqual(self.post("/control", action="rollback",
                                   service_epoch=target["service_epoch"])[0], 409)
        self.assertEqual(self.post("/restart", service_epoch=target["service_epoch"])[0], 409)
        self.assertEqual(self.post("/status")[1]["generation"], 0)
        # A real same-name file prevents recovery. Its bytes and the moved
        # original must survive until the user resolves the conflict.
        neighbor = ROOT_DIR / "config" / "default.json"
        shutil.copy2(neighbor, source)
        replacement = source.read_bytes()
        _, conflict = self.post("/control", action="rollback")
        code, result = self.decide(conflict)
        self.assertEqual(code, 200)
        self.assertIn("Conflict", result["response"])
        self.assertEqual(source.read_bytes(), replacement)
        self.assertEqual(destination.read_bytes(), originals[source.name])
        self.assertEqual(self.decide(conflict)[0], 409)
        source.unlink()
        _, recovery = self.post("/control", action="rollback")
        self.assertEqual(self.decide(recovery)[0], 200)
        self.assertFalse(destination.exists())
        self.assertEqual({path.name: path.read_bytes() for path in folder.iterdir()}, originals)
        self.assertEqual(self.agent.snapshot_mgr._load(record["id"])["state"], "undone")

    def test_desktop_preview_history_and_new_conversation(self):
        from emberos.desktop_control import TaskEvents
        from emberos.local_access import api_get
        base = f"http://127.0.0.1:{self.server.server_port}"
        reader = TaskEvents(base)
        start = reader.next()
        files = self.project_files(self.root / "desktop-review")
        original = {path.name:path.read_bytes() for path in files}
        _, preview = self.preview(files[0].parent)
        event = reader.next()
        task = event["task"]
        self.assertGreater(event["sequence"],start["sequence"])
        self.assertEqual(task["display"]["state"],"review")
        response = api_get(base+"/preview",timeout=2)
        self.assertEqual(response.status_code,200)
        review = response.json()
        for key in ("request_id","generation","service_epoch","approval_id","response"):
            self.assertEqual(review[key],preview[key])
        session = self.agent.session_id
        self.assertEqual(self.post("/new-conversation",generation=start["task"]["generation"])[0],409)
        code, result = self.post("/new-conversation",generation=task["generation"])
        self.assertEqual(code,200)
        self.assertNotEqual(result["session_id"],session)
        updated = reader.next()["task"]
        self.assertEqual(updated["display"]["state"],"idle")
        self.assertEqual(updated["conversation_generation"],task["conversation_generation"]+1)
        self.assertEqual(api_get(base+"/preview",timeout=2).status_code,409)
        self.assertEqual(self.decide(preview)[0],409)
        self.assertEqual({path.name:path.read_bytes() for path in files},original)
        records = api_get(base+"/desktop-history",timeout=2).json()["records"]
        self.assertTrue(any(record["session_id"] == session and record["content"] == preview["response"]
                            for record in records))
        # The new preview must have a new identity and must be reviewed again.
        _, fresh = self.preview(files[0].parent)
        self.assertNotEqual(fresh["approval_id"], preview["approval_id"])
        self.assertEqual(self.decide(fresh)[0],200)
        code, recovery = self.post("/control",action="rollback")
        self.assertEqual(code,200)
        self.assertTrue(recovery["pending_confirmation"])
        self.assertEqual(self.decide(recovery)[0],200)
        self.assertEqual({path.name:path.read_bytes() for path in files},original)

    def test_stop_before_desktop_submission_prevents_job_start(self):
        from uuid import uuid4
        files = self.project_files(self.root / "canceled-submission")
        request_id = uuid4().hex
        generation = self.server.task_status()["generation"]
        code, canceled = self.post("/cancel-submission",request_id=request_id)
        self.assertEqual(code,200)
        self.assertEqual(canceled["state"],"canceled")
        self.assertEqual(canceled["request_id"],request_id)
        self.assertEqual(self.post("/cancel-submission",request_id=request_id),(200,canceled))
        steps = [{"id":"organize","depends_on":[],"tool":"organize_folder",
                  "params":{"folder":str(files[0].parent),"preview_only":False}}]
        self.assertEqual(self.post("/operations",steps=steps,request_id=request_id)[0],409)
        self.assertEqual(self.server.task_status()["generation"],generation)
        self.assertTrue(all(path.is_file() for path in files))
        code, preview = self.post("/operations",steps=steps,request_id=uuid4().hex)
        self.assertEqual(code,200)
        self.assertTrue(preview["pending_confirmation"])
        self.assertTrue(all(path.is_file() for path in files))

    def _desktop_operation(self, directory):
        from uuid import uuid4
        files = self.project_files(self.root / directory)
        payload = {"steps": [{"id": "organize", "depends_on": [], "tool": "organize_folder",
                              "params": {"folder": str(files[0].parent), "preview_only": False}}],
                   "request_id": uuid4().hex, "service_epoch": self.server.service_epoch}
        return files, payload

    def _wait_for_desktop_job(self, request_id):
        deadline = time.monotonic() + 3
        while self.server.active_job() != request_id and time.monotonic() < deadline:
            threading.Event().wait(0.01)
        self.assertEqual(self.server.active_job(), request_id)
        return self.agent.job_token

    def _check_desktop_timeout(self, *, pause_event_first):
        from emberos.desktop_control import (TaskEvents, submit_task, observe_submission,
                                              control_target, task_can_stop)
        from emberos.voice import LocalTaskClient

        base = f"http://127.0.0.1:{self.server.server_port}"
        reader = TaskEvents(base)
        initial = reader.next()["task"]
        files, payload = self._desktop_operation("paused-request")
        originals = {path.name: path.read_bytes() for path in files}
        ident = payload["request_id"]
        client = LocalTaskClient(self.server.server_port)
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                # Hold the real agent at its entry lock until Pause reaches the job.
                with self.agent._lock:
                    answer = pool.submit(submit_task, base, "operations", payload, timeout=(2, 1))
                    job = self._wait_for_desktop_job(ident)
                    running = client.status()
                    self.assertTrue(client.control("pause", running, None))
                with job.condition:
                    self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=3))
                paused = reader.next()["task"]
                self.assertEqual(paused["task_state"], "paused")
                observed = paused if pause_event_first else initial
                generation, settled = observe_submission(observed, ident, None, False)
                self.assertFalse(settled)

                # This is a real read timeout on the outstanding HTTP request.
                _, kind, data = answer.result(timeout=4)
                self.assertEqual(kind, "unknown")
                self.assertFalse(data)
                generation, settled = observe_submission(observed, ident, generation, True)
                self.assertFalse(settled)
                self.assertTrue(task_can_stop(observed, observed["busy"], ident, None))
                if not pause_event_first:
                    self.assertEqual(control_target(observed, False, ident, generation, None, None),
                                     (ident, None))
                generation, settled = observe_submission(paused, ident, generation, True)
                self.assertFalse(settled)
                self.assertTrue(task_can_stop(paused, True, ident, None))
                target, generation = control_target(paused, True, ident, generation, None, None)
                self.assertEqual((target, generation), (job.ident, job.generation))
                self.assertEqual(client.status()["task_state"], "paused")
                stop = client.control_reply("interrupt", {
                    "request_id": target, "generation": generation, "service_epoch": paused["service_epoch"]}, None)
                self.assertEqual((stop["request_id"], stop["generation"]), (target, generation))
                self.assertTrue(job.finished.wait(3))
                ended = reader.next()["task"]
                self.assertEqual(ended["last_task"]["task_state"], "stopped")
                self.assertFalse(ended["has_preview"])
                self.assertTrue(observe_submission(ended, ident, generation, True)[1])
                self.assertFalse(task_can_stop(ended, False, None, None))
            finally:
                self.server.stop_for_shutdown()
        self.assertEqual({path.name: path.read_bytes() for path in files}, originals)

    def test_desktop_timeout_before_pause_event_keeps_stop_target(self):
        self._check_desktop_timeout(pause_event_first=False)

    def test_desktop_timeout_after_pause_event_keeps_stop_target(self):
        self._check_desktop_timeout(pause_event_first=True)

    def test_desktop_paused_request_keeps_original_http_reply(self):
        from emberos.desktop_control import submit_task, current_preview_reply
        from emberos.voice import LocalTaskClient

        base = f"http://127.0.0.1:{self.server.server_port}"
        client = LocalTaskClient(self.server.server_port)
        files, payload = self._desktop_operation("long-pause")
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with self.agent._lock:
                    answer = pool.submit(submit_task, base, "operations", payload)
                    job = self._wait_for_desktop_job(payload["request_id"])
                    self.assertTrue(client.control("pause", client.status(), None))
                with job.condition:
                    self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=3))
                paused = client.status()
                self.assertFalse(answer.done())
                self.assertTrue(client.control("resume", paused, None, pause_generation=paused["pause_generation"]))
                _, kind, reply = answer.result(timeout=5)
                self.assertEqual(kind, "reply")
                self.assertTrue(current_preview_reply(client.status(), reply, None))
                self.assertTrue(client.control("discard_preview", reply, None))
                self.assertFalse(current_preview_reply(client.status(), reply, None))
                self.assertTrue(all(path.is_file() for path in files))
            finally:
                self.server.stop_for_shutdown()

    def _check_desktop_late_reply(self, *, newer_event_first):
        from emberos.desktop_control import (TaskEvents, submit_task, observe_submission, current_task_reply,
                                              current_preview_reply, control_target, task_can_stop)
        from emberos.voice import LocalTaskClient

        base = f"http://127.0.0.1:{self.server.server_port}"
        reader = TaskEvents(base)
        client = LocalTaskClient(self.server.server_port)
        initial = reader.next()["task"]
        first_files, first = self._desktop_operation("first-request")
        second_files, second = self._desktop_operation("second-request")
        _, kind, reply = submit_task(base, "operations", first)
        self.assertEqual(kind, "reply")
        review = reader.next()["task"]
        self.assertTrue(current_preview_reply(review, reply, None))
        self.assertTrue(current_preview_reply(initial, reply, None))
        if not newer_event_first:
            self.assertTrue(current_task_reply(initial, reply))
            self.assertEqual(control_target(initial, False, None, None, reply["request_id"], reply["generation"]),
                             (reply["request_id"], reply["generation"]))
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with self.agent._lock:
                    answer = pool.submit(submit_task, base, "operations", second)
                    job = self._wait_for_desktop_job(second["request_id"])
                    current = reader.next()["task"]
                    self.assertEqual(current["request_id"], job.ident)
                    self.assertEqual(current["service_epoch"], reply["service_epoch"])
                    self.assertGreater(current["generation"], reply["generation"])
                    self.assertFalse(current_task_reply(current, reply))
                    self.assertFalse(current_preview_reply(current, reply, None))
                    # The previous request can disappear between consecutive snapshots.
                    self.assertTrue(observe_submission(current, first["request_id"], None, False)[1])
                    local_id = first["request_id"] if newer_event_first else None
                    self.assertTrue(task_can_stop(current, True, local_id, reply["approval_id"]))
                    target, generation = control_target(current, True, local_id, reply["generation"],
                                                        reply["request_id"], reply["generation"])
                    self.assertEqual((target, generation), (job.ident, job.generation))
                    self.assertFalse(client.control("interrupt", reply, None))
                    self.assertFalse(client.control("discard_preview", reply, None))
                    stop = client.control_reply("interrupt", {
                        "request_id": target, "generation": generation, "service_epoch": current["service_epoch"]}, None)
                    self.assertEqual((stop["request_id"], stop["generation"]), (target, generation))
                _, kind, stopped = answer.result(timeout=5)
                self.assertEqual(kind, "reply")
                self.assertEqual(stopped["task_state"], "stopped")
                self.assertFalse(client.status()["has_preview"])
            finally:
                self.server.stop_for_shutdown()
        self.assertTrue(all(path.is_file() for path in first_files + second_files))

    def test_desktop_newer_task_event_before_late_reply_preserves_stop(self):
        self._check_desktop_late_reply(newer_event_first=True)

    def test_desktop_reply_before_newer_task_event_preserves_stop(self):
        self._check_desktop_late_reply(newer_event_first=False)

    def test_desktop_cancel_unknown_submission_after_replacement(self):
        from emberos.desktop_control import submit_task, control_target, current_preview_reply
        from emberos.voice import LocalTaskClient

        base = f"http://127.0.0.1:{self.server.server_port}"
        _, first = self._desktop_operation("old-submission")
        _, second = self._desktop_operation("replacement-submission")
        _, kind, old = submit_task(base, "operations", first)
        self.assertEqual(kind, "reply")
        _, kind, replacement = submit_task(base, "operations", second)
        self.assertEqual(kind, "reply")
        code, _ = self.post("/cancel-submission", request_id=old["request_id"],
                            service_epoch=old["service_epoch"])
        self.assertEqual(code, 409)
        client = LocalTaskClient(self.server.server_port)
        state = client.status()
        self.assertEqual(state["service_epoch"], old["service_epoch"])
        self.assertNotEqual(state["request_id"], old["request_id"])
        self.assertFalse(current_preview_reply(state, old, None))
        self.assertTrue(current_preview_reply(state, replacement, None))
        self.assertEqual(control_target(state, False, None, None, None, None),
                         (replacement["request_id"], replacement["generation"]))

    def test_desktop_restart_rejects_old_reply_and_preview(self):
        from emberos.desktop_control import submit_task, current_task_reply, current_preview_reply, control_target
        from emberos.voice import LocalTaskClient

        port = self.server.server_port
        base = f"http://127.0.0.1:{port}"
        files, payload = self._desktop_operation("restart-request")
        _, kind, reply = submit_task(base, "operations", payload)
        self.assertEqual(kind, "reply")
        self.assertTrue(current_preview_reply(self.server.task_status(), reply, None))
        self.service_cleanup.close()
        self.start_service(port)
        client = LocalTaskClient(port)
        current = client.status()
        self.assertNotEqual(current["service_epoch"], reply["service_epoch"])
        self.assertFalse(current_task_reply(current, reply))
        self.assertFalse(current_preview_reply(current, reply, None))
        self.assertEqual(control_target(current, False, None, None, None, None), (None, None))
        self.assertFalse(client.control("discard_preview", reply, None))
        self.assertEqual(self.decide(reply, service_epoch=reply["service_epoch"])[0], 409)
        # The replacement service can reuse the same request ID and generation.
        from emberos.local_access import api_get
        payload["service_epoch"] = current["service_epoch"]
        _, kind, replacement = submit_task(base, "operations", payload)
        self.assertEqual(kind, "reply")
        review = api_get(base + "/preview", timeout=2).json()
        self.assertEqual(review["request_id"], reply["request_id"])
        self.assertEqual(review["generation"], reply["generation"])
        self.assertEqual(review["service_epoch"], current["service_epoch"])
        self.assertNotEqual(review["service_epoch"], reply["service_epoch"])
        self.assertNotEqual(review["approval_id"], reply["approval_id"])
        self.assertEqual(self.decide(reply, service_epoch=reply["service_epoch"])[0], 409)
        self.assertTrue(client.control("discard_preview", replacement, None))
        self.assertTrue(all(path.is_file() for path in files))

    def test_desktop_event_connections_are_bounded_and_wake(self):
        from emberos.desktop_control import TaskEvents
        base = f"http://127.0.0.1:{self.server.server_port}"
        readers = [TaskEvents(base) for _ in range(4)]
        initial = [reader.next() for reader in readers]
        self.assertTrue(all(event["task"]["display"]["state"] == "idle" for event in initial))
        with ThreadPoolExecutor(max_workers=len(readers)) as pool:
            waiting = [pool.submit(reader.next) for reader in readers]
            deadline = time.monotonic()+3
            while self.server._event_slots._value and time.monotonic()<deadline:
                threading.Event().wait(0.01)
            self.assertEqual(self.server._event_slots._value,0)
            self.assertEqual(self.post("/task-events",epoch=initial[0]["epoch"],
                                       after=initial[0]["sequence"])[0],429)
            code, result = self.post("/operations",steps=[
                {"id":"ram","depends_on":[],"tool":"ram_status","params":{}}])
            self.assertEqual(code,200)
            self.assertEqual(result["task_state"],"completed")
            for future, previous in zip(waiting,initial):
                event = future.result(timeout=3)
                self.assertGreater(event["sequence"],previous["sequence"])
            self.assertEqual(self.server._event_slots._value,len(readers))

    def test_pause_expires_real_text_result_before_publication(self):
        # A real unavailable-model result must still have a current pause generation.
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        job = self.server.start_job("language-result")
        try:
            result = self.agent.run_once(text)
            self.assertIn("unavailable", result)
            self.assertTrue(self.server.control("voice_pause", job.ident, job.generation, "voice-hold"))
            self.assertTrue(self.server.control("resume", job.ident, job.generation))
            code, data = self.server.finish_job(job, 200, {"response": result, "pending_confirmation": False})
            self.assertEqual(code, 200)
            self.assertIn("expired", data["response"])
            self.assertFalse(data["pending_confirmation"])
        finally:
            if self.server.active_job():
                self.server.stop_for_shutdown()
                self.server.finish_job(job, 200, {"response": "", "pending_confirmation": False})

    def test_revised_undo_requires_a_new_approval(self):
        agent = self.agent
        folder = self.root / "inbox"
        self.project_files(folder)
        _, preview = self.preview(folder)
        self.assertEqual(self.decide(preview)[0], 200)
        _, undo = self.post("/control", action="rollback")
        _, revised = self.decide(undo, "select", file_index=1)
        self.assertNotEqual(undo["approval_id"], revised["approval_id"])
        self.assertEqual(self.decide(undo)[0], 409)
        self.assertEqual(sum(path.is_file() for path in folder.rglob("*") if path.parent != folder), 2)
        self.assertEqual(self.decide(revised)[0], 200)
        self.assertEqual(sum(path.is_file() for path in folder.iterdir()), 1)
        self.assertEqual(sum(path.is_file() for path in folder.rglob("*") if path.parent != folder), 1)

    def test_stopped_document_preview_cannot_write(self):
        target = self.root / "late.md"
        steps = [{"id": "write", "depends_on": [], "tool": "write_document",
                  "params": {"path": str(target),
                             "content": (ROOT_DIR / "README.md").read_text(encoding="utf-8")}}]
        _, preview = self.post("/operations", steps=steps)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.agent._lock:
                answer = pool.submit(self.decide, preview, request_id="doc")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and self.server.active_job() != "doc":
                    threading.Event().wait(0.01)
                self.assertEqual(self.server.active_job(), "doc")
                self.assertEqual(self.post("/control", action="interrupt", request_id="doc",
                                           generation=self.server.task_status()["generation"])[0], 200)
            self.assertEqual(answer.result()[1]["task_state"], "stopped")
        self.assertFalse(target.exists())
