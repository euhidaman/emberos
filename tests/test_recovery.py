"""File recovery evidence from project copies and real process exits."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from emberos import snapshot
from emberos.config import ROOT_DIR
from use_cases import file_ops


# Stop a real child process at a durable journal boundary. The trace observes
# actual method calls and file state; it does not substitute a file operation.
_CRASH = """
import os
from pathlib import Path
import shutil
import sys
from emberos import snapshot

root, source, target, action, boundary = sys.argv[1:]
snapshot.BACKUP_DIR = Path(root)
source, target = Path(source), Path(target)
manager = snapshot.SnapshotManager()

def trace(frame, event, arg):
    if frame.f_code is snapshot.SnapshotManager._save.__code__:
        state = frame.f_locals["meta"]["state"]
        if boundary == "prepared" and event == "return" and state == "prepared":
            os._exit(79)
        if boundary == "hold" and event == "return" and state == "prepared":
            (Path(root) / "ready").touch()
            sys.stdin.read(1)
        if (boundary == "created_parent" and event == "call" and state == "prepared"
                and frame.f_locals["meta"].get("created_dir_id")):
            os._exit(79)
        if boundary == "committed" and event == "call" and state == "committed":
            os._exit(79)
        if boundary == "undone" and event == "call" and state == "undone":
            os._exit(79)
    if frame.f_code is snapshot.move_exclusive.__code__ and event == "call":
        origin = Path(frame.f_locals["source"])
        destination = Path(frame.f_locals["target"])
        if boundary == "publish" and destination == target and origin.name.startswith("output"):
            os._exit(79)
        if boundary == "restore" and destination == target and origin.name == "previous":
            os._exit(79)
    return trace

sys.settrace(trace)
if action == "write":
    manager.write_output(target, "copy_file", lambda path: shutil.copy2(source, path))
elif action == "delete":
    manager.write_output(target, "delete", None)
elif action == "move":
    manager.move(source, target, "move")
elif action == "legacy_link":
    # The earlier move protocol linked before it removed the source.
    manager.snapshot_file(source, "move", target)
    os.link(source, target)
    os._exit(79)
elif action == "organize":
    manager.move(source, target, "organize", create_parent=True)
elif action == "undo":
    manager.rollback_last_batch()
