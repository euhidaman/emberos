"""Use a loopback server and a fake agent. Do not start any model."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import threading
import unittest
from unittest.mock import Mock

from emberos.request_control import AgentServer
from emberos.service import AgentAPIHandler


class RequestControl(unittest.TestCase):
    def setUp(self):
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

    def post(self, path, **fields):
        client = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            client.request("POST", path, json.dumps(fields), {"Content-Type":"application/json"})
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
            return "Stopped"

        self.agent.run_once.side_effect = query
        with ThreadPoolExecutor(max_workers=1) as pool:
            answer = pool.submit(self.post, "/query", input="test", request_id="task-one")
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(self.post("/status")[1]["busy"])
                self.agent.snapshot_mgr.has_snapshots.assert_not_called()
                self.assertEqual(self.post("/query", input="later")[0], 409)
                self.assertEqual(self.post("/restart")[0], 409)
                self.assertEqual(self.post("/control", action="rollback")[0], 409)
                self.assertEqual(self.post("/control", action="interrupt", request_id="old")[0], 409)
                self.assertFalse(self.agent.interrupt_flag)
                self.assertEqual(self.post("/control", action="interrupt", request_id="task-one")[0], 200)
            finally:
                release.set()
            self.assertEqual(answer.result()[1]["response"], "Stopped")
        self.assertFalse(self.agent.interrupt_flag)
        self.assertIsNone(self.server.active_job())
        self.assertEqual(self.post("/control", action="interrupt")[0], 409)

    def test_second_listener_cannot_evict_the_first(self):
        with self.assertRaises(OSError):
            AgentServer(self.server.server_address, AgentAPIHandler, self.agent)

    def test_malformed_id_cannot_start_work(self):
        self.assertEqual(self.post("/query", input="test", request_id=[])[0], 400)
        self.agent.run_once.assert_not_called()
