"""Exercise cancellation at a file boundary with disposable files."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from emberos import snapshot
from use_cases.file_ops import execute_move_plan, organize_folder_by_type


class InterruptedMoves(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.enterContext(patch.object(snapshot, "BACKUP_DIR", base / "journal"))
        self.manager = snapshot.SnapshotManager()
        self.folder = base / "Inbox"
        self.folder.mkdir()
        self.stop = threading.Event()

    def test_stop_before_first_move(self):
        source = self.folder / "example.txt"
        source.write_text("preserve")
        moves = organize_folder_by_type(self.folder)["move_plan"]
        self.stop.set()
        result = execute_move_plan(self.folder, moves, self.manager, cancelled=self.stop.is_set)
        self.assertTrue(result["interrupted"])
        self.assertEqual(result["total_moved"], 0)
        self.assertEqual(result["remaining"], 1)
        self.assertEqual(list(self.folder.iterdir()), [source])
        self.assertFalse(self.manager.has_snapshots())

    def test_stop_after_37_moves_then_restore_after_restart(self):
        original = {}
        for n in range(247):
            name = f"file-{n:03d}" + (".pdf" if n < 43 else ".png")
            original[name] = str(n).encode()
            (self.folder / name).write_bytes(original[name])
        moves = organize_folder_by_type(self.folder)["move_plan"]
        self.assertEqual(len(moves), 247)
        approved = [m for m in moves if Path(m["source"]).suffix != ".pdf"]
        self.assertEqual(len(approved), 204)
        commit = self.manager.commit
        committed = []

        def signal_at_boundary(ident):
            commit(ident)
            committed.append(ident)
            if len(committed) == 37:
                self.stop.set()

        with patch.object(self.manager, "commit", side_effect=signal_at_boundary):
            result = execute_move_plan(self.folder, approved, self.manager,
                                       operation="organize", cancelled=self.stop.is_set)
        self.assertTrue(result["interrupted"])
        self.assertEqual(result["total_moved"], 37)
        self.assertEqual(result["remaining"], 167)
        self.assertEqual(len(list(self.folder.glob("*.pdf"))), 43)
        self.assertEqual(len(list(self.folder.glob("Images/*.png"))), 37)
        restarted = snapshot.SnapshotManager()
        entries = restarted.peek_last_batch()
        self.assertEqual({m["id"] for m in entries}, set(committed))
        self.assertEqual({m["job_id"] for m in entries}, {result["job_id"]})
        restarted.rollback_last_batch()
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, original)
        self.assertFalse(restarted.has_snapshots())
