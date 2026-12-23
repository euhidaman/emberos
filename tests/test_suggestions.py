"""Real resource and headless idle checks for optional suggestions."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from emberos.config import ROOT_DIR
from emberos.memory import ConversationStore
from emberos.suggestion_idle import CpuLoad
from use_cases.notes import NotesManager


class SuggestionSourcePolicyTests(unittest.TestCase):
    def add_document(self, store, root, name):
        document = root / name
        shutil.copyfile(ROOT_DIR / name, document)
        content = document.read_text(encoding="utf-8")
        if isinstance(store, ConversationStore):
            ident = store.add(name, "user", content)
        else:
            ident = store.add(name, content)["id"]
        self.assertGreater(ident, 0)
        return ident, content

    def test_active_check_and_review_deny_expiry_during_writer(self):
        for store_type in (ConversationStore, NotesManager):
            with self.subTest(source=store_type.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                database = root / "ember.db"
                with closing(store_type(database)) as store:
                    store.set_consent(True)
                    store.set_retention(1)
                    expired_id, expired_content = self.add_document(store, root, "README.md")
                    live_id, live_content = self.add_document(store, root, "CONTRIBUTING.md")
                    _, binding, _ = store.suggestion_source(expired_id)
                    self.assertTrue(store.suggestion_current(expired_id, binding))
                    timeout = store._conn.execute("PRAGMA busy_timeout").fetchone()[0]
                    with closing(sqlite3.connect(database)) as writer:
                        with writer:
                            timestamp = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
                            writer.execute(f"UPDATE {store.source} SET timestamp=? WHERE id=?",
                                           (timestamp, expired_id))
                        current = store.binding()
                        self.assertNotEqual(binding, current)
                        writer.execute("BEGIN IMMEDIATE")
                        try:
                            start = time.monotonic()
                            self.assertFalse(store.suggestion_current(expired_id, binding))
                            # Expiry alone must fail even with the current revision.
                            self.assertFalse(store.suggestion_current(expired_id, current))
                            self.assertTrue(store.suggestion_current(live_id, current))
                            with self.assertRaisesRegex(ValueError, "expired"):
                                store.suggestion_source(expired_id, recheck=True)
                            live, live_binding, _ = store.suggestion_source(live_id, recheck=True)
                            self.assertEqual(live["content"], live_content)
                            self.assertEqual(live_binding, current)
                            self.assertLess(time.monotonic() - start, 1)
                            self.assertEqual(store._conn.execute("PRAGMA busy_timeout").fetchone()[0], timeout)
                            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                                store.prune()
                            self.assertEqual(writer.execute(f"SELECT COUNT(*) FROM {store.source}").fetchone()[0], 2)
                        finally:
                            writer.rollback()
                    self.assertEqual(store.prune(), 1)
                    self.assertFalse(store.status()["cleanup_pending"])
                    self.assertFalse(store.suggestion_current(expired_id, store.binding()))
                    self.assertEqual(store.page()["records"], [live])
                    self.assertTrue(store.enabled())
                    passage = next(line for line in expired_content.splitlines() if len(line) > 100)
                    for path in root.glob("ember.db*"):
                        self.assertNotIn(passage.encode("utf-8"), path.read_bytes())
                with closing(store_type(database)) as reopened:
                    self.assertEqual(reopened.page()["records"], [live])
                    self.assertTrue(reopened.enabled())

    def test_active_check_denies_source_while_local_transaction_holds_lock(self):
        for store_type in (ConversationStore, NotesManager):
            with self.subTest(source=store_type.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                with closing(store_type(root / "ember.db")) as store, ThreadPoolExecutor(max_workers=1) as pool:
                    store.set_consent(True)
                    ident, _ = self.add_document(store, root, "README.md")
                    record, binding, observation = store.suggestion_source(ident)
                    with store._transaction():
                        future = pool.submit(store.suggestion_current, ident, binding)
                        self.assertFalse(future.result(timeout=1))
                        future = pool.submit(store.suggestion_source, ident, recheck=True)
                        with self.assertRaisesRegex(ValueError, "unavailable"):
                            future.result(timeout=1)
                        self.assertFalse(store.suggestion_current(ident, binding))
                    self.assertTrue(store.suggestion_current(ident, binding))
                    self.assertEqual(store.suggestion_source(ident, recheck=True), (record, binding, observation))

    def test_active_check_denies_revoked_and_removed_source(self):
        for store_type in (ConversationStore, NotesManager):
            with self.subTest(source=store_type.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                database = root / "ember.db"
                with closing(store_type(database)) as store, closing(store_type(database)) as other:
                    store.set_consent(True)
                    ident, content = self.add_document(store, root, "README.md")
                    _, binding, _ = store.suggestion_source(ident)
                    other.set_consent(False)
                    revoked = store.binding()
                    with closing(sqlite3.connect(database)) as writer:
                        writer.execute("BEGIN IMMEDIATE")
                        try:
                            self.assertFalse(store.suggestion_current(ident, binding))
                            self.assertFalse(store.suggestion_current(ident, revoked))
                            with self.assertRaisesRegex(ValueError, "consent"):
                                store.suggestion_source(ident, recheck=True)
                        finally:
                            writer.rollback()
                    self.assertEqual(store.page()["records"][0]["content"], content)
                    other.set_consent(True)
                    self.assertFalse(store.suggestion_current(ident, binding))
                    _, binding, _ = store.suggestion_source(ident)
                    self.assertTrue(store.suggestion_current(ident, binding))
                    other.remove_all()
                    self.assertFalse(store.suggestion_current(ident, binding))
                    self.assertFalse(store.suggestion_current(ident, store.binding()))
                    self.assertEqual(store.page()["records"], [])
                    self.assertFalse(store.enabled())
                    self.assertFalse(store.status()["cleanup_pending"])

    def test_retention_recheck_compares_instants_across_utc_offsets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with closing(NotesManager(root / "ember.db")) as store:
                store.set_consent(True)
                store.set_retention(1)
                ident, _ = self.add_document(store, root, "CONTRIBUTING.md")
                expired = datetime.now(timezone.utc) - timedelta(days=1, hours=1)
                local = expired.astimezone(timezone(timedelta(hours=3))).isoformat()
                with store._transaction():
                    store._conn.execute("UPDATE notes SET timestamp=? WHERE id=?", (local, ident))
                self.assertFalse(store.suggestion_current(ident, store.binding()))
                with self.assertRaisesRegex(ValueError, "expired"):
                    store.suggestion_source(ident, recheck=True)

    def test_note_observation_rejects_expiry_inside_write_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with closing(NotesManager(root / "ember.db")) as store:
                store.set_consent(True)
                store.set_retention(1)
                ident, content = self.add_document(store, root, "README.md")
                self.assertEqual(store.observe_update(ident)[0]["content"], content)
                with store._transaction():
                    timestamp = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
                    store._conn.execute("UPDATE notes SET timestamp=? WHERE id=?", (timestamp, ident))
                    with self.assertRaisesRegex(ValueError, "expired"):
                        store._observed(ident)
                    self.assertEqual(store._get(ident)["content"], content)
                self.assertEqual(store.prune(), 1)
                self.assertEqual(store.page()["records"], [])


class NativeIdlePolicyTests(unittest.TestCase):
    def test_cpu_load_uses_real_permitted_processors(self):
        sample = CpuLoad()
        first = sample.percent()
        second = sample.percent()
        self.assertGreaterEqual(first, 0)
        self.assertLessEqual(first, 100)
        self.assertGreaterEqual(second, 0)
        self.assertLessEqual(second, 100)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Headless Linux check")
    def test_headless_idle_policy_denies_background_work(self):
        env = os.environ.copy()
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "XDG_SESSION_ID"):
            env.pop(name, None)
        code = ("import json; from emberos.suggestion_idle import idle_seconds, idle_reason, CpuLoad; "
                "print(json.dumps([idle_seconds(), idle_reason(cpu_load=CpuLoad())]))")
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT_DIR, env=env,
                                text=True, capture_output=True, check=True, timeout=10)
        elapsed, reason = json.loads(result.stdout)
        self.assertIsNone(elapsed)
        self.assertIn("Native idle state is unavailable", reason)
