"""Real SQLite, loopback and CLI checks with disposable project records."""

import json
import logging
import logging.handlers
import os
import sqlite3
import shutil
import subprocess
import sys
from contextlib import closing
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config, ROOT_DIR
from emberos.local_access import api_get, api_post, authorization_headers
from emberos.memory import ConversationStore, MemoryArtifacts
from emberos.request_control import AgentServer
from emberos.service import AgentAPIHandler
from use_cases.notes import NotesManager
from use_cases.tasks import TaskManager


class MemoryServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.config = Config(
            memory_db_path=str(self.root / "data" / "ember.db"),
            vector_store_path=str(self.root / "data" / "vectors"),
            model_path=str(self.root / "absent.gguf"),
            model_pack_dir=str(self.root / "packs"))
        self.database = self.config.abs_memory_db_path
        previous = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root / "journal"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", previous)
        old_runtime = os.environ.get("EMBEROS_RUNTIME_DIR")
        os.environ["EMBEROS_RUNTIME_DIR"] = str(self.root / "runtime")
        self.addCleanup(self.restore_runtime, old_runtime)
        self.agent = EmberAgent(self.config)
        self.addCleanup(self.agent.stop)
        # Use the same artifact implementation with an isolated installation root.
        self.agent.memory_artifacts = MemoryArtifacts(self.config, self.root)
        self.server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, self.agent)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stop_for_shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
        self.guide = (ROOT_DIR / "USER_GUIDE.md").read_text(encoding="utf-8")

    @staticmethod
    def restore_runtime(value):
        if value is None:
            os.environ.pop("EMBEROS_RUNTIME_DIR", None)
        else:
            os.environ["EMBEROS_RUNTIME_DIR"] = value

    def post(self, path, **data):
        response = api_post(self.base + path, json=data, timeout=10)
        return response.status_code, response.json()

    def memory(self, action, status=200, **fields):
        code, data = self.post("/memory", action=action, **fields)
        self.assertEqual(code, status, data.get("error"))
        return data.get("memory", data)

    def consent(self, source, enabled=True):
        return self.memory("consent", source=source, enabled=enabled)

    def query(self, content, **fields):
        code, data = self.post("/query", input=content, **fields)
        self.assertEqual(code, 200)
        self.assertIn("unavailable", data["response"])
        return data

    def operation(self, tool, **params):
        code, data = self.post("/operations", steps=[
            {"id": "1", "depends_on": [], "tool": tool, "params": params}])
        self.assertEqual(code, 200)
        return data

    def approve(self, preview):
        return self.post("/approval", decision="approve", approval_id=preview["approval_id"],
                         preview_request_id=preview["request_id"], preview_generation=preview["generation"])

    def page(self, source, after=0, revision=None, limit=50):
        return self.memory("inspect", source=source, after=after, limit=limit, revision=revision)

    def test_default_denial_and_persistent_opt_in(self):
        status = self.memory("status")
        self.assertFalse(status["clipboard_history"])
        self.assertFalse(status["automatic_suggestions"])
        self.assertTrue(all(not source["enabled"] for source in status["sources"]))
        self.query(self.readme)
        self.assertEqual(self.page("conversations")["records"], [])
        self.assertTrue(self.agent.conv_store.get_recent(self.agent.session_id))
        denied = self.operation("note_save", title="README.md", content=self.readme, tags=[])
        self.assertFalse(denied["pending_confirmation"])
        self.assertEqual(self.agent.notes_mgr.count(), 0)
        self.consent("conversations")
        self.query(self.readme)
        records = self.memory("search", source="conversations", query="EmberOS", limit=10)["records"]
        self.assertTrue(any(row["source"] == "conversations" and row["content"] == self.readme for row in records))
        self.assertTrue(all(row["id"] > 0 and row["session_id"] for row in records))
        # Reopen the actual database through a separate connection.
        reopened = ConversationStore(self.database)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.enabled())
        self.assertTrue(any(row["content"] == self.readme for row in reopened.search("EmberOS")))
        self.consent("conversations", False)
        self.memory("search", status=409, source="conversations", query="EmberOS", limit=10)
        self.assertTrue(self.page("conversations")["records"])
        self.assertIsNone(self.agent.bitnet._proc)

    def test_source_search_and_note_approval_do_not_copy_note_to_history(self):
        self.consent("conversations")
        self.consent("notes")
        preview = self.operation("note_save", title="README.md", content=self.readme, tags=["EmberOS"])
        self.assertTrue(preview["pending_confirmation"])
        code, result = self.approve(preview)
        self.assertEqual(code, 200)
        self.assertIn("README.md", result["response"])
        records = self.memory("search", source="notes", query="README.md", limit=5)["records"]
        note, = records
        self.assertEqual(note["content"], self.readme)
        self.assertEqual(note["source"], "notes")
        read = self.operation("note_query", query="EmberOS")
        self.assertTrue(read["pending_confirmation"])
        self.assertIn("README.md", self.approve(read)[1]["response"])
        self.assertEqual(self.page("conversations")["records"], [])
        self.assertEqual(self.memory("search", source="notes", query="EmberOS", limit=5)["records"][0]["id"], note["id"])
        self.assertIsNone(self.agent.bitnet._proc)

    def test_consent_change_invalidates_exact_approval(self):
        self.consent("notes")
        preview = self.operation("note_save", title="README.md", content=self.readme, tags=[])
        self.assertTrue(preview["pending_confirmation"])
        self.consent("notes", False)
        self.assertEqual(self.approve(preview)[0], 409)
        self.assertEqual(self.agent.notes_mgr.count(), 0)

    def test_sensitive_record_and_derived_context_stay_in_ram(self):
        self.consent("conversations")
        self.consent("notes")
        token = authorization_headers(self.server.server_port)["Authorization"]
        # This is the live credential of the disposable loopback service.
        self.query(token)
        self.query(self.readme)
        self.assertEqual(self.page("conversations")["records"], [])
        self.assertTrue(self.agent.conv_store.get_recent(self.agent.session_id))
        result = self.operation("note_save", title="README.md", content=token, tags=[])
        self.assertFalse(result["pending_confirmation"])
        self.assertEqual(self.agent.notes_mgr.count(), 0)
        for path in self.database.parent.glob("ember.db*"):
            self.assertFalse(token.split()[1].encode() in path.read_bytes())
        self.assertIsNone(self.agent.bitnet._proc)

    def test_note_replacement_rechecks_live_source_and_consumes_review(self):
        self.consent("notes")
        note = self.agent.notes_mgr.add("README.md", self.readme)
        draft = self.memory("note-preview", note_id=note["id"], title="USER_GUIDE.md",
                            content=self.guide, tags=["EmberOS"])
        self.assertEqual(draft["before"]["content"], self.readme)
        self.assertEqual(self.agent.notes_mgr.get_by_id(note["id"])["content"], self.readme)
        # Another real SQLite connection changes the source after the preview.
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE notes SET title=? WHERE id=?",
                               ("USER_GUIDE.md", note["id"]))
        self.memory("note-apply", status=409, update_id=draft["update_id"], confirmed=True)
        self.assertEqual(self.agent.notes_mgr.get_by_id(note["id"])["title"], "USER_GUIDE.md")
        self.assertEqual(self.agent.notes_mgr.get_by_id(note["id"])["content"], self.readme)
        fresh = self.memory("note-preview", note_id=note["id"], title="USER_GUIDE.md",
                            content=self.guide, tags=["EmberOS"])
        self.memory("note-apply", status=409, update_id=draft["update_id"], confirmed=True)
        self.memory("note-apply", status=400, update_id=fresh["update_id"], confirmed=False)
        updated = self.memory("note-apply", update_id=fresh["update_id"], confirmed=True)["record"]
        self.assertEqual(updated["content"], self.guide)
        self.memory("note-apply", status=409, update_id=fresh["update_id"], confirmed=True)
        self.assertEqual(self.agent.notes_mgr.count(), 1)
        self.assertTrue(self.memory("search", source="notes", query="USER_GUIDE.md", limit=5)["records"])

    def test_typed_note_replacement_binds_current_record(self):
        self.consent("notes")
        note = self.agent.notes_mgr.add("README.md", self.readme)
        params = {"note_id": note["id"], "title": "USER_GUIDE.md", "content": self.guide, "tags": []}
        preview = self.operation("note_update", **params)
        self.assertTrue(preview["pending_confirmation"])
        self.assertIn("Current note", preview["response"])
        self.assertEqual(self.agent.notes_mgr.get_by_id(note["id"])["content"], self.readme)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE notes SET tags=? WHERE id=?", ("EmberOS", note["id"]))
        code, result = self.approve(preview)
        self.assertEqual(code, 200)
        self.assertIn("changed", result["response"])
        self.assertEqual(self.agent.notes_mgr.get_by_id(note["id"])["content"], self.readme)
        fresh = self.operation("note_update", **params)
        self.assertEqual(self.approve(fresh)[0], 200)
        self.assertEqual(self.agent.notes_mgr.get_by_id(note["id"])["content"], self.guide)
        self.assertEqual(self.approve(fresh)[0], 409)
        self.assertEqual(self.agent.notes_mgr.count(), 1)


    def test_retention_export_cursor_and_complete_removal(self):
        self.consent("notes")
        first = self.agent.notes_mgr.add("README.md", self.readme)
        second = self.agent.notes_mgr.add("USER_GUIDE.md", self.guide)
        page = self.page("notes", limit=1)
        self.assertEqual(page["next"], first["id"])
        following = self.page("notes", after=page["next"], revision=page["revision"], limit=1)
        self.assertEqual(following["records"][0]["id"], second["id"])
        # Age one actual record across the retention boundary in the test database.
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE notes SET timestamp=? WHERE id=?",
                               ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(), first["id"]))
        self.memory("inspect", status=409, source="notes", after=page["next"], limit=1,
                    revision=page["revision"])
        self.memory("retention", source="notes", days=1, confirmed=True)
        self.assertEqual([row["id"] for row in self.page("notes")["records"]], [second["id"]])
        self.memory("search", status=409, source="notes", query="EmberOS", limit=51)
        # The existing task table must survive memory removal.
        tasks = TaskManager(str(self.database))
        self.addCleanup(tasks.close)
        task = tasks.add("README.md")
        self.memory("remove", status=400, source="all", confirmed=False)
        self.memory("remove", source="all", confirmed=True)
        self.assertEqual(self.page("notes")["records"], [])
        self.assertEqual(self.page("conversations")["records"], [])
        self.assertEqual(tasks.list_all()[0]["id"], task["id"])
        self.assertFalse(self.agent.conv_store.get_recent(None))
        with sqlite3.connect(self.database) as db:
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            self.assertFalse(any("_fts" in name for name, in tables))
        # Check the actual stored bytes for a long unique passage from the removed guide.
        passage = next(line for line in self.guide.splitlines() if len(line) > 100)
        for path in self.database.parent.glob("ember.db*"):
            self.assertFalse(passage.encode() in path.read_bytes())

    def test_legacy_cleanup_pending_after_unrecognized_directory(self):
        self.consent("notes")
        self.agent.notes_mgr.add("README.md", self.readme)
        vector = self.config.abs_vector_store_path
        vector.mkdir(parents=True)
        document = vector / "README.md"
        document.write_text(self.readme, encoding="utf-8")
        result = self.memory("remove", status=409, source="all", confirmed=True)
        self.assertTrue(result["legacy_cleanup_pending"])
        self.assertEqual(self.agent.notes_mgr.count(), 0)
        self.assertEqual(document.read_text(encoding="utf-8"), self.readme)
        self.assertTrue(self.agent.conv_store.legacy_cleanup_pending())
        # The user resolves the ambiguous path. The authorized cleanup can finish.
        document.unlink()
        vector.rmdir()
        self.assertFalse(self.memory("status")["legacy_cleanup_pending"])
        self.assertFalse(self.agent.conv_store.legacy_cleanup_pending())

    def test_source_removal_preserves_other_consent_and_records(self):
        self.consent("conversations")
        self.query(self.readme)
        self.consent("notes")
        self.agent.notes_mgr.add("USER_GUIDE.md", self.guide)
        self.memory("remove", source="notes", confirmed=True)
        self.assertEqual(self.page("notes")["records"], [])
        self.assertFalse(self.agent.notes_mgr.enabled())
        self.assertTrue(self.agent.conv_store.enabled())
        self.assertTrue(any(row["content"] == self.readme for row in self.page("conversations")["records"]))
        self.assertTrue(self.memory("search", source="conversations", query="EmberOS", limit=5)["records"])


    def test_retention_applies_on_the_next_search(self):
        self.consent("notes")
        self.memory("retention", source="notes", days=1, confirmed=True)
        note = self.agent.notes_mgr.add("README.md", self.readme)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE notes SET timestamp=? WHERE id=?",
                       ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(), note["id"]))
        self.assertEqual(self.memory("search", source="notes", query="EmberOS", limit=10)["records"], [])
        status = self.memory("status")["sources"][1]
        self.assertEqual(status["records"], 0)
        self.assertEqual(status["searchable_records"], 0)
        self.assertFalse(status["cleanup_pending"])


    def test_memory_controls_respect_active_tasks_and_reviews(self):
        self.consent("notes")
        preview = self.operation("note_save", title="README.md", content=self.readme, tags=[])
        self.assertTrue(preview["pending_confirmation"])
        self.memory("status", status=409)
        self.assertEqual(self.approve(preview)[0], 200)
        job = self.server.start_job()
        self.assertIsNotNone(job)
        try:
            self.memory("consent", status=409, source="notes", enabled=False)
            self.assertTrue(self.agent.notes_mgr.enabled())
            code, result = self.post("/control", action="interrupt", request_id=job.ident,
                                     generation=job.generation)
            self.assertEqual(code, 200)
            self.assertTrue(job.cancelled.is_set())
        finally:
            self.server.finish_job(job, 200, {})
        self.assertEqual(self.memory("status")["sources"][1]["records"], 1)

    def test_cli_export_and_note_review_use_real_loopback_service(self):
        self.consent("notes")
        note = self.agent.notes_mgr.add("README.md", self.readme)
        client = self.root / "client"
        client.mkdir()
        for name in ("emberos", "use_cases"):
            shutil.copytree(ROOT_DIR / name, client / name, ignore=shutil.ignore_patterns("__pycache__"))
        (client / "config").mkdir()
        defaults = json.loads((ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8"))
        defaults["agent_api_port"] = self.server.server_port
        (client / "config" / "default.json").write_text(json.dumps(defaults), encoding="utf-8")

        def cli(*args, input=None):
            return subprocess.run([sys.executable, "-B", "-m", "emberos.cli", "memory", *args],
                                  cwd=client, input=input, capture_output=True, text=True, timeout=20)

        status = cli("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertTrue(json.loads(status.stdout)["sources"][1]["enabled"])
        destination = self.root / "export.jsonl"
        exported = cli("export", "notes", str(destination))
        self.assertEqual(exported.returncode, 0, exported.stderr)
        record = json.loads(destination.read_text(encoding="utf-8"))
        self.assertEqual(record["content"], self.readme)
        self.assertEqual(record["id"], note["id"])
        original = destination.read_bytes()
        self.assertNotEqual(cli("export", "notes", str(destination)).returncode, 0)
        self.assertEqual(destination.read_bytes(), original)
        review = cli("note-preview", str(note["id"]),
                     input=json.dumps({"title": "USER_GUIDE.md", "content": self.guide, "tags": []}))
        self.assertEqual(review.returncode, 0, review.stderr)
        stale = json.loads(review.stdout)["update_id"]
        replacement = self.root / "replacement.json"
        replacement.write_text(json.dumps({"title": "USER_GUIDE.md", "content": self.guide, "tags": []}),
                               encoding="utf-8")
        file_review = cli("note-preview", str(note["id"]), "--file", str(replacement))
        self.assertEqual(file_review.returncode, 0, file_review.stderr)
        token = json.loads(file_review.stdout)["update_id"]
        self.assertNotEqual(cli("note-apply", stale, "--yes").returncode, 0)
        self.assertNotEqual(cli("note-apply", token).returncode, 0)
        applied = cli("note-apply", token, "--yes")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(self.agent.notes_mgr.get_by_id(note["id"])["content"], self.guide)


    def test_exact_memory_schema_rejects_oversize_actual_text(self):
        from emberos.interpreter import validate_steps
        from emberos.policy import PolicyError
        self.consent("notes")
        offered = {tool["name"]: tool for tool in self.agent.tools.list_tools()}
        self.assertGreater(len(self.readme), offered["note_query"]["parameters"]["query"]["maxLength"])
        steps = [{"id": "1", "depends_on": [], "tool": "note_query",
                  "params": {"query": self.readme}}]
        with self.assertRaises(PolicyError):
            validate_steps(steps, offered)
        self.assertFalse(self.operation("note_query", query=self.readme)["pending_confirmation"])
        document = (ROOT_DIR / "docs/history/desktop-milestones.md").read_text(encoding="utf-8")
        self.assertGreater(len(document), offered["note_save"]["parameters"]["content"]["maxLength"])
        with self.assertRaises(ValueError):
            self.agent.notes_mgr.add("desktop-milestones.md", document)
        self.assertEqual(self.agent.notes_mgr.count(), 0)


    def test_memory_controls_are_not_language_or_file_operations(self):
        import requests
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(self.base + "/memory", json={"action": "status"}, timeout=3)
            self.assertEqual(response.status_code, 403)
        denied = self.operation("write_file", path=str(self.database), content=self.readme)
        self.assertFalse(denied["pending_confirmation"])
        result = self.operation("read_file", path=str(self.database))
        self.assertFalse(result["pending_confirmation"])
        from emberos.policy import PolicyError
        with self.assertRaises(PolicyError):
            self.agent.tools.get_tool("note_save").func("README.md", self.readme, [])
        capabilities = api_get(self.base + "/capabilities", timeout=5).json()
        self.assertNotIn("memory_remove", json.dumps(capabilities))
        self.assertNotIn("conversation_search", json.dumps(capabilities))
        self.consent("conversations")
        self.query(self.readme)
        preview = self.operation("conversation_search", query="EmberOS")
        self.assertTrue(preview["pending_confirmation"])
        self.assertIn("session_id", self.approve(preview)[1]["response"])


class MemoryStorageTests(unittest.TestCase):
    def test_legacy_history_is_retained_until_consent_or_explicit_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory).resolve() / "ember.db"
            readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
            with sqlite3.connect(database) as db:
                db.execute("""CREATE TABLE conversations(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
                    tool_calls TEXT, context_snapshot TEXT, is_summary INTEGER DEFAULT 0)""")
                db.execute("INSERT INTO conversations(session_id,timestamp,role,content) VALUES (?,?,?,?)",
                           (uuid4().hex, datetime.now(timezone.utc).isoformat(), "user", readme))
            store = ConversationStore(database)
            try:
                self.assertFalse(store.enabled())
                self.assertEqual(store.page()["records"][0]["content"], readme)
                with self.assertRaises(ValueError):
                    store.search("EmberOS")
                store.set_consent(True)
                self.assertEqual(store.search("EmberOS")[0]["content"], readme)
                store.remove_all()
                self.assertEqual(store.page()["records"], [])
            finally:
                store.close()

    def test_large_legacy_note_exports_without_truncation(self):
        from emberos.memory import export_memory_pages
        document = (ROOT_DIR / "docs/history/desktop-milestones.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            database = root / "ember.db"
            with sqlite3.connect(database) as db:
                db.execute("""CREATE TABLE notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                    content TEXT NOT NULL, timestamp TEXT NOT NULL, tags TEXT DEFAULT '')""")
                db.execute("INSERT INTO notes(title,content,timestamp) VALUES (?,?,?)",
                           ("desktop-milestones.md", document, datetime.now(timezone.utc).isoformat()))
            store = NotesManager(database)
            try:
                self.assertFalse(store.enabled())
                destination = root / "notes.jsonl"
                count = export_memory_pages(lambda after, revision: store.page(after, revision=revision), destination)
                self.assertEqual(count, 1)
                self.assertEqual(json.loads(destination.read_text())["content"], document)
            finally:
                store.close()


    def test_page_cleanup_resumes_after_real_sqlite_reader_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory).resolve() / "ember.db"
            readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
            store = ConversationStore(database)
            try:
                store.set_consent(True)
                store.add(uuid4().hex, "user", readme)
                with closing(sqlite3.connect(database)) as reader:
                    reader.execute("BEGIN")
                    self.assertEqual(reader.execute("SELECT COUNT(*) FROM conversations").fetchone()[0], 1)
                    with self.assertRaisesRegex(ValueError, "cleanup is pending"):
                        store.remove_all()
                    self.assertTrue(store._cleanup_state())
                    # The reader retains its old SQLite snapshot until it closes.
                    self.assertEqual(reader.execute("SELECT COUNT(*) FROM conversations").fetchone()[0], 1)
                store.close()
                store = ConversationStore(database)
                self.assertFalse(store.status()["cleanup_pending"])
                self.assertEqual(store.page()["records"], [])
                for path in database.parent.glob("ember.db*"):
                    passage = next(line for line in readme.splitlines() if len(line) > 100)
                    self.assertFalse(passage.encode() in path.read_bytes())
            finally:
                store.close()


    def test_legacy_cli_and_log_removal_preserves_unrecognized_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            config = Config(memory_db_path=str(root / "data" / "ember.db"),
                            vector_store_path=str(root / "data" / "vectors"))
            artifacts = MemoryArtifacts(config, root)
            readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
            artifacts.history_path.parent.mkdir(parents=True)
            # The purge does not depend on the legacy line editor's format.
            artifacts.history_path.write_text(readme, encoding="utf-8")
            log = root / "logs" / "emberos.log"
            log.parent.mkdir()
            handler = logging.handlers.RotatingFileHandler(log, maxBytes=4096, backupCount=3, encoding="utf-8")
            logger = logging.getLogger("emberos.memory.test")
            logging.getLogger().addHandler(handler)
            record = logger.makeRecord(logger.name, logging.INFO, __file__, 1, readme, (), None)
            handler.emit(record)
            guide = (ROOT_DIR / "USER_GUIDE.md").read_text(encoding="utf-8")
            handler.emit(logger.makeRecord(logger.name, logging.INFO, __file__, 1, guide, (), None))
            rotated = log.with_name(log.name + ".1")
            try:
                self.assertGreater(artifacts.history_path.stat().st_size, 0)
                self.assertGreater(log.stat().st_size, 0)
                self.assertGreater(rotated.stat().st_size, 0)
                config.abs_vector_store_path.mkdir()
                document = config.abs_vector_store_path / "README.md"
                document.write_text(readme, encoding="utf-8")
                with self.assertRaises(ValueError):
                    artifacts.remove()
                self.assertEqual(document.read_text(encoding="utf-8"), readme)
                document.unlink()
                config.abs_vector_store_path.rmdir()
                artifacts.remove()
                self.assertEqual(artifacts.history_path.stat().st_size, 0)
                self.assertEqual(log.stat().st_size, 0)
                self.assertEqual(rotated.stat().st_size, 0)
            finally:
                logging.getLogger().removeHandler(handler)
                handler.close()


if __name__ == "__main__":
    unittest.main()
