"""File-action journal. Each entry owns one verified backup and exact paths."""

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from emberos.config import ROOT_DIR

BACKUP_DIR = ROOT_DIR / "data" / "backups"


def _digest(path):
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").hexdigest()


def _version(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def _matches(path, meta):
    return (path.resolve() == path and path.is_file()
            and _version(path) == meta["version"] and _digest(path) == meta["digest"])


def _save(folder, meta):
    tmp = folder / "meta.tmp"
    with tmp.open("w", encoding="utf8") as stream:
        json.dump(meta, stream)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(folder / "meta.json")


def move_exclusive(source, target):
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target)
        source.unlink()


class SnapshotManager:
    def __init__(self):
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def new_job():
        return uuid.uuid4().hex

    def snapshot_file(self, path, operation, destination=None, job_id=None, created_dir_id=None):
        source = Path(path).absolute()
        if source.resolve() != source or not source.is_file():
            raise ValueError(f"Journal supports ordinary files only: {source}")
        target = Path(destination).absolute() if destination is not None else None
        if target and (target.resolve() != target or os.path.lexists(target)):
            raise ValueError(f"Destination unavailable: {target}")
        ident = uuid.uuid4().hex
        folder = BACKUP_DIR / ident
        folder.mkdir()
        backup = folder / "original"
        try:
            version = _version(source)
            shutil.copy2(source, backup)
            with backup.open("rb+") as stream:
                os.fsync(stream.fileno())
            meta = dict(id=ident, job_id=job_id or self.new_job(), operation=operation,
                        timestamp=datetime.now(timezone.utc).isoformat(), state="prepared",
                        original_path=str(source), destination=str(target) if target else None,
                        created_dir_id=created_dir_id, version=version, digest=_digest(backup), size=version[2])
            if not _matches(source, meta):
                raise ValueError(f"Source changed during backup: {source}")
            _save(folder, meta)
        except BaseException:
            shutil.rmtree(folder)
            raise
        return ident

    def _load(self, ident):
        if not ident or Path(ident).name != ident or ident in (".", ".."):
            raise ValueError("Invalid action ID")
        return json.loads((BACKUP_DIR / ident / "meta.json").read_text(encoding="utf8"))

    def commit(self, ident):
        meta = self._load(ident)
        source = Path(meta["original_path"])
        dest = meta["destination"]
        if os.path.lexists(source) or (dest and not _matches(Path(dest), meta)):
            raise ValueError(f"Action requires inspection: {ident}")
        meta["state"] = "committed"
        _save(BACKUP_DIR / ident, meta)

    def list_snapshots(self):
        result = []
        for record in BACKUP_DIR.glob("*/meta.json"):
            meta = self._load(record.parent.name)
            meta.setdefault("id", record.parent.name)
            result.append(meta)
        return sorted(result, key=lambda item: item["timestamp"], reverse=True)

    def peek_last_batch(self):
        active = []
        for meta in self.list_snapshots():
            if "job_id" not in meta:
                continue  # Legacy backups remain available for manual recovery.
            if meta["state"] == "prepared" and meta["destination"]:
                src, dst = Path(meta["original_path"]), Path(meta["destination"])
                if not os.path.lexists(src) and _matches(dst, meta):
                    self.commit(meta["id"])
                    meta["state"] = "committed"
            if meta["state"] != "undone":
                active.append(meta)
        return [m for m in active if m["job_id"] == active[0]["job_id"]]

    def available(self):
        """Check journal status without recovery while a move can be active."""
        return any("job_id" in row and row.get("state") != "undone"
                   for row in self.list_snapshots())

    def has_snapshots(self):
        return bool(self.peek_last_batch())

    def rollback_by_id(self, ident):
        try:
            meta = self._load(ident)
            if meta.get("state") != "committed":
                return f"Review required ({meta.get('state', 'legacy')}): {ident}"
            src = Path(meta["original_path"])
            dst = Path(meta["destination"]) if meta["destination"] else None
            backup = BACKUP_DIR / ident / "original"
            if src.resolve() != src or os.path.lexists(src) or _digest(backup) != meta["digest"]:
                return f"Conflict: source occupied, redirected, or backup changed: {src}"
            if dst and not _matches(dst, meta):
                return f"Conflict: moved file missing or modified: {dst}"
            meta["state"] = "undoing"
            _save(BACKUP_DIR / ident, meta)
            if dst:
                move_exclusive(dst, src)
            else:
                # Publish a complete copy without replacing a new file at src.
                import tempfile
                with tempfile.TemporaryDirectory(dir=src.parent) as stage:
                    restored = Path(stage) / "original"
                    shutil.copy2(backup, restored)
                    move_exclusive(restored, src)
            meta["state"] = "undone"
            _save(BACKUP_DIR / ident, meta)
            owned = meta.get("created_dir_id")
            if dst and owned and dst.parent.parent == src.parent:
                try:
                    info = dst.parent.lstat()
                    if (dst.parent.resolve() == dst.parent and
                            [info.st_dev, info.st_ino] == owned):
                        dst.parent.rmdir()  # Only succeeds when still empty.
                except OSError:
                    pass  # Non-empty, absent, locked or inaccessible: leave it alone.
            return f"Restored: {src}"
        except (ValueError, OSError) as exc:
            return f"Recovery requires inspection: {exc}"

    def rollback_last_batch(self):
        batch = self.peek_last_batch()
        return "\n".join(self.rollback_by_id(m["id"]) for m in batch) or "Nothing to undo."

    def rollback_last(self):
        return self.rollback_last_batch()

    def cleanup_old(self, days=7):
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        for meta in self.list_snapshots():
            if meta.get("state") == "undone" and datetime.fromisoformat(meta["timestamp"]) < cutoff:
                shutil.rmtree(BACKUP_DIR / meta["id"])
