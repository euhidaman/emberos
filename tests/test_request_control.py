"""Separate legacy control fixtures from real service and file checks."""
from concurrent.futures import ThreadPoolExecutor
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


class RealRequestControl(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(patch.dict(os.environ, {"EMBEROS_RUNTIME_DIR": str(self.root / "runtime")}))
        self.enterContext(patch.object(snapshot, "BACKUP_DIR", self.root / "journal"))
        self.agent = EmberAgent(Config(memory_db_path=str(self.root / "memory.db"),
                                       model_path=str(self.root / "absent.gguf"),
                                       model_pack_dir=str(self.root / "packs")))
        self.addCleanup(self.agent.stop)
        self.server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, self.agent)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stop_for_shutdown)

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
                    self.assertEqual(self.post("/control", action="resume", request_id="move", generation=2)[0], 200)
                    self.assertIn("Moved 2", answer.result()[1]["response"])
                finally:
                    self.post("/control", action="interrupt", request_id="move", generation=2)
                    release.set()
        self.assertEqual(sum(path.is_file() for path in folder.rglob("*") if path.parent != folder), 2)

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
