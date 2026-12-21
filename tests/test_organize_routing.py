"""Typed organization and model-free language regression checks."""

import shutil
import tempfile
import unittest
from pathlib import Path

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config, ROOT_DIR


class OrganizeRouting(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Test Ember"
        self.root.mkdir()
        previous = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root.parent / "journal"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", previous)
        self.agent = EmberAgent(Config(memory_db_path=str(self.root.parent / "memory.db"),
                                       model_path=str(self.root.parent / "absent.gguf"),
                                       model_pack_dir=str(self.root.parent / "packs")))
        self.addCleanup(self.agent.stop)
        self.source = ROOT_DIR / "README.md"
        self.document = self.root / self.source.name
        shutil.copy2(self.source, self.document)

    def preview(self, folder=None):
        return self.agent.run_operations([{"id": "organize", "depends_on": [],
                                           "tool": "organize_folder",
                                           "params": {"folder": str(folder or self.root),
                                                      "preview_only": False}}])

    def decide(self, decision):
        identity = self.agent.pending_confirmation["identity"]
        return self.agent.decide_preview(decision, identity)

    def test_absolute_path_is_preserved(self):
        self.assertIn(str(self.document), self.preview())
        self.assertEqual(self.agent.pending_confirmation["params"]["folder"], str(self.root))
        self.assertTrue(self.document.is_file())

    def test_cancel_then_approve_moves_only_reviewed_files(self):
        self.preview()
        self.assertEqual(self.decide("cancel"), "Preview canceled.")
        self.assertEqual(list(self.root.iterdir()), [self.document])
        self.preview()
        late = self.root / "config.py"
        shutil.copy2(ROOT_DIR / "emberos" / "config.py", late)
        self.assertIn("Moved 1", self.decide("approve"))
        self.assertTrue(late.exists())
        moved, = [path for path in self.root.rglob(self.document.name)]
        self.assertEqual(moved.read_bytes(), self.source.read_bytes())
        self.assertNotEqual(moved, self.document)

    def test_missing_explicit_folder(self):
        response = self.preview(self.root / "missing")
        self.assertIn("does not exist", response)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_conflict_after_preview(self):
        self.preview()
        move, = self.agent.pending_confirmation["params"]["move_plan"]
        dest = Path(move["destination"])
        dest.parent.mkdir()
        shutil.copy2(ROOT_DIR / "emberos" / "config.py", dest)
        original = dest.read_bytes()
        self.assertIn("Stopped after 0 moves", self.decide("approve"))
        self.assertTrue(self.document.exists())
        self.assertEqual(dest.read_bytes(), original)

    def test_no_language_effect_without_model(self):
        request = f'Could you sort the files in "{self.root}" by type?'
        self.assertIn("unavailable", self.agent.run_once(request))
        self.assertTrue(self.document.is_file())
        self.assertIsNone(self.agent.pending_confirmation)

    def test_correction_invalidates_preview_without_model(self):
        self.preview()
        identity = self.agent.pending_confirmation["identity"]
        correction = "Leave the documents where they are."
        self.assertIn("unavailable", self.agent.run_once(correction))
        self.assertIn("expired", self.agent.decide_preview("approve", identity))
        user, response = self.agent.conv_store.get_recent(self.agent.session_id, n=2)
        self.assertEqual(user["content"], correction)
        self.assertIn("unavailable", response["content"])
        self.assertEqual(self.document.read_bytes(), self.source.read_bytes())

    def test_redirected_target_is_rejected(self):
        link = self.root.parent / "redirected"
        try:
            link.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        self.assertIn("redirected", self.preview(link))
        self.assertIsNone(self.agent.pending_confirmation)
        self.assertTrue(self.document.exists())