sys.exit(0)
"""


class Recovery(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        previous = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root / "journal"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", previous)
        self.manager = snapshot.SnapshotManager()
        self.source = self.root / "README.md"
        self.target = self.root / "config.py"
        shutil.copy2(ROOT_DIR / "README.md", self.source)
        shutil.copy2(ROOT_DIR / "emberos" / "config.py", self.target)
        self.original = self.target.read_bytes()
        self.output = self.source.read_bytes()

    def copy(self, target=None, **kwargs):
        return file_ops.copy_file(str(self.source), str(target or self.target),
                                  self.manager, **kwargs)

    def crash(self, action, boundary, target=None):
        result = subprocess.run(
            [sys.executable, "-B", "-c", _CRASH, str(snapshot.BACKUP_DIR),
             str(self.source), str(target or self.target), action, boundary],
            cwd=ROOT_DIR, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 79, result.stderr.decode(errors="replace"))
        self.manager = snapshot.SnapshotManager()

    def restore(self):
        return self.manager.rollback_last_batch()

    def assert_originals(self):
        self.assertEqual(self.source.read_bytes(), self.output)
        self.assertEqual(self.target.read_bytes(), self.original)

    def test_overwrite_restore_original_identity_and_bytes(self):
        original = self.target.stat()
        self.copy()
        self.assertEqual(self.target.read_bytes(), self.output)
        action, = self.manager.peek_last_batch()
        self.assertEqual(action["state"], "committed")
        self.assertEqual((snapshot.BACKUP_DIR / action["id"] / "original").read_bytes(), self.original)
        self.assertIn("Restored", self.restore())
        self.assert_originals()
        self.assertTrue(os.path.samestat(original, self.target.stat()))
        self.assertFalse(self.manager.available())

    def test_new_copy_undo_keeps_source_and_existing_parent(self):
        destination = self.root / "new" / self.source.name
        job = self.manager.new_job()
        self.copy(destination, job_id=job)
        self.assertEqual(destination.read_bytes(), self.output)
        self.assertEqual(len(self.manager.batch(job)), 2)
        self.assertIn("Removed output", self.restore())
        self.assertFalse(destination.parent.exists())
        self.assert_originals()

    def test_overwritten_output_edit_blocks_undo(self):
        self.copy()
        with self.target.open("ab") as stream:
            stream.write(self.original)
        edited = self.target.read_bytes()
        result = self.restore()
        self.assertIn("Conflict", result)
        self.assertEqual(self.target.read_bytes(), edited)
        entry, = self.manager.peek_last_batch()
        self.assertEqual((self.manager._stage(entry) / "previous").read_bytes(), self.original)

    def test_same_bytes_at_new_identity_block_undo(self):
        destination = self.root / "copy.md"
        self.copy(destination)
        saved = self.root / "saved.md"
        destination.rename(saved)
        shutil.copy2(saved, destination)
        self.assertIn("Conflict", self.restore())
        self.assertEqual(destination.read_bytes(), self.output)
        self.assertEqual(saved.read_bytes(), self.output)

    def test_backup_edit_blocks_undo(self):
        self.copy()
        entry, = self.manager.peek_last_batch()
        backup = snapshot.BACKUP_DIR / entry["id"] / "original"
        shutil.copy2(self.source, backup)
        self.assertIn("Backup changed", self.restore())
        self.assertEqual(self.target.read_bytes(), self.output)
        self.assertEqual((self.manager._stage(entry) / "previous").read_bytes(), self.original)

    def test_crash_before_publish_preserves_original_and_review(self):
        self.crash("write", "publish")
        self.assertFalse(self.target.exists())
        entry, = self.manager.peek_last_batch()
        self.assertEqual(entry["state"], "uncertain")
        self.assertEqual((self.manager._stage(entry) / "previous").read_bytes(), self.original)
        with self.assertRaisesRegex(ValueError, "uncertain"):
            self.copy()
        self.assertIn("Restored", self.restore())
        self.assert_originals()

    def test_crash_after_prepared_before_effect(self):
        self.crash("write", "prepared")
        self.assert_originals()
        self.assertFalse(self.manager.peek_last_batch())
        entry, = self.manager.list_snapshots()
        self.assertEqual(entry["state"], "aborted")

    def test_crash_after_publication_before_commit(self):
        self.crash("write", "committed")
        self.assertEqual(self.target.read_bytes(), self.output)
        entry, = self.manager.peek_last_batch()
        self.assertEqual(entry["state"], "committed")
        self.assertIn("Restored", self.restore())
        self.assert_originals()

    def test_crash_after_delete_before_commit(self):
        self.crash("delete", "committed")
        self.assertFalse(self.target.exists())
        entry, = self.manager.peek_last_batch()
        self.assertEqual(entry["state"], "committed")
        self.assertIn("Restored", self.restore())
        self.assert_originals()

    def test_crash_during_undo_restores_only_on_new_request(self):
        self.copy()
        self.crash("undo", "restore")
        self.assertFalse(self.target.exists())
        entry, = self.manager.peek_last_batch()
        self.assertEqual(entry["state"], "uncertain")
        self.assertIn("Restored", self.restore())
        self.assert_originals()

    def test_crash_after_undo_does_not_repeat_effect(self):
        self.copy()
        self.crash("undo", "undone")
        self.assert_originals()
        self.assertFalse(self.manager.peek_last_batch())
        entry, = self.manager.list_snapshots()
        self.assertEqual(entry["state"], "undone")

    def test_partial_move_link_requires_review(self):
        if os.name != "nt":
            target = self.root / "moved.md"
            self.crash("legacy_link", "move_link", target)
            self.assertTrue(os.path.samestat(self.source.stat(), target.stat()))
            entry, = self.manager.peek_last_batch()
            self.assertEqual(entry["state"], "uncertain")
            self.assertIn("Review required", self.restore())
            self.assertEqual(self.source.read_bytes(), self.output)
            self.assertEqual(target.read_bytes(), self.output)
        else:
            # Windows publishes with a native exclusive rename.
            target = self.root / "moved.md"
            self.crash("move", "committed", target)
            self.assertIn("Restored", self.restore())
            self.assert_originals()

    def test_atomic_move_crash_after_effect_before_commit(self):
        destination = self.root / "moved.md"
        self.crash("move", "committed", destination)
        self.assertFalse(self.source.exists())
        self.assertEqual(destination.read_bytes(), self.output)
        entry, = self.manager.peek_last_batch()
        self.assertEqual(entry["state"], "committed")
        self.assertIn("Restored", self.restore())
        self.assert_originals()

    def test_native_exclusive_rename_preserves_both_occupied_paths(self):
        with self.assertRaises(FileExistsError):
            snapshot.move_exclusive(self.source, self.target)
        self.assert_originals()

    def test_late_same_name_neighbor_survives_partial_recovery(self):
        self.crash("write", "publish")
        shutil.copy2(ROOT_DIR / "desktop" / "README.md", self.target)
        neighbor = self.target.read_bytes()
        self.assertIn("Review required", self.restore())
        self.assertEqual(self.target.read_bytes(), neighbor)
        entry, = self.manager.peek_last_batch()
        self.assertEqual((self.manager._stage(entry) / "previous").read_bytes(), self.original)

    def test_capacity_refuses_backup_before_effect_and_keeps_legacy(self):
        legacy = snapshot.BACKUP_DIR / "legacy"
        legacy.mkdir()
        shutil.copy2(self.source, legacy / self.source.name)
        self.manager = snapshot.SnapshotManager(len(self.output) + len(self.original) - 1)
        with self.assertRaisesRegex(ValueError, "storage limit"):
            self.copy()
        self.assert_originals()
        self.assertEqual((legacy / self.source.name).read_bytes(), self.output)
        self.assertFalse(self.manager.available())

    def test_capacity_failure_after_real_stage_write(self):
        self.manager = snapshot.SnapshotManager(2 * len(self.original))
        # Unknown output length at admission. The writer creates a real file.
        with self.assertRaisesRegex(ValueError, "storage limit"):
            self.manager.write_output(self.target, "copy_file", lambda path: shutil.copy2(self.source, path))
        self.assert_originals()
        self.assertFalse(self.manager.available())
        entry, = self.manager.list_snapshots()
        self.assertEqual(entry["state"], "aborted")
        self.assertFalse(self.manager._stage(entry).exists())

    def test_cancel_after_staging_before_effect(self):
        stop = threading.Event()
        def writer(path):
            shutil.copy2(self.source, path)
            stop.set()
        with self.assertRaises(InterruptedError):
            self.manager.write_output(self.target, "copy_file", writer, cancelled=stop.is_set)
        self.assert_originals()
        self.assertFalse(self.manager.available())

    def test_job_order_restores_previous_output_identity(self):
        self.copy()
        first, = self.manager.peek_last_batch()
        self.manager.write_output(self.target, "copy_file",
                                  lambda path: shutil.copy2(ROOT_DIR / "desktop" / "README.md", path))
        self.assertIn("Restored", self.restore())
        self.assertEqual(self.target.read_bytes(), self.output)
        self.assertIn("Restored", self.manager.rollback_by_id(first["id"]))
        self.assert_originals()

    def test_directory_copy_preserves_empty_directory_and_neighbor(self):
        source = self.root / "source"
        source.mkdir()
        (source / "empty").mkdir()
        shutil.copy2(self.source, source / self.source.name)
        shutil.copy2(self.target, source / self.target.name)
        target = self.root / "tree"
        file_ops.copy_file(str(source), str(target), self.manager)
        self.assertEqual((target / self.source.name).read_bytes(), self.output)
        self.assertTrue((target / "empty").is_dir())
        self.assertEqual(target.stat().st_mtime_ns, source.stat().st_mtime_ns)
        neighbor = target / "extra.md"
        shutil.copy2(ROOT_DIR / "desktop" / "README.md", neighbor)
        result = self.restore()
        self.assertIn("Conflict", result)
        self.assertEqual(list(target.iterdir()), [neighbor])
        self.assertEqual(neighbor.read_bytes(), (ROOT_DIR / "desktop" / "README.md").read_bytes())
        self.assertEqual((source / self.target.name).read_bytes(), self.original)

    def test_crash_after_organization_folder_creation_preserves_unknown_folder(self):
        destination = self.root / "Documents" / self.source.name
        self.crash("organize", "created_parent", destination)
        self.assertTrue(destination.parent.is_dir())
        self.assertFalse(destination.exists())
        self.assert_originals()
        entry, = self.manager.peek_last_batch()
        self.assertEqual(entry["state"], "uncertain")
        self.assertIn("Review required", self.restore())
        self.assertTrue(destination.parent.is_dir())
        self.assert_originals()

    def test_organize_capacity_failure_preserves_folder_and_original(self):
        folder = self.root / "inbox"
        folder.mkdir()
        source = folder / self.source.name
        shutil.copy2(self.source, source)
        existing = folder / "Images"
        existing.mkdir()
        self.manager = snapshot.SnapshotManager(0)
        plan = file_ops.organize_folder_by_type(str(folder))["move_plan"]
        result = file_ops.execute_move_plan(str(folder), plan, self.manager)
        self.assertIn("storage limit", result["error"])
        self.assertEqual(source.read_bytes(), self.output)
        self.assertEqual(set(folder.iterdir()), {source, existing})
        self.assertFalse(self.manager.available())

    def test_process_lock_keeps_status_available_and_excludes_second_writer(self):
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", _CRASH, str(snapshot.BACKUP_DIR),
             str(self.source), str(self.target), "write", "hold"],
            cwd=ROOT_DIR, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 10
            ready = snapshot.BACKUP_DIR / "ready"
            while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists())
            self.assertIsNone(child.poll())
            self.assertTrue(self.manager.available())
            self.assert_originals()
            with self.assertRaisesRegex(ValueError, "Another process"):
                self.copy(self.root / "concurrent.md")
            self.assertFalse((self.root / "concurrent.md").exists())
            _, error = child.communicate(b"x", timeout=10)
            self.assertEqual(child.returncode, 0, error.decode(errors="replace"))
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=10)
        self.assertEqual(self.target.read_bytes(), self.output)
        self.assertIn("Restored", self.restore())
        self.assert_originals()

    def test_partial_directory_copy_has_exact_recovery_job(self):
        source = self.root / "source"
        source.mkdir()
        shutil.copy2(self.source, source / self.source.name)
        shutil.copy2(self.target, source / self.target.name)
        output = self.root / "tree"
        def cancelled():
            return output.is_dir() and any(path.is_file() for path in output.iterdir())
        with self.assertRaises(InterruptedError):
            file_ops.copy_file(str(source), str(output), self.manager, cancelled=cancelled)
        copied = [path for path in output.iterdir() if path.is_file()]
        self.assertEqual(len(copied), 1)
        self.assertEqual(copied[0].read_bytes(), (source / copied[0].name).read_bytes())
        self.assertIn("Removed output", self.restore())
        self.assertFalse(output.exists())
        self.assertEqual((source / self.target.name).read_bytes(), self.original)
        self.assertEqual((source / self.source.name).read_bytes(), self.output)

    def test_retention_preserves_active_and_removes_only_terminal_backups(self):
        first_job = self.manager.new_job()
        self.copy(job_id=first_job)
        first, = self.manager.batch(first_job)
        destination = self.root / "another.md"
        self.copy(destination)
        second, = self.manager.peek_last_batch()
        self.assertIn("Removed output", self.restore())
        self.manager.cleanup_old(days=0)
        self.assertFalse((snapshot.BACKUP_DIR / second["id"]).exists())
        self.assertTrue((snapshot.BACKUP_DIR / first["id"] / "original").is_file())
        self.assertEqual(self.target.read_bytes(), self.output)
        self.assertIn("Restored", self.restore())
        self.assert_originals()
