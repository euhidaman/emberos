"""Use a loopback server and a fake agent. Do not start any model."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import requests
from unittest.mock import Mock, patch

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.llm_client import LLMClient
from emberos.request_control import AgentServer
from emberos.service import AgentAPIHandler


class RequestControl(unittest.TestCase):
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
            self.agent.pending_clarification = {"intent": "create_doc"}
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
        self.assertIsNone(self.agent.pending_clarification)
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

    def real_agent(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.enterContext(patch.object(snapshot, "BACKUP_DIR", root / "journal"))
        agent = EmberAgent.__new__(EmberAgent)
        agent._lock = threading.RLock()
        agent.pending_clarification = agent.pending_confirmation = None
        agent._store_turn = Mock()
        agent._ctx = {}
        agent.llm = None
        agent.snapshot_mgr = snapshot.SnapshotManager()
        self.server.agent = agent
        return agent, root

    def test_new_preview_invalidates_old_approval_and_bare_yes(self):
        agent, root = self.real_agent()
        first, second = root / "first", root / "second"
        for folder in (first, second):
            folder.mkdir()
            (folder / "photo.png").write_bytes(b"synthetic")
        _, old = self.post("/query", input=f'organize files by type in "{first}"')
        _, missing = self.post("/query", input=f'organize files by type in "{root / "missing"}"')
        self.assertFalse(missing["pending_confirmation"])
        self.assertEqual(self.post("/query", input="yes")[0], 409)
        _, new = self.post("/query", input=f'organize files by type in "{second}"')
        self.assertNotEqual(old["approval_id"], new["approval_id"])
        self.assertLess(old["generation"], new["generation"])
        self.assertEqual(self.post("/query", input="yes")[0], 409)
        self.assertEqual(self.post("/query", input="yes", approval_id=old["approval_id"])[0], 409)
        self.assertTrue((first / "photo.png").exists())
        self.assertTrue((second / "photo.png").exists())
        code, result = self.post("/query", input=f'yes {new["approval_id"]}')
        self.assertEqual(code, 200)
        self.assertIn("Moved 1", result["response"])
        self.assertTrue((first / "photo.png").exists())
        self.assertTrue((second / "Images" / "photo.png").exists())
        self.assertEqual(self.post("/query", input="yes", approval_id=new["approval_id"])[0], 409)

    def test_pause_and_resume_real_folder_moves_at_a_file_boundary(self):
        agent, root = self.real_agent()
        folder = root / "inbox"
        folder.mkdir()
        for name in ("a.png", "b.png"):
            (folder / name).write_bytes(b"synthetic")
        _, preview = self.post("/query", input=f'organize files by type in "{folder}"')
        committed, release = threading.Event(), threading.Event()
        commit = agent.snapshot_mgr.commit

        def commit_at_boundary(ident):
            commit(ident)
            if not committed.is_set():
                committed.set()
                self.assertTrue(release.wait(5))

        with patch.object(agent.snapshot_mgr, "commit", side_effect=commit_at_boundary):
            with ThreadPoolExecutor(max_workers=1) as pool:
                answer = pool.submit(self.post, "/query", input="yes",
                                     approval_id=preview["approval_id"], request_id="move")
                try:
                    self.assertTrue(committed.wait(2))
                    job = agent.job_token
                    self.assertEqual(self.post("/control", action="pause", request_id="move", generation=2)[0], 200)
                    release.set()
                    with job.condition:
                        self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=2))
                    self.assertEqual(len(list(folder.glob("*.png"))), 1)
                    self.assertEqual(len(list((folder / "Images").glob("*.png"))), 1)
                    self.assertEqual(self.post("/control", action="resume", request_id="move", generation=2)[0], 200)
                    self.assertIn("Moved 2", answer.result()[1]["response"])
                finally:
                    self.post("/control", action="interrupt", request_id="move", generation=2)
                    release.set()
        self.assertEqual(len(list((folder / "Images").glob("*.png"))), 2)

    def test_model_connection_error_does_not_retry_a_stopped_job(self):
        client = LLMClient()
        stopped = threading.Event()
        client.cancelled = stopped.is_set

        def fail(*args, **kwargs):
            stopped.set()
            raise requests.ConnectionError("synthetic failure")

        with patch.object(client._session, "post", side_effect=fail) as post:
            with self.assertRaises(InterruptedError):
                client.chat([{"role": "user", "content": "fixture"}])
            post.assert_called_once()

    def test_model_success_after_stop_discards_the_reply(self):
        client = LLMClient()
        stopped = threading.Event()
        client.cancelled = stopped.is_set
        response = Mock()
        response.json.return_value = {"choices": [{"message": {"content": "Late reply"}}]}

        def complete(*args, **kwargs):
            stopped.set()
            return response

        with patch.object(client._session, "post", side_effect=complete) as post:
            with self.assertRaises(InterruptedError):
                client.chat([{"role": "user", "content": "fixture"}])
            post.assert_called_once()

    def test_revised_undo_requires_a_new_approval(self):
        agent, root = self.real_agent()
        folder = root / "inbox"
        folder.mkdir()
        for name in ("a.png", "b.png"):
            (folder / name).write_bytes(b"synthetic")
        _, preview = self.post("/query", input=f'organize files by type in "{folder}"')
        self.assertEqual(self.post("/query", input="yes", approval_id=preview["approval_id"])[0], 200)
        _, undo = self.post("/control", action="rollback")
        _, revised = self.post("/query", input="undo file 1", approval_id=undo["approval_id"])
        self.assertNotEqual(undo["approval_id"], revised["approval_id"])
        self.assertEqual(self.post("/query", input="yes", approval_id=undo["approval_id"])[0], 409)
        self.assertEqual(len(list((folder / "Images").glob("*.png"))), 2)
        self.assertEqual(self.post("/query", input="yes", approval_id=revised["approval_id"])[0], 200)
        self.assertEqual(len(list(folder.glob("*.png"))), 1)
        self.assertEqual(len(list((folder / "Images").glob("*.png"))), 1)

    def test_late_model_document_cannot_write_after_stop(self):
        agent, root = self.real_agent()
        entered, release = threading.Event(), threading.Event()

        def chat(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return "Synthetic document"

        agent.llm = Mock()
        agent.llm.chat.side_effect = chat
        agent._route_special_intents = lambda text: agent._execute_create_doc(
            {"topic": "fixture", "save_dir": str(root), "filename": "late.md"})
        with ThreadPoolExecutor(max_workers=1) as pool:
            answer = pool.submit(self.post, "/query", input="draft", request_id="doc")
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.post("/control", action="interrupt", request_id="doc", generation=1)[0], 200)
            finally:
                release.set()
            self.assertEqual(answer.result()[1]["task_state"], "stopped")
        self.assertFalse((root / "late.md").exists())

    def test_second_listener_cannot_evict_the_first(self):
        with self.assertRaises(OSError):
            AgentServer(self.server.server_address, AgentAPIHandler, self.agent)

    def test_malformed_id_cannot_start_work(self):
        self.assertEqual(self.post("/query", input="test", request_id=[])[0], 400)
        self.agent.run_once.assert_not_called()
