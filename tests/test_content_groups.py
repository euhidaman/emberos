"""Test content groups with local files and the typed service entry point."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config
from emberos.policy import MEMORY_PATHS
from use_cases.file_ops import execute_move_plan, preview_content_groups


class ContentGroups(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.folder = self.root / "inbox"
        self.folder.mkdir()
        self.samples = {
            "alpha.txt": "Orchard irrigation and apple harvest. Orchard rootstock trial. Copperfinch.",
            "beta.md": "Glacier moraine and meltwater survey. Glacier sediment samples.",
            "gamma.MARKDOWN": "Apple orchard rootstock and irrigation. Orchard harvest dates. Copperfinch.",
            "delta.txt": "Meltwater survey at the glacier moraine. Glacier sediment profile.",
            "epsilon.txt": "Jazz quartet guitar improvisation and trumpet solos.",
        }
        for name, content in self.samples.items():
            (self.folder / name).write_text(content, encoding="utf-8-sig")

    def start_agent(self):
        self.enterContext(patch.object(snapshot, "BACKUP_DIR", self.root / "journal"))
        config = Config(memory_db_path=str(self.root / "memory.db"),
                        vector_store_path=str(self.root / "vectors"),
                        model_path=str(self.root / "absent.gguf"), model_pack_dir=str(self.root / "packs"))
        self.agent = EmberAgent(config)
        self.addCleanup(self.agent.stop)

    def propose(self, tool="organize_folder", **params):
        return self.agent.run_operations([
            {"id": "request", "depends_on": [], "tool": tool, "params": params}
        ])

    def preview(self, **params):
        args = {"folder": str(self.folder), "preview_only": False, "by_content": True}
        return self.propose(**{**args, **params})

    def decide(self, decision):
        pending = self.agent.pending_confirmation
        self.assertIsNotNone(pending)
        return self.agent.decide_preview(decision, pending["identity"])

    def test_groups_follow_content_across_formats(self):
        result = preview_content_groups(str(self.folder))
        self.assertEqual(result, preview_content_groups(str(self.folder)))
        self.assertEqual(result["groups"], {"Content group 01": ["alpha.txt", "gamma.MARKDOWN"],
                                            "Content group 02": ["beta.md", "delta.txt"]})
        self.assertEqual(result["unchanged_files"], 1)
        self.assertNotIn("copperfinch", json.dumps(result).lower())
        self.assertEqual({path.name for path in self.folder.iterdir()}, self.samples.keys())

    def test_skips_unsafe_files_and_uses_a_free_group_name(self):
        example = self.samples["alpha.txt"]
        occupied = self.folder / "content group 01"
        occupied.mkdir()
        (occupied / "alpha.txt").write_text(example, encoding="utf-8")
        (self.folder / "binary.txt").write_bytes(b"orchard\x00\xff")
        (self.folder / "invalid.txt").write_bytes(b"orchard apple\xff")
        (self.folder / "large.txt").write_text(example * 2048, encoding="utf-8")
        (self.folder / ".hidden.txt").write_text(example, encoding="utf-8")
        (self.folder / "empty.txt").touch()
        (self.folder / "notes.pdf").write_text(example, encoding="utf-8")
        protected = self.folder / "protected.txt"
        protected.write_text(example, encoding="utf-8")
        outside = self.root / "outside.txt"
        outside.write_text(example, encoding="utf-8")
        try:
            (self.folder / "linked.txt").symlink_to(outside)
        except (OSError, NotImplementedError):
            pass
        try:
            os.link(outside, self.folder / "shared.txt")
        except (OSError, NotImplementedError):
            pass
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.folder / "pipe.txt")
        token = MEMORY_PATHS.set((protected,))
        try:
            result = preview_content_groups(str(self.folder))
        finally:
            MEMORY_PATHS.reset(token)
        self.assertEqual(result["groups"], {"Content group 02": ["alpha.txt", "gamma.MARKDOWN"],
                                            "Content group 03": ["beta.md", "delta.txt"]})
        self.assertEqual((occupied / "alpha.txt").read_text(encoding="utf-8"), example)

    def test_typed_plan_cancel_approve_and_undo(self):
        self.start_agent()
        offer, = self.agent.tools.list_tools(names={"organize_folder"})
        option = offer["parameters"]["by_content"]
        self.assertEqual(option["type"], "boolean")
        self.assertFalse(option["default"])
        self.assertFalse(option["required"])
        original = {path: path.read_bytes() for path in self.folder.iterdir()}
        response = self.preview()
        self.assertIn("The preview assigns each group a number", response)
        self.assertNotIn("copperfinch", response.lower())
        moves = self.agent.pending_confirmation["params"]["move_plan"]
        for move in moves:
            self.assertIn(f'{json.dumps(move["source"])} → {json.dumps(move["destination"])}', response)
        self.assertEqual(self.decide("cancel"), "Preview canceled.")
        self.assertEqual({path: path.read_bytes() for path in self.folder.iterdir()}, original)

        self.preview()
        late = self.folder / "late.txt"
        late.write_text(self.samples["alpha.txt"], encoding="utf-8")
        self.assertIn("Moved 4", self.decide("approve"))
        for move in moves:
            source = Path(move["source"])
            self.assertFalse(source.exists())
            self.assertEqual(Path(move["destination"]).read_bytes(), original[source])
        self.assertTrue(late.is_file())
        self.propose(tool="undo")
        self.decide("approve")
        self.assertEqual({path: path.read_bytes() for path in self.folder.iterdir() if path != late}, original)
        self.assertTrue(late.is_file())

    def test_conflicts_stop_the_plan_before_any_move(self):
        self.start_agent()
        self.preview()
        move = self.agent.pending_confirmation["params"]["move_plan"][-1]
        destination = Path(move["destination"])
        destination.parent.mkdir()
        destination.write_text("Keep this file.", encoding="utf-8")
        self.assertIn("Stopped after 0 moves", self.decide("approve"))
        self.assertEqual(destination.read_text(encoding="utf-8"), "Keep this file.")
        self.assertTrue(all((self.folder / name).is_file() for name in self.samples))

        self.preview()
        (self.folder / "delta.txt").write_text("The source changed.", encoding="utf-8")
        self.assertIn("Stopped after 0 moves", self.decide("approve"))
        self.assertTrue(all((self.folder / name).is_file() for name in self.samples))

    def test_validation_preview_only_and_default(self):
        self.start_agent()
        self.assertIn("Invalid", self.preview(by_content="true"))
        self.assertIn("absolute path", self.preview(folder="inbox"))
        self.assertIsNone(self.agent.pending_confirmation)
        self.preview(preview_only=True)
        self.assertIn("Content group 01", self.decide("approve"))
        self.assertEqual({path.name for path in self.folder.iterdir()}, self.samples.keys())
        self.propose(folder=str(self.folder), preview_only=False)
        moves = self.agent.pending_confirmation["params"]["move_plan"]
        self.assertEqual(len(moves), len(self.samples))
        self.assertIn("Documents", {Path(move["destination"]).parent.name for move in moves})

    def test_no_approval_without_a_group(self):
        self.start_agent()
        for name in ("alpha.txt", "beta.md"):
            (self.folder / name).unlink()
        self.assertIn("No related text documents", self.preview())
        self.assertIsNone(self.agent.pending_confirmation)

    def test_cancel_during_preview_and_between_moves(self):
        checks = iter((False, True))
        with self.assertRaises(InterruptedError):
            preview_content_groups(str(self.folder), cancelled=lambda: next(checks))
        self.start_agent()
        moves = preview_content_groups(str(self.folder))["move_plan"]
        completed = []
        result = execute_move_plan(str(self.folder), moves, self.agent.snapshot_mgr,
                                   cancelled=lambda: bool(completed), on_move=lambda: completed.append(True))
        self.assertTrue(result["interrupted"])
        self.assertEqual(result["total_moved"], 1)
        self.assertEqual(result["remaining"], 3)
        self.agent.snapshot_mgr.rollback_last_batch()
        self.assertEqual({path.name for path in self.folder.iterdir()}, self.samples.keys())
