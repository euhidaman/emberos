import ntpath
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from emberos.agent import EmberAgent


class OrganizeRouting(unittest.TestCase):
    def setUp(self):
        self.agent = EmberAgent.__new__(EmberAgent)
        self.agent._lock = threading.RLock()
        self.agent.pending_clarification = self.agent.pending_confirmation = None
        self.agent._store_turn = Mock()
        self.agent._ctx = {}
        self.agent.llm = None
        self.agent.snapshot_mgr = None
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Test Ember"
        self.root.mkdir()
        self.photo = self.root / "photo.png"
        self.photo.write_bytes(b"test")

    def preview(self):
        return self.agent.run_once(f'organize files by type in "{self.root}"')

    def test_windows_path_dispatched_verbatim(self):
        with patch("os.path.isabs", ntpath.isabs), patch.object(
                self.agent, "_preview_organize", return_value="preview") as preview:
            self.assertEqual(self.agent.run_once(r"organize files by type in D:\TestEmber"), "preview")
            preview.assert_called_once_with(r"D:\TestEmber", by_type=True)

    def test_no_then_yes_only_moves_previewed_files(self):
        self.assertIn(str(self.root / "Images" / self.photo.name), self.preview())
        self.assertEqual(list(self.root.iterdir()), [self.photo])
        self.assertIn("Cancelled", self.agent.run_once("no"))
        self.assertEqual(list(self.root.iterdir()), [self.photo])
        self.preview()
        late = self.root / "later.pdf"
        late.touch()
        self.assertIn("Moved 1", self.agent.run_once("yes"))
        self.assertTrue(late.exists())
        self.assertEqual((self.root / "Images" / self.photo.name).read_bytes(), b"test")

    def test_missing_explicit_folder(self):
        missing = self.root / "Downloads" / "missing"
        response = self.agent.run_once(f"sort files by type in {missing}")
        self.assertIn(str(missing), response)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_conflict_after_preview(self):
        self.preview()
        dest = self.root / "Images" / self.photo.name
        dest.parent.mkdir()
        dest.write_bytes(b"keep")
        self.assertIn("Stopped after 0 moves", self.agent.run_once("yes"))
        self.assertTrue(self.photo.exists())
        self.assertEqual(dest.read_bytes(), b"keep")

    def test_flexible_word_order_and_path_case(self):
        for prompt in [f'Could you sort the files in "{self.root}" by type?',
                       f'In "{self.root}", please organise this folder',
                       f'Group the files in {self.root} by extension please']:
            with self.subTest(prompt=prompt), patch.object(self.agent, "_route_via_manifest",
                                                          side_effect=AssertionError("model called")):
                self.assertIn(str(self.photo), self.agent.run_once(prompt))
                self.assertTrue(self.photo.is_file())
                self.assertIn("Cancelled", self.agent.run_once("no"))

    def test_ambiguous_file_commands_do_not_reach_model(self):
        for prompt in ['sort my files', 'relocate these files somewhere', 'corral these folders',
                       'organize files in Downloads/subfolder',
                       'organize the folder by date', 'do not organize the files',
                       'sort files in "D:\\\\A" and "E:\\\\B"']:
            with self.subTest(prompt=prompt), patch.object(self.agent, "_route_via_manifest",
                                                          side_effect=AssertionError("model called")):
                self.assertIn("No files were changed", self.agent.run_once(prompt))
                self.assertIsNone(self.agent.pending_confirmation)

    def test_redirected_downloads(self):
        with patch("emberos.file_intent.user_folder", return_value=str(self.root)) as known:
            self.assertIn(str(self.photo), self.agent.run_once("group files in my Downloads"))
            known.assert_called_once_with("Downloads")
