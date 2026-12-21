import io
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config
from use_cases import archive_extract as archive
from use_cases import file_ops


class FileOperations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(patch.object(snapshot, "BACKUP_DIR", self.root / "vault"))
        self.manager = snapshot.SnapshotManager()

    def move(self, name, job=None):
        source = self.root / name
        target = self.root / ("moved-" + name)
        source.write_text(name)
        file_ops.move_file(str(source), str(target), self.manager, job)
        return source, target

    def test_exact_job_and_file_selection(self):
        first, first_dst = self.move("a")
        job = self.manager.new_job()
        second, second_dst = self.move("b", job)
        third, third_dst = self.move("c", job)
        agent = EmberAgent(Config(memory_db_path=str(self.root / "memory.db"),
                                  model_path=str(self.root / "absent.gguf"),
                                  model_pack_dir=str(self.root / "packs")))
        self.addCleanup(agent.stop)
        agent.snapshot_mgr = self.manager
        batch = self.manager.peek_last_batch()
        self.assertEqual(len(batch), 2)
        index = next(i for i, m in enumerate(batch, 1) if m["original_path"] == str(second))
        agent.run_operations([{"id": "recover", "depends_on": [], "tool": "undo",
                               "params": {"job_id": job, "file_index": index}}])
        agent.decide_preview("approve", agent.pending_confirmation["identity"])
        self.assertEqual(second.read_text(), "b")
        self.assertFalse(second_dst.exists())
        self.assertTrue(first_dst.exists() and third_dst.exists())
        self.manager.rollback_last_batch()
        self.assertTrue(third.exists() and first_dst.exists())

    def test_conflicts_preserve_both_versions(self):
        src, dst = self.move("a")
        src.write_text("new")
        self.assertIn("Conflict", self.manager.rollback_last_batch())
        self.assertEqual(src.read_text(), "new")
        src.unlink()
        dst.write_text("edited")
        self.assertIn("Conflict", self.manager.rollback_last_batch())
        self.assertEqual(dst.read_text(), "edited")

    def test_restart_after_move_before_commit(self):
        src, dst = self.root / "a", self.root / "b"
        src.write_text("original")
        self.manager.snapshot_file(src, "move", dst)
        src.rename(dst)
        self.assertIn("Restored", snapshot.SnapshotManager().rollback_last_batch())
        self.assertEqual(src.read_text(), "original")

    def make_zip(self):
        path = self.root / "sample.zip"
        with zipfile.ZipFile(path, "w") as writer:
            writer.writestr("a.txt", "abcdef")
            writer.writestr("nested/b.txt", "123")
        return path

    def test_zip_and_tar(self):
        dest = self.root / "output"
        src = self.make_zip()
        self.assertIn("disabled", file_ops.extract_archive(str(src)))
        archive.unpack(src, dest)
        self.assertEqual((dest / "nested/b.txt").read_text(), "123")
        tar = self.root / "data.tar.gz"
        with tarfile.open(tar, "w:gz") as writer:
            entry = tarfile.TarInfo("t.txt")
            entry.size = 3
            writer.addfile(entry, io.BytesIO(b"tar"))
        archive.unpack(tar, dest)
        self.assertEqual((dest / "t.txt").read_text(), "tar")

    def test_preflight_and_limits(self):
        src = self.make_zip()
        dest = self.root / "output"
        for setting in ("MAX_BYTES", "MAX_ENTRIES"):
            with patch.object(archive, setting, 1), self.assertRaises(ValueError):
                archive.unpack(src, dest)
            self.assertFalse(dest.exists())
        (dest / "nested").mkdir(parents=True)
        (dest / "nested/b.txt").write_text("keep")
        with self.assertRaises(FileExistsError):
            archive.unpack(src, dest)
        self.assertFalse((dest / "a.txt").exists())
        self.assertEqual((dest / "nested/b.txt").read_text(), "keep")

    def test_link_types_rejected(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            entry = tarfile.TarInfo("link")
            entry.type = kind
            with self.assertRaises(ValueError):
                archive._member(entry)
        entry = zipfile.ZipInfo("link")
        entry.external_attr = 0o120777 << 16
        with self.assertRaises(ValueError):
            archive._member(entry)

    def test_invalid_destination(self):
        src = self.root / "sample.zip"
        with zipfile.ZipFile(src, "w") as writer:
            writer.writestr("valid.txt", "ok")
            writer.writestr("../blocked.txt", "x")
        with self.assertRaises(ValueError):
            archive.unpack(src, self.root / "output")
        self.assertFalse((self.root / "output").exists())

    def test_duplicate_candidates(self):
        data = b"a" * (2 * 1024 * 1024)
        for name in ("a", "b"):
            (self.root / name).write_bytes(data)
        (self.root / "c").write_bytes(data[:-1] + b"c")
        (self.root / "unique").write_text("short")
        with patch.object(Path, "read_bytes", side_effect=AssertionError("whole-file read")):
            info = file_ops.find_duplicate_files(str(self.root))
        self.assertEqual(info["duplicate_groups"], 1)
        self.assertEqual({Path(p).name for p in next(iter(info["groups"].values()))}, {"a", "b"})

    def organize(self, names):
        root = self.root / "work"
        root.mkdir(exist_ok=True)
        for name in names:
            (root / name).write_text(name)
        plan = file_ops.organize_folder_by_type(str(root))
        result = file_ops.execute_move_plan(str(root), plan["move_plan"], self.manager, "organize")
        self.assertEqual(result["total_moved"], len(names), result)
        return root

    def test_presentations_and_owned_directory_after_individual_undo(self):
        root = self.organize(["a.pptx", "b.PPTX"])
        directory = root / "Presentations"
        self.assertEqual(len(list(directory.iterdir())), 2)
        batch = self.manager.peek_last_batch()
        self.manager.rollback_by_id(batch[-1]["id"])
        self.assertTrue(directory.is_dir())
        snapshot.SnapshotManager().rollback_last_batch()
        self.assertEqual({p.name for p in root.iterdir()}, {"a.pptx", "b.PPTX"})

    def test_undo_keeps_existing_and_newly_populated_directories(self):
        root = self.root / "work"
        (root / "Images").mkdir(parents=True)
        self.organize(["a.png", "b.txt"])
        (root / "Documents" / "extra.txt").write_text("keep")
        self.manager.rollback_last_batch()
        self.assertTrue((root / "Images").is_dir())
        self.assertEqual((root / "Documents" / "extra.txt").read_text(), "keep")
        self.assertTrue((root / "a.png").is_file() and (root / "b.txt").is_file())

    def test_undo_keeps_replacement_directory(self):
        root = self.organize(["a.txt"])
        directory = root / "Documents"
        old = root / "original-dir"
        directory.rename(old)
        directory.mkdir()
        (old / "a.txt").rename(directory / "a.txt")
        self.manager.rollback_last_batch()
        self.assertTrue(directory.exists() and (root / "a.txt").is_file())
