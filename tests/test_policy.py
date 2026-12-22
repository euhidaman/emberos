"""Policy evidence from real loopback requests and copies of project files."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.client import HTTPConnection
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import inspect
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
from uuid import uuid4

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config, ROOT_DIR
from emberos.local_access import LocalAccess, authorization_headers, api_get, api_post
import requests
from desktop.launcher import api_state, READY
from emberos.policy import (Approval, DENIED, LOCAL_PRINCIPAL, LOCAL_EFFECTS,
                            READ_ONLY, REVIEW_EFFECTS)
from emberos.request_control import AgentServer
from emberos.service import AgentAPIHandler
from emberos.voice import LocalTaskClient


class PolicyIntegration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.sources = (ROOT_DIR / "README.md", ROOT_DIR / "emberos" / "config.py")
        self.files = [self.project / source.name for source in self.sources]
        for source, target in zip(self.sources, self.files):
            shutil.copy2(source, target)
        self.originals = {path: path.read_bytes() for path in self.files}
        old_runtime = os.environ.get("EMBEROS_RUNTIME_DIR")
        os.environ["EMBEROS_RUNTIME_DIR"] = str(self.root / "runtime")
        self.addCleanup(self.restore_env, "EMBEROS_RUNTIME_DIR", old_runtime)
        embedding = os.environ.pop("EMBEROS_EMBEDDING_PATH", None)
        self.addCleanup(self.restore_env, "EMBEROS_EMBEDDING_PATH", embedding)
        previous_backup = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root / "journal"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", previous_backup)
        config = Config(memory_db_path=str(self.root / "memory.db"),
                        model_path=str(self.root / "missing-model"),
                        model_pack_dir=str(self.root / "packs"))
        self.agent = EmberAgent(config)
        self.addCleanup(self.agent.stop)
        self.server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, self.agent)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stop_for_shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.client = LocalTaskClient(self.server.server_port)

    @staticmethod
    def restore_env(name, previous):
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous

    def request(self, method, path, fields=None, headers=None):
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            if headers is None:
                headers = authorization_headers(self.server.server_port)
            body = json.dumps(fields) if fields is not None else None
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def query(self, text, **fields):
        code, response = self.request("POST", "/query", {"input": text, **fields})
        self.assertEqual(code, 200, response.get("error"))
        return response

    def operations(self, calls):
        steps = [{"id": str(i), "depends_on": [], **call} for i, call in enumerate(calls, 1)]
        code, result = self.request("POST", "/operations", {"steps": steps})
        self.assertEqual(code, 200)
        return result

    def propose(self, tool, **params):
        return self.operations([{"tool": tool, "params": params}])

    @staticmethod
    def decision_fields(preview, decision="approve", **fields):
        return {"decision": decision, "approval_id": preview["approval_id"],
                "preview_request_id": preview["request_id"], "preview_generation": preview["generation"],
                **fields}

    def approve(self, preview, **fields):
        self.assertTrue(preview["pending_confirmation"])
        return self.request("POST", "/approval", self.decision_fields(preview, **fields))

    def assert_originals(self):
        for path, data in self.originals.items():
            self.assertEqual(path.read_bytes(), data)

    def test_desktop_scope_uses_authenticated_program_controls(self):
        code, _ = self.request("POST", "/desktop-scope", {"action": "list"}, headers={})
        self.assertEqual(code, 403)
        for data in ({"action": "grant", "window_id": self.files[0].name},
                     {"action": "grant", "window_id": self.files[0].name, "non_private": False},
                     {"action": "crop", "path": str(self.files[0]), "bounds": [0, 0, 1, 1]}):
            code, _ = self.request("POST", "/desktop-scope", data)
            self.assertEqual(code, 400)
        self.assertIsNone(self.agent.tools.desktop._process)
        denied = self.propose("observe_desktop")
        self.assertFalse(denied["pending_confirmation"])
        self.assertFalse(self.agent.tools.desktop.available)
        code, result = self.request("POST", "/desktop-scope", {"action": "revoke"})
        self.assertEqual(code, 200)
        self.assertEqual(result["status"], "revoked")

    def test_desktop_action_review_is_authenticated_and_model_free(self):
        action = {"action": "actions"}
        code, _ = self.request("POST", "/desktop-scope", action, headers={})
        self.assertEqual(code, 403)
        code, results = self.request("POST", "/desktop-scope", action)
        self.assertEqual(code, 200)
        self.assertEqual(results["scope"]["records"], [])
        ident = self.agent.snapshot_mgr.new_job()
        review = {"action": "review_action", "record_id": ident, "reviewed": True}
        code, _ = self.request("POST", "/desktop-scope", review, headers={})
        self.assertEqual(code, 403)
        code, _ = self.request("POST", "/desktop-scope", {**review, "reviewed": False})
        self.assertEqual(code, 400)
        code, _ = self.request("POST", "/desktop-scope", review)
        self.assertEqual(code, 409)
        result = self.propose("set_desktop_checkbox", observation_id=ident,
                              control_id=ident, checked=True)
        self.assertFalse(result["pending_confirmation"])
        self.assertEqual(result["task_state"], "failed")
        self.assertIsNone(self.agent.tools.desktop._process)
        self.assertIsNone(self.agent.bitnet._proc)

    def test_invalid_desktop_intent_blocks_effects_without_native_access(self):
        marker = self.agent.snapshot_mgr.root / "desktop-active.json"
        shutil.copy2(ROOT_DIR / "config" / "default.json", marker)
        code, _ = self.request("POST", "/desktop-scope", {"action": "actions"})
        self.assertEqual(code, 409)
        with self.assertRaisesRegex(ValueError, "prepared desktop action record"):
            self.agent.snapshot_mgr.desktop_action_blocked()
        self.assertEqual(marker.read_bytes(), (ROOT_DIR / "config" / "default.json").read_bytes())
        self.assertIsNone(self.agent.tools.desktop._process)
        self.assertIsNone(self.agent.bitnet._proc)

    def test_cli_review_commands_and_new_conversation(self):
        # Use the real CLI in a disposable installation with this listener.
        client_root = self.root / "client"
        shutil.copytree(ROOT_DIR / "emberos", client_root / "emberos",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT_DIR / "use_cases", client_root / "use_cases",
                        ignore=shutil.ignore_patterns("__pycache__"))
        config_dir = client_root / "config"
        config_dir.mkdir()
        config = json.loads((ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8"))
        config["agent_api_port"] = self.server.server_port
        (config_dir / "default.json").write_text(json.dumps(config), encoding="utf-8")

        def cli(*args, check=True):
            return subprocess.run([sys.executable, "-B", "-m", "emberos.cli", *args],
                                  cwd=client_root, capture_output=True, text=True,
                                  timeout=20, check=check)

        def approval_args(output):
            prefix = "Approve with python -B -m emberos.cli "
            line = next(line for line in output.splitlines() if line.startswith(prefix))
            return line.removeprefix(prefix).split()

        target = self.files[0]
        arguments = json.dumps({"path": str(target)})
        preview = cli("operation", "delete_file", arguments)
        stale = approval_args(preview.stdout)
        old_session = self.agent.session_id
        cli("new-conversation")
        self.assertNotEqual(self.agent.session_id, old_session)
        self.assertFalse(self.client.status()["has_preview"])
        self.assertNotEqual(cli(*stale, check=False).returncode, 0)
        self.assert_originals()

        preview = cli("operation", "delete_file", arguments)
        review = approval_args(preview.stdout)
        canceled = cli("task-control", "interrupt", review[3])
        self.assertIn("Preview canceled", canceled.stdout)
        self.assertNotEqual(cli(*review, check=False).returncode, 0)
        self.assert_originals()

        preview = cli("operation", "delete_file", arguments)
        review = approval_args(preview.stdout)
        subprocess.run([sys.executable, "-B", "-c", "from emberos.tray import _stop_task; _stop_task()"],
                       cwd=client_root, capture_output=True, text=True, timeout=20, check=True)
        self.assertNotEqual(cli(*review, check=False).returncode, 0)
        self.assert_originals()

        preview = cli("operation", "delete_file", arguments)
        cli(*approval_args(preview.stdout))
        self.assertFalse(target.exists())
        recovery = cli("recover")
        cli(*approval_args(recovery.stdout))
        self.assert_originals()
        history = cli("desktop-scope", "actions")
        self.assertEqual(json.loads(history.stdout)["records"], [])
        record_id = self.agent.snapshot_mgr.new_job()
        self.assertNotEqual(cli("desktop-scope", "review_action", record_id, check=False).returncode, 0)
        self.assertNotEqual(cli("desktop-scope", "review_action", record_id, "--reviewed",
                                check=False).returncode, 0)

    def test_protected_endpoints_require_current_user_credential(self):
        headers = (
            {},
            {"Authorization": "Bearer invalid"},
            {**authorization_headers(self.server.server_port), "Origin": "null"},
            {**authorization_headers(self.server.server_port), "Host": "example.invalid"},
        )
        endpoints = (("GET", "/status"), ("GET", "/task-status"),
                     ("POST", "/status"), ("POST", "/query"), ("POST", "/control"),
                     ("POST", "/restart"), ("POST", "/operations"), ("POST", "/approval"),
                     ("GET", "/capabilities"), ("GET", "/history"), ("GET", "/preview"),
                     ("GET", "/desktop-history"), ("POST", "/task-events"),
                     ("POST", "/new-conversation"), ("POST", "/cancel-submission"))
        for method, path in endpoints:
            for auth in headers:
                with self.subTest(method=method, path=path):
                    code, _ = self.request(method, path, headers=auth)
                    self.assertEqual(code, 403)
        self.assertEqual(self.client.status()["generation"], 0)
        self.assert_originals()
        self.assertEqual(api_get(self.base + "/health", timeout=3).status_code, 200)
        self.assertEqual(api_state(self.server.server_port), READY)

    def test_health_liveness_exposes_no_task_data_or_listener_proof(self):
        preview = self.propose("delete_file", path=str(self.files[0]))
        self.assertTrue(preview["pending_confirmation"])
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), {"status": "ok"})
            self.assertIsNone(response.getheader("X-Ember-Proof"))
        finally:
            connection.close()
        for headers in (
            {"Authorization": "Bearer invalid"},
            {"Origin": "null"},
            {"Host": "example.invalid"},
            {"X-Ember-Nonce": "0" * 64, "X-Ember-Proof": "0" * 64},
            {"X-Ember-Proof": "0" * 64},
            {"Content-Length": "1"},
            {"Transfer-Encoding": "chunked"},
        ):
            with self.subTest(headers=tuple(headers)):
                self.assertEqual(self.request("GET", "/health", headers=headers)[0], 403)
        self.assertTrue(self.client.status()["has_preview"])
        self.assert_originals()

    def test_expect_continue_requires_authorization(self):
        connection = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.request("POST", "/query", json.dumps({"input": self.files[0].name}),
                               {"Expect": "100-continue"})
            response = connection.getresponse()
            self.assertEqual(response.status, 403)
            response.read()
        finally:
            connection.close()
        self.assertEqual(self.client.status()["generation"], 0)

    def test_api_credential_permissions_and_rotation(self):
        token_path = self.server.access.path
        before = authorization_headers(self.server.server_port)
        if os.name != "nt":
            self.assertEqual(token_path.stat().st_mode & 0o777, 0o600)
            token_path.chmod(0o644)
            try:
                with self.assertRaises(PermissionError):
                    authorization_headers(self.server.server_port)
            finally:
                token_path.chmod(0o600)
        else:
            self.assertNotIn(before["Authorization"].split()[1].encode("ascii"),
                             token_path.read_bytes())
        # A real second listener cannot use the first listener's credential.
        with AgentServer(("127.0.0.1", 0), AgentAPIHandler, self.agent) as other:
            self.assertFalse(other.access.accepts(before["Authorization"]))
            self.assertNotEqual(other.access.path, token_path)
            other_path = other.access.path
        self.assertFalse(other_path.exists())
        self.assertEqual(authorization_headers(self.server.server_port), before)

    def test_unrelated_loopback_listener_receives_no_query(self):
        # The actual standard-library file server has no EmberOS credential.
        observed = []
        project = self.project

        class FileServer(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(project), **kwargs)

            def log_request(self, code="-", size="-"):
                observed.append((self.command, self.path))

        with ThreadingHTTPServer(("127.0.0.1", 0), FileServer) as listener:
            access = LocalAccess(listener.server_port)
            thread = threading.Thread(target=listener.serve_forever, args=(0.02,))
            thread.start()
            try:
                base = f"http://127.0.0.1:{listener.server_port}"
                with self.assertRaises(requests.ConnectionError):
                    api_post(base + "/query", json={"input": self.files[0].name}, timeout=3)
                self.assertEqual([entry for entry in observed if entry[0] == "POST"], [])
                self.assertIn(("GET", "/health"), observed)
            finally:
                listener.shutdown()
                thread.join(3)
                access.close()

    def test_redirected_file_targets_cannot_escape_selected_scope(self):
        outside = self.root / "outside"
        outside.mkdir()
        target = outside / self.files[1].name
        shutil.copy2(self.sources[1], target)
        link = self.project / "redirected"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Native symbolic link creation is unavailable: {exc}")
        proposal = self.propose("read_file", path=str(link / target.name))
        self.assertFalse(proposal["pending_confirmation"])
        self.assertIn("redirected", proposal["response"].lower())
        archive = self.root / "archive.zip"
        preview = self.propose("compress_to_zip", sources=[str(self.project)], dst=str(archive))
        self.assertTrue(preview["pending_confirmation"])
        _, result = self.approve(preview)
        self.assertIn("redirected", result["response"].lower())
        self.assertFalse(archive.exists())
        self.assertEqual(target.read_bytes(), self.sources[1].read_bytes())
        self.assert_originals()

    def test_concurrent_approval_requests_apply_one_effect(self):
        target = self.root / self.files[0].name
        text = self.files[0].read_text(encoding="utf-8")
        preview = self.propose("write_file", path=str(target), content=text)
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = [pool.submit(self.approve, preview, request_id=uuid4().hex) for _ in range(2)]
            codes = [answer.result(timeout=5)[0] for answer in answers]
        self.assertEqual(sorted(codes), [200, 409])
        self.assertEqual(target.read_text(encoding="utf-8"), text)
        self.assert_originals()

    def test_public_registry_schemas_have_policy_and_callable(self):
        registry = self.agent.tools
        for name, tool in registry._tools.items():
            self.assertIn(name, READ_ONLY | LOCAL_EFFECTS | REVIEW_EFFECTS | DENIED)
            self.assertEqual(set(tool.parameters), set(inspect.signature(tool.func).parameters))
        public_tools = {item["name"] for item in registry.list_tools()}
        self.assertFalse(public_tools & DENIED)
        self.assertEqual(public_tools, {item["name"] for item in
                                        self.request("GET", "/capabilities")[1]["capabilities"]})
        for item in registry.list_tools():
            self.assertIn("group", item)
            for param in item["parameters"].values():
                self.assertIs(type(param["required"]), bool)

    def test_typed_read_and_authenticated_cli_transport(self):
        response = api_post(self.base + "/operations", json={"steps": [
            {"id": "read", "depends_on": [], "tool": "list_dir",
             "params": {"path": str(self.project)}}]}, timeout=5)
        response.raise_for_status()
        code, result = self.approve(response.json())
        self.assertEqual(code, 200)
        for path in self.files:
            self.assertIn(path.name, result["response"])
        self.assertIn("unavailable", self.query(f'list files in "{self.project}"')["response"])
        self.assert_originals()

    def test_registry_write_requires_exact_one_use_approval(self):
        target = self.root / self.files[0].name
        text = self.files[0].read_text(encoding="utf-8")
        preview = self.propose("write_file", path=str(target), content=text)
        self.assertTrue(preview["pending_confirmation"])
        self.assertFalse(target.exists())
        self.assertEqual(self.request("POST", "/approval", self.decision_fields(preview), headers={})[0], 403)
        self.assertFalse(target.exists())
        self.assertEqual(self.approve(preview)[0], 200)
        self.assertEqual(target.read_text(encoding="utf-8"), text)
        self.assertEqual(self.approve(preview)[0], 409)
        self.assert_originals()

    def test_registry_write_document_overwrite_and_exact_job_recovery(self):
        target = self.files[0]
        content = self.sources[1].read_text(encoding="utf-8")
        preview = self.propose("write_document", path=str(target), content=content, fmt="md")
        code, result = self.approve(preview)
        self.assertEqual(code, 200)
        self.assertIn("Document saved", result["response"])
        self.assertEqual(target.read_text(encoding="utf-8"), content)
        entry, = self.agent.snapshot_mgr.peek_last_batch()
        other = self.root / "copy.py"
        self.approve(self.propose("copy_file", src=str(self.files[1]), dst=str(other)))
        undo = self.propose("undo", job_id=entry["job_id"])
        self.assertTrue(undo["pending_confirmation"])
        self.assertIn(str(target), undo["response"])
        self.assertEqual(self.approve(undo)[0], 200)
        self.assert_originals()
        self.assertEqual(other.read_bytes(), self.originals[self.files[1]])

    def test_stale_undo_approval_does_not_remove_edited_copy(self):
        target = self.root / self.files[0].name
        self.approve(self.propose("copy_file", src=str(self.files[0]), dst=str(target)))
        undo = self.propose("undo")
        shutil.copy2(self.files[1], target)
        edited = target.read_bytes()
        _, result = self.approve(undo)
        self.assertIn("changed", result["response"])
        self.assertEqual(target.read_bytes(), edited)
        self.assert_originals()

    def test_new_write_nested_parent_and_exact_undo(self):
        target = self.root / "output" / self.files[0].name
        text = self.files[0].read_text(encoding="utf-8")
        code, result = self.approve(self.propose("write_file", path=str(target), content=text))
        self.assertEqual(code, 200)
        self.assertIn("Written", result["response"])
        self.assertEqual(target.read_text(encoding="utf-8"), text)
        self.assertEqual(self.approve(self.propose("undo"))[0], 200)
        self.assertFalse(target.parent.exists())
        self.assert_originals()

    def test_directory_copy_approval_checks_nested_file_versions(self):
        nested = self.project / "nested"
        nested.mkdir()
        file = nested / self.files[0].name
        shutil.copy2(self.files[0], file)
        target = self.root / "copied"
        preview = self.propose("copy_file", src=str(self.project), dst=str(target))
        shutil.copy2(self.files[1], file)
        _, result = self.approve(preview)
        self.assertIn("changed", result["response"])
        self.assertFalse(target.exists())
        self.assert_originals()

    def test_archive_output_is_recoverable(self):
        import zipfile
        archive = self.root / "sources.zip"
        preview = self.propose("compress_to_zip", sources=[str(path) for path in self.files],
                               dst=str(archive))
        _, result = self.approve(preview)
        self.assertIn("Archive created", result["response"])
        with zipfile.ZipFile(archive) as reader:
            for path in self.files:
                self.assertEqual(reader.read(path.name), self.originals[path])
        self.assertEqual(self.approve(self.propose("undo"))[0], 200)
        self.assertFalse(archive.exists())
        self.assert_originals()

    def test_invalid_proposals_have_no_partial_effects(self):
        target = self.root / self.files[0].name
        valid = {"tool": "write_file", "params": {
            "path": str(target), "content": self.files[0].read_text(encoding="utf-8")}}
        invalid = [
            {"tool": "write_file", "params": {"path": str(target)}},
            {"tool": "write_file", "params": {**valid["params"], "extra": True}},
            {"tool": "write_file", "params": {"path": [str(target)], "content": ""}},
            {"tool": "delete_file", "params": {"path": self.files[0].name}},
            {"tool": "volume_up", "params": {"steps": True}},
            {"tool": "grep_file", "params": {"path": str(self.files[0]), "pattern": "["}},
            {"tool": "search_web", "params": {"url": self.files[0].as_uri()}},
            {"tool": "run_shell", "params": {"cmd": "git status"}},
            {"tool": "unknown_tool", "params": {}},
            {"tool": "write_file", "params": {"path": str(target), "content": None}},
        ]
        for call in invalid:
            with self.subTest(tool=call["tool"], keys=tuple(call["params"])):
                reply = self.operations([valid, call])
                self.assertFalse(reply["pending_confirmation"])
                self.assertFalse(target.exists())
        duplicate = json.dumps(valid).replace('"tool":', '"tool": "unknown_tool", "tool":', 1)
        for text in (duplicate, json.dumps(valid) + " extra", json.dumps([valid, 1]), json.dumps(valid)):
            reply = self.query(text)
            self.assertFalse(reply["pending_confirmation"])
            self.assertIn("unavailable", reply["response"])
        self.assertFalse(self.query("yes")["pending_confirmation"])
        self.assert_originals()

    def test_changed_target_and_replaced_preview_reject_old_approval(self):
        preview = self.propose("write_file", path=str(self.files[0]),
                               content=self.files[1].read_text(encoding="utf-8"))
        self.assertTrue(preview["pending_confirmation"])
        replacement = self.root / self.files[0].name
        shutil.copy2(self.sources[0], replacement)
        replacement.replace(self.files[0])
        code, result = self.approve(preview)
        self.assertEqual(code, 200)
        self.assertFalse(result["pending_confirmation"])
        self.assertIn("changed", result["response"])
        self.assert_originals()
        old = self.propose("delete_file", path=str(self.files[0]))
        new = self.propose("delete_file", path=str(self.files[1]))
        self.assertEqual(self.approve(old)[0], 409)
        self.assertEqual(self.request("POST", "/approval", self.decision_fields(new, "cancel"))[0], 200)
        self.assert_originals()

    def test_expired_approval_is_rejected_at_api_and_registry(self):
        preview = self.propose("delete_file", path=str(self.files[0]))
        # Set an expired record in the actual server state. The clock is real.
        self.server.approval_deadline = time.monotonic()
        self.assertEqual(self.approve(preview)[0], 409)
        self.assertFalse(self.client.status()["has_preview"])
        self.assert_originals()
        identity = (LOCAL_PRINCIPAL, uuid4().hex, 1)
        args, observation, decision = self.agent.tools.decision(
            "read_file", {"path": str(self.files[0])}, identity, "proposal")
        self.assertEqual(decision, "preview")
        plan = {"tool": "read_file", "params": args}
        expired = replace(Approval.issue(identity, plan, observation), expires=time.monotonic())
        result = self.agent.tools.execute_tool("read_file", args, identity=identity, approval=expired)
        self.assertFalse(result.success)

    def test_registry_approval_requires_exact_job_and_generation(self):
        identity = (LOCAL_PRINCIPAL, uuid4().hex, 1)
        target = self.root / self.files[0].name
        text = self.files[0].read_text(encoding="utf-8")
        args, observation, decision = self.agent.tools.decision(
            "write_file", {"path": str(target), "content": text}, identity, "proposal")
        self.assertEqual(decision, "preview")
        approval = Approval.issue(identity, {"tool": "write_file", "params": args}, observation)
        for other in (
            (LOCAL_PRINCIPAL, uuid4().hex, 1),
            (LOCAL_PRINCIPAL, identity[1], 2),
            (LOCAL_PRINCIPAL, uuid4().hex, 2),
        ):
            result = self.agent.tools.execute_tool("write_file", args, identity=other, approval=approval)
            self.assertFalse(result.success)
            self.assertFalse(target.exists())
        result = self.agent.tools.execute_tool("write_file", args, identity=identity, approval=approval)
        self.assertTrue(result.success, result.error)
        self.assertEqual(target.read_bytes(), self.files[0].read_bytes())
        self.assert_originals()

    def test_registry_approval_cannot_be_replayed_concurrently(self):
        identity = (LOCAL_PRINCIPAL, uuid4().hex, 1)
        args, observation, decision = self.agent.tools.decision(
            "read_file", {"path": str(self.files[0])}, identity, "proposal")
        self.assertEqual(decision, "preview")
        plan = {"tool": "read_file", "params": args}
        approval = Approval.issue(identity, plan, observation)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.agent.tools.execute_tool, "read_file", args,
                                   identity=identity, approval=approval) for _ in range(2)]
            results = [future.result(timeout=5) for future in futures]
        self.assertEqual(sum(result.success for result in results), 1)
        self.assert_originals()

    def test_typed_delete_uses_exact_file_preview(self):
        preview = self.propose("delete_file", path=str(self.files[0]))
        self.assertTrue(preview["pending_confirmation"])
        self.assert_originals()
        self.assertEqual(self.approve(preview)[0], 200)
        self.assertFalse(self.files[0].exists())
        undo = self.propose("undo")
        self.assertEqual(self.approve(undo)[0], 200)
        self.assert_originals()

    def test_typed_organize_uses_exact_move_plan_and_undo(self):
        preview = self.propose("organize_folder", folder=str(self.project), preview_only=False)
        self.assertTrue(preview["pending_confirmation"])
        self.assert_originals()
        late = self.project / "desktop-README.md"
        shutil.copy2(ROOT_DIR / "desktop" / "README.md", late)
        self.assertEqual(self.approve(preview)[0], 200)
        self.assertTrue(late.is_file())
        self.assertTrue(all(not path.exists() for path in self.files))
        undo = self.propose("undo")
        self.assertEqual(self.approve(undo)[0], 200)
        self.assert_originals()
        self.assertEqual(late.read_bytes(), (ROOT_DIR / "desktop" / "README.md").read_bytes())

    def test_task_clear_keeps_rows_completed_after_preview(self):
        for path in self.files:
            self.assertEqual(self.approve(self.propose("add_task", title=path.name))[0], 200)
        tasks = self.agent._task_mgr.list_pending()
        self.assertEqual({task["title"] for task in tasks}, {path.name for path in self.files})
        first, second = tasks
        self.agent._task_mgr.complete(first["id"])
        preview = self.propose("clear_completed_tasks")
        self.assertTrue(preview["pending_confirmation"])
        self.agent._task_mgr.complete(second["id"])
        self.assertEqual(self.approve(preview)[0], 200)
        self.assertEqual([task["id"] for task in self.agent._task_mgr.list_all()], [second["id"]])

    def test_attachment_is_data_even_when_query_contains_an_action(self):
        reply = self.query(f'delete file "{self.files[1]}"', attached_files=[str(self.files[0])])
        self.assertFalse(reply["pending_confirmation"])
        self.assertIn("unavailable", reply["response"])
        self.assert_originals()

    def test_concurrent_stop_and_status_before_real_request_dispatch(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.agent._lock.acquire()
            try:
                answer = pool.submit(self.query, f'organize files by type in "{self.project}"',
                                     request_id=uuid4().hex)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    task = self.client.status()
                    if task["busy"]:
                        break
                    time.sleep(0.01)
                self.assertTrue(task["busy"])
                control = {"action": "interrupt", "request_id": task["request_id"],
                           "generation": task["generation"]}
                refused = pool.submit(self.request, "POST", "/control", control, {})
                accepted = pool.submit(self.request, "POST", "/control", control)
                self.assertEqual(refused.result(timeout=3)[0], 403)
                self.assertEqual(accepted.result(timeout=3)[0], 200)
                self.assertEqual(self.client.status()["task_state"], "stopping")
            finally:
                self.agent._lock.release()
            self.assertEqual(answer.result(timeout=5)["task_state"], "stopped")
        self.assert_originals()

    def test_delayed_voice_control_does_not_use_a_new_preview(self):
        first = self.propose("delete_file", path=str(self.files[0]))
        old = self.client.status()["last_task"]
        second = self.propose("delete_file", path=str(self.files[1]))
        self.assertNotEqual(first["approval_id"], second["approval_id"])
        self.assertFalse(self.client.control("discard_preview", old, uuid4().hex))
        self.assertTrue(self.client.status()["has_preview"])
        self.assertEqual(self.approve(first)[0], 409)
        self.assert_originals()

    def test_batch_delete_and_exact_recovery(self):
        preview = self.propose("delete_files", paths=[str(path) for path in self.files])
        self.assertTrue(preview["pending_confirmation"])
        self.assert_originals()
        self.assertEqual(self.approve(preview)[0], 200)
        self.assertTrue(all(not path.exists() for path in self.files))
        undo = self.propose("undo")
        self.assertEqual(self.approve(undo)[0], 200)
        self.assert_originals()

    def test_clear_all_tasks_preserves_later_rows(self):
        for path in self.files:
            self.assertEqual(self.approve(self.propose("add_task", title=path.name))[0], 200)
        preview = self.propose("clear_all_tasks")
        late = self.agent._task_mgr.add((ROOT_DIR / "desktop" / "README.md").name)
        self.assertEqual(self.approve(preview)[0], 200)
        self.assertEqual([task["id"] for task in self.agent._task_mgr.list_all()], [late["id"]])

    def test_dependency_validation_precedes_any_effect(self):
        target = self.root / self.files[0].name
        step = {"id": "copy", "depends_on": [], "tool": "copy_file",
                "params": {"src": str(self.files[0]), "dst": str(target)}}
        for dependencies in (["unknown"], ["copy", "copy"], ["later"]):
            second = {"id": "later", "depends_on": dependencies, "tool": "delete_file",
                      "params": {"path": str(self.files[1])}}
            code, result = self.request("POST", "/operations", {"steps": [step, second]})
            self.assertEqual(code, 200)
            self.assertFalse(result["pending_confirmation"])
            self.assertFalse(target.exists())
            self.assert_originals()
        second.update(depends_on=["copy"])
        _, preview = self.request("POST", "/operations", {"steps": [step, second]})
        self.assertTrue(preview["pending_confirmation"])
        self.assertEqual(self.approve(preview)[0], 200)
        self.assertEqual(target.read_bytes(), self.originals[self.files[0]])
        self.assertFalse(self.files[1].exists())

    def test_chat_cannot_approve_or_dispatch_json(self):
        preview = self.propose("delete_file", path=str(self.files[0]))
        code, _ = self.request("POST", "/query", {"input": "yes", **self.decision_fields(preview)})
        self.assertEqual(code, 400)
        response = self.query(json.dumps({"tool": "delete_file", "params": {"path": str(self.files[0])}}))
        self.assertFalse(response["pending_confirmation"])
        self.assertEqual(self.approve(preview)[0], 409)
        self.assert_originals()

    def test_stale_voice_submission_cannot_replace_preview(self):
        old = self.client.status()["generation"]
        preview = self.propose("delete_file", path=str(self.files[0]))
        code, _ = self.request("POST", "/query", {"input": self.files[0].name,
                                                  "expected_generation": old})
        self.assertEqual(code, 409)
        self.assertEqual(self.server.approval_id, preview["approval_id"])
        self.assert_originals()

    def test_wrong_preview_generation_cannot_approve(self):
        preview = self.propose("delete_file", path=str(self.files[0]))
        self.assertEqual(self.approve(preview, preview_generation=preview["generation"] + 1)[0], 409)
        self.assert_originals()
        self.assertEqual(self.approve(preview)[0], 200)


class DesktopPolicyStatic(unittest.TestCase):
    def test_voice_reply_ownership_checks_precede_transcript(self):
        # Source checks only. No WPF or Tk instance runs in this test.
        wpf = (ROOT_DIR / "desktop" / "Chat.cs").read_text(encoding="utf-8")
        self.assertIn("voiceTaskAtStart = activeRequest ?? approvalRequest;", wpf)
        self.assertIn("request_id=voiceTaskAtStart", wpf)
        event = wpf.split("async void VoiceEvent(", 1)[1].split("void StartVoice()", 1)[0]
        self.assertLess(event.index("revision != queryRevision"),
                        event.index("ShowTranscript("))
        self.assertLess(event.index('observed["generation"]'),
                        event.index("ShowTranscript("))
        self.assertLess(event.index("voice != voiceGeneration"),
                        event.index("ShowTranscript("))
        tk = (ROOT_DIR / "emberos" / "gui.py").read_text(encoding="utf-8")
        self.assertIn("self.voice_task_at_start = self.active_request or self.approval_request", tk)
        self.assertIn('target["generation"] == event["task_generation"]', tk)
