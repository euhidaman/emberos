"""Durable file-action records and conflict-checked recovery."""

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from emberos.config import ROOT_DIR
from emberos.policy import local_path
from emberos.platform_runtime import rename_no_replace

BACKUP_DIR = ROOT_DIR / "data" / "backups"
DEFAULT_MAX_BYTES = 1024 * 1024 * 1024
MAX_RECORDS = 4096
MAX_DESKTOP_RECORDS = 128
MAX_DESKTOP_JOURNAL_BYTES = 1024 * 1024
_LOCK = threading.RLock()
_TERMINAL = {"aborted", "undone"}


def private_recovery_path(path):
    path = Path(path).absolute()
    return (path.is_relative_to(BACKUP_DIR.absolute()) or
            any(re.fullmatch(r"\.emberos-[0-9a-f]{32}", part) for part in path.parts))


def _public_path(path):
    path = Path(local_path(str(Path(path).absolute())))
    if private_recovery_path(path):
        raise ValueError(f"Select a path outside the recovery storage: {path}")
    return path


def _digest(path):
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").hexdigest()


def _stat_version(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode]


def _version(path):
    return _stat_version(path.stat())


def _absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def _directory_id(path):
    local_path(str(path))
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise ValueError(f"Directory identity unavailable: {path}")
    return [info.st_dev, info.st_ino]


def _fingerprint(path):
    local_path(str(path))
    if not path.is_file():
        raise ValueError(f"Select a regular file: {path}")
    version = _version(path)
    digest = _digest(path)
    if not version[1] or _version(path) != version:
        raise ValueError(f"File changed: {path}")
    return {"version": version, "digest": digest, "size": version[2]}


def _matches(path, meta):
    if meta is None:
        return _absent(path)
    try:
        local_path(str(path))
        return (path.is_file() and _version(path)[:len(meta["version"])] == meta["version"]
                and _digest(path) == meta["digest"]
                and _version(path)[:len(meta["version"])] == meta["version"])
    except (OSError, ValueError, RuntimeError):
        return False


def copy_verified(source, target, expected):
    """Copy at most the observed byte count and verify its digest."""
    local_path(str(source))
    digest = hashlib.sha256()
    remaining = expected["size"]
    with source.open("rb") as reader:
        if _stat_version(os.fstat(reader.fileno())) != expected["version"]:
            raise ValueError(f"Source changed: {source}")
        with target.open("xb") as writer:
            while remaining:
                chunk = reader.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ValueError(f"Source became shorter: {source}")
                writer.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
            if reader.read(1) or digest.hexdigest() != expected["digest"]:
                raise ValueError(f"Source changed during copy: {source}")
            writer.flush()
            os.fsync(writer.fileno())
        if _stat_version(os.fstat(reader.fileno())) != expected["version"]:
            raise ValueError(f"Source changed during copy: {source}")
    shutil.copystat(source, target)
    if not _matches(source, expected):
        raise ValueError(f"Source changed during copy: {source}")


def _sync_dir(path):
    # Windows has no portable directory fsync operation.
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sync_file(path):
    if os.name == "nt":
        # Windows FlushFileBuffers requires a writable handle. The private
        # copy can have a read-only mode inherited from the original.
        mode = stat.S_IMODE(path.stat().st_mode)
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode | stat.S_IWRITE)
        try:
            with path.open("rb+") as stream:
                os.fsync(stream.fileno())
        finally:
            os.chmod(path, mode)
    else:
        with path.open("rb") as stream:
            os.fsync(stream.fileno())


def _save(folder, meta, filename="meta.json"):
    fd, name = tempfile.mkstemp(prefix="meta-", suffix=".tmp", dir=folder)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            json.dump(meta, stream)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(folder / filename)
        _sync_dir(folder)
    finally:
        if not _absent(tmp):
            tmp.unlink()


def move_exclusive(source, target):
    """Publish with an atomic rename that refuses replacement."""
    source, target = Path(source), Path(target)
    rename_no_replace(source, target)
    _sync_dir(source.parent)
    if source.parent != target.parent:
        _sync_dir(target.parent)


class SnapshotManager:
    def __init__(self, max_bytes=DEFAULT_MAX_BYTES):
        self.root = BACKUP_DIR.absolute()
        if type(max_bytes) is not int or max_bytes < 0:
            raise ValueError("Invalid backup storage limit.")
        self.max_bytes = max_bytes
        self._depth = 0
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _directory_id(self.root)

    @contextmanager
    def _transaction(self):
        """Serialize journal effects across threads and local processes."""
        with _LOCK:
            if self._depth:
                yield
                return
            lock = self.root / ".lock"
            local_path(str(lock))
            fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "r+b") as stream:
                try:
                    if os.name == "nt":
                        import msvcrt
                        # Lock a byte, including when the file has length zero.
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise ValueError("Another process has the recovery journal.") from exc
                self._depth = 1
                try:
                    yield
                finally:
                    self._depth = 0
                    # Closing the handle releases the native lock.

    @staticmethod
    def new_job():
        return uuid.uuid4().hex

    def _folder(self, ident):
        if not ident or Path(ident).name != ident or ident in (".", ".."):
            raise ValueError("Invalid action ID.")
        path = self.root / ident
        _directory_id(path)
        return path

    def _load(self, ident):
        folder = self._folder(ident)
        record = folder / "meta.json"
        local_path(str(record))
        meta = json.loads(record.read_text(encoding="utf8"))
        if not isinstance(meta, dict) or meta.get("id", ident) != ident:
            raise ValueError(f"Invalid action record: {record}")
        meta.setdefault("id", ident)
        meta.setdefault("timestamp", "")
        if "job_id" in meta and (not isinstance(meta.get("original_path"), str)
                or not isinstance(meta.get("state"), str)
                or not isinstance(meta["job_id"], str)):
            raise ValueError(f"Invalid action record: {record}")
        return meta

    def _save(self, meta):
        _save(self._folder(meta["id"]), meta)

    def _read_desktop_journal(self, filename, default):
        path = self.root / filename
        if _absent(path):
            return default
        local_path(str(path))
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DESKTOP_JOURNAL_BYTES:
            raise ValueError("The desktop action journal is unavailable or exceeds its size limit.")
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0))
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if _stat_version(os.fstat(stream.fileno())) != _stat_version(info):
                raise ValueError("The desktop action journal changed.")
            raw = stream.read(MAX_DESKTOP_JOURNAL_BYTES + 1)
            if (_stat_version(os.fstat(stream.fileno())) != _stat_version(info)
                    or len(raw) != info.st_size):
                raise ValueError("The desktop action journal changed.")
        return json.loads(raw)

    def _desktop_records(self):
        records = self._read_desktop_journal("desktop-actions.json", [])
        if (not isinstance(records, list) or len(records) > MAX_DESKTOP_RECORDS
                or any(not isinstance(record, dict)
                       or not isinstance(record.get("id"), str)
                       or record.get("state") not in ("prepared", "committed", "aborted", "uncertain", "reviewed")
                       for record in records)
                or len({record["id"] for record in records}) != len(records)):
            raise ValueError("The desktop action journal is invalid.")
        missing = object()
        active = self._read_desktop_journal("desktop-active.json", missing)
        if active is not missing:
            if (not isinstance(active, dict) or not isinstance(active.get("id"), str)
                    or active.get("state") != "prepared"):
                raise ValueError("The prepared desktop action record is invalid.")
            # A durable intent survives even a partial write of the result
            # journal. It takes precedence until that result is durable.
            previous = next((record for record in records if record["id"] == active["id"]), None)
            if previous is not None:
                # Preserve evidence that reached the result journal before
                # the process lost the ability to clear its durable intent.
                for key in ("after", "detail"):
                    if key in previous:
                        active[key] = previous[key]
            records = [record for record in records if record["id"] != active["id"]]
            records = records[-(MAX_DESKTOP_RECORDS - 1):] + [active]
        return records

    def _clear_desktop_active(self):
        path = self.root / "desktop-active.json"
        if not _absent(path):
            path.unlink()
            try:
                _sync_dir(self.root)
            except OSError:
                # The result journal is already durable. If the intent
                # reappears after a crash, require manual review again.
                pass

    def _save_desktop_records(self, records):
        if len(json.dumps(records, ensure_ascii=True).encode("ascii")) > MAX_DESKTOP_JOURNAL_BYTES:
            raise ValueError("The desktop action journal exceeds its size limit.")
        _save(self.root, records, "desktop-actions.json")

    def desktop_action_blocked(self):
        return any(record["state"] in ("prepared", "uncertain") for record in self._desktop_records())

    def desktop_action_history(self):
        with self._transaction():
            records = self._desktop_records()
            # An acquired journal lock proves no other journal operation is
            # active. A prepared record can therefore only be uncertain.
            changed = False
            for record in records:
                if record["state"] == "prepared":
                    record["state"] = "uncertain"
                    record.setdefault("detail", "The action process ended before it cleared its prepared record.")
                    changed = True
            if changed:
                self._save_desktop_records(records)
                self._clear_desktop_active()
            return list(reversed(records))

    def review_desktop_action(self, ident):
        """Record an explicit manual review. Never infer the result or retry."""
        with self._transaction():
            records = self._desktop_records()
            matches = [record for record in records if record["id"] == ident
                       and record["state"] in ("prepared", "uncertain")]
            if len(matches) != 1:
                raise ValueError("The uncertain desktop action is unavailable.")
            record = matches[0]
            record["state"] = "reviewed"
            record["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            self._save_desktop_records(records)
            self._clear_desktop_active()
            return record

    def run_desktop_action(self, evidence, checked, job_id, authorization, dispatch):
        """Persist the attempt before the native call. Never retry the call."""
        with self._transaction():
            records = self._desktop_records()
            if any(record["state"] in ("prepared", "uncertain") for record in records):
                raise ValueError("Review the uncertain desktop action before a new desktop action.")
            records = records[-(MAX_DESKTOP_RECORDS - 1):]
            record = {"id": self.new_job(), "job_id": job_id,
                      "operation": "set_desktop_checkbox", "state": "prepared",
                      "timestamp": datetime.now(timezone.utc).isoformat(),
                      "before": evidence, "checked": checked, "authorization": authorization}
            records.append(record)
            _save(self.root, record, "desktop-active.json")
            try:
                result = dispatch()
                record["state"] = result["state"]
                if record["state"] == "committed":
                    record["after"] = result
                else:
                    record["detail"] = result["detail"]
            except Exception:
                record["state"] = "uncertain"
                record["detail"] = "The native action ended without a verified result."
            try:
                self._save_desktop_records(records)
                self._clear_desktop_active()
            except (OSError, ValueError):
                # A prepared record remains on disk. Fail closed on the next
                # action even if the native provider reported success.
                record["state"] = "uncertain"
                record["detail"] = "The action result could not be saved. Review the desktop action."
            return record

    def _stage(self, meta):
        return Path(meta["original_path"]).parent / (".emberos-" + meta["id"])

    def _stage_owned(self, meta):
        try:
            return _directory_id(self._stage(meta)) == meta.get("stage_id")
        except (OSError, ValueError):
            return False

    def _usage(self):
        """Count existing records, legacy files, and retained private stages."""
        count = size = 0
        for folder in self.root.iterdir():
            if not folder.is_dir() or folder.is_symlink():
                continue
            _directory_id(folder)
            count += 1
            from emberos.policy import scoped_entry
            def fail(error):
                raise error
            for base, dirs, files in os.walk(folder, followlinks=False, onerror=fail):
                dirs[:] = [name for name in dirs if scoped_entry(Path(base) / name)]
                for name in files:
                    info = (Path(base) / name).lstat()
                    is_metadata = Path(base) == folder and name == "meta.json"
                    if stat.S_ISREG(info.st_mode) and not is_metadata:
                        size += info.st_size
            if (folder / "meta.json").is_file():
                meta = self._load(folder.name)
                if meta.get("stage_id") and self._stage_owned(meta):
                    for path in self._stage(meta).iterdir():
                        info = path.lstat()
                        if stat.S_ISREG(info.st_mode):
                            size += info.st_size
        return count, size

    def _reserve(self, additional=0, *, new_record=False):
        count, size = self._usage()
        if count + int(new_record) > MAX_RECORDS or size + additional > self.max_bytes:
            raise ValueError("Backup storage limit reached. Recover or review old backups before retry.")

    def _new(self, source, operation, job_id, destination=None, **fields):
        self._reserve(new_record=True)
        records = self.list_snapshots()
        self._check_uncertain(records, source, destination)
        sequence = max((record.get('sequence', 0) for record in records), default=0) + 1
        meta = dict(id=self.new_job(), job_id=job_id or self.new_job(), operation=operation,
                    timestamp=datetime.now(timezone.utc).isoformat(), sequence=sequence, state="staging",
                    original_path=str(source), destination=str(destination) if destination else None,
                    parent_id=_directory_id(source.parent), **fields)
        folder = self.root / meta["id"]
        folder.mkdir(mode=0o700)
        _sync_dir(self.root)
        self._save(meta)
        return meta

    def _check_uncertain(self, records, *paths):
        for record in records:
            if "job_id" not in record or record.get("state") in _TERMINAL:
                continue
            record = self._reconcile(record)
            if record["state"] != "uncertain":
                continue
            targets = [Path(record["original_path"])]
            if record.get("destination"):
                targets.append(Path(record["destination"]))
            if any(path in targets for path in paths if path is not None):
                raise ValueError(f"Review uncertain action first: {self._folder(record['id'])}")

    def _parents_match(self, meta, *, check_destination=True):
        try:
            source = Path(meta["original_path"])
            local_path(str(source))
            if meta.get("parent_id") and _directory_id(source.parent) != meta["parent_id"]:
                return False
            if meta.get("destination"):
                target = Path(meta["destination"])
                local_path(str(target))
                if check_destination and meta.get("destination_parent_id") and (
                        _directory_id(target.parent) != meta["destination_parent_id"]):
                    return False
            return True
        except (OSError, ValueError, RuntimeError):
            return False

    def _backup(self, source, meta, before):
        self._reserve(before["size"])
        backup = self._folder(meta["id"]) / "original"
        copy_verified(source, backup, before)
        _sync_file(backup)
        meta["backup"] = _fingerprint(backup)
        if meta["backup"]["digest"] != before["digest"] or not _matches(source, before):
            raise ValueError(f"File changed during backup: {source}")

    def snapshot_file(self, path, operation, destination=None, job_id=None, created_dir_id=None,
                      *, create_parent=False):
        """Prepare a move or legacy-style deletion before its effect."""
        with self._transaction():
            source = _public_path(path)
            target = _public_path(destination) if destination is not None else None
            if target and not _absent(target):
                raise ValueError(f"Destination unavailable: {target}")
            pending_parent = bool(target and create_parent and _absent(target.parent))
            if pending_parent and target.parent.parent != source.parent:
                raise ValueError("Select a destination in the approved folder.")
            self._reserve(source.stat().st_size, new_record=True)
            before = _fingerprint(source)
            parent_id = _directory_id(target.parent) if target and not pending_parent else None
            if created_dir_id and parent_id != created_dir_id:
                raise ValueError(f"Destination folder changed: {target.parent}")
            meta = self._new(source, operation, job_id, target, created_dir_id=created_dir_id,
                             destination_parent_id=parent_id, pending_parent=pending_parent, **before)
            try:
                self._backup(source, meta, before)
                meta["state"] = "prepared"
                self._save(meta)
            except Exception:
                meta["state"] = "aborted"
                self._save(meta)
                raise
            return meta["id"]

    def move(self, source, target, operation, job_id=None, created_dir_id=None, *,
             cancelled=lambda: False, check=lambda: True, create_parent=False):
        with self._transaction():
            if cancelled() or not check():
                raise InterruptedError("The action stopped or the targets changed.")
            ident = self.snapshot_file(source, operation, target, job_id, created_dir_id,
                                       create_parent=create_parent)
            self.apply_move(ident, cancelled=cancelled, check=check)
            return self._load(ident).get("created_dir_id")

    def apply_move(self, ident, *, cancelled=lambda: False, check=lambda: True):
        with self._transaction():
            meta = self._load(ident)
            source, target = Path(meta["original_path"]), Path(meta["destination"])
            if (meta["state"] != "prepared" or not self._parents_match(meta)
                    or not _matches(source, meta) or not _absent(target) or not check()):
                self._reconcile(meta)
                raise ValueError(f"Action requires inspection: {ident}")
            if cancelled():
                self._reconcile(meta)
                raise InterruptedError("Stopped.")
            try:
                if (not self._parents_match(meta) or not _matches(source, meta)
                        or not _absent(target) or not check()):
                    raise ValueError(f"Target changed: {target}")
                if meta.get("pending_parent"):
                    target.parent.mkdir()
                    _sync_dir(target.parent.parent)
                    meta["created_dir_id"] = _directory_id(target.parent)
                    meta["destination_parent_id"] = meta["created_dir_id"]
                    meta["pending_parent"] = False
                    self._save(meta)
                    if cancelled():
                        raise InterruptedError("Stopped.")
                    if not self._parents_match(meta) or not check() or not _matches(source, meta):
                        raise ValueError(f"Target changed: {target}")
                move_exclusive(source, target)
                self.commit(ident)
            except Exception:
                self._reconcile(self._load(ident))
                raise

    def commit(self, ident):
        with self._transaction():
            meta = self._load(ident)
            source = Path(meta["original_path"])
            dest = meta["destination"]
            if (meta["state"] != "prepared" or not self._parents_match(meta)
                    or not _absent(source) or (dest and not _matches(Path(dest), meta))):
                raise ValueError(f"Action requires inspection: {ident}")
            meta["state"] = "committed"
            self._save(meta)

    def create_directory(self, path, job_id, *, cancelled=lambda: False, exclusive=False,
                         check=lambda: True):
        with self._transaction():
            path = _public_path(path)
            if cancelled() or not check():
                raise InterruptedError("The action stopped or the targets changed.")
            if path.is_dir() and not exclusive:
                return _directory_id(path)
            if not _absent(path):
                raise ValueError(f"Destination unavailable: {path}")
            if not path.parent.is_dir():
                parent_id = self.create_directory(path.parent, job_id, cancelled=cancelled, exclusive=True)
            else:
                parent_id = _directory_id(path.parent)
            if cancelled() or _directory_id(path.parent) != parent_id:
                raise InterruptedError("Stopped.")
            meta = self._new(path, "directory", job_id, kind="directory")
            meta["state"] = "prepared"
            self._save(meta)
            try:
                if cancelled():
                    raise InterruptedError("Stopped.")
                if not self._parents_match(meta) or meta["parent_id"] != parent_id:
                    raise ValueError(f"Parent changed: {path.parent}")
                path.mkdir()
                _sync_dir(path.parent)
                meta["directory_id"] = _directory_id(path)
                meta["directory_mode"] = stat.S_IMODE(path.stat().st_mode)
                meta["state"] = "committed"
                self._save(meta)
                return meta["directory_id"]
            except Exception:
                self._reconcile(self._load(meta["id"]))
                raise

    def copy_directory_metadata(self, source, target, job_id, *, cancelled=lambda: False):
        """Preserve directory metadata after its children have been copied."""
        with self._transaction():
            source, target = _public_path(source), _public_path(target)
            entry = next((meta for meta in self.list_snapshots()
                          if meta.get("job_id") == job_id and meta.get("kind") == "directory"
                          and meta["original_path"] == str(target)), None)
            if (not entry or entry["state"] != "committed"
                    or _directory_id(target) != entry["directory_id"]
                    or stat.S_IMODE(target.stat().st_mode) != entry["directory_mode"]):
                raise ValueError(f"Directory changed: {target}")
            if cancelled():
                raise InterruptedError("Stopped.")
            entry["state"] = "uncertain"
            self._save(entry)
            if cancelled():
                entry["state"] = "committed"
                self._save(entry)
                raise InterruptedError("Stopped.")
            if (_directory_id(target) != entry["directory_id"]
                    or stat.S_IMODE(target.stat().st_mode) != entry["directory_mode"]):
                raise ValueError(f"Directory changed: {target}")
            shutil.copystat(source, target)
            _sync_dir(target)
            if _directory_id(target) != entry["directory_id"]:
                raise ValueError(f"Directory changed: {target}")
            entry["directory_mode"] = stat.S_IMODE(target.stat().st_mode)
            entry["state"] = "committed"
            self._save(entry)

    def write_output(self, path, operation, writer, job_id=None, *, cancelled=lambda: False,
                     check=lambda: True, source_check=lambda: True, expected_size=0,
                     expect_new=False):
        """Prepare complete output before a verified, exclusive publication.

        For delete, writer is None. The original stays in the private stage
        until undo. A second copy in the journal permits manual recovery.
        """
        with self._transaction():
            target = _public_path(path)
            job_id = job_id or self.new_job()
            if not check() or cancelled():
                raise InterruptedError("The action stopped or the targets changed.")
            before = None if _absent(target) else _fingerprint(target)
            if expect_new and before:
                raise ValueError(f"Destination occupied: {target}")
            if not check():
                raise ValueError("The targets changed. Request a new preview.")
            if writer is not None and before:
                if target.stat().st_nlink != 1:
                    raise ValueError("The file has multiple links. Select another file.")
                if not os.access(target, os.W_OK):
                    raise PermissionError(f"The file does not permit writes: {target}")
                if os.name != "nt" and target.stat().st_uid != os.getuid():
                    raise PermissionError(f"Select a file that belongs to the current user: {target}")
            if writer is None and before is None:
                raise ValueError(f"File unavailable: {target}")
            # Include the retained original, journal copy, and expected stage.
            self._reserve(2 * (before["size"] if before else 0) + expected_size,
                          new_record=True)
            self._check_uncertain(self.list_snapshots(), target)
            if target.parent.is_dir():
                parent_id = _directory_id(target.parent)
                if not check():
                    raise ValueError("The targets changed. Request a new preview.")
            else:
                parent_id = self.create_directory(target.parent, job_id, cancelled=cancelled, exclusive=True,
                                                  check=check)
            if _directory_id(target.parent) != parent_id:
                raise ValueError(f"Parent changed: {target.parent}")
            meta = self._new(target, operation, job_id, kind="output", before=before,
                             after=None)
            stage = self._stage(meta)
            staged = stage / ("output" + target.suffix)
            previous = stage / "previous"
            try:
                stage.mkdir(mode=0o700)
                meta["stage_id"] = _directory_id(stage)
                meta["staged_name"] = staged.name
                _sync_dir(stage.parent)
                self._save(meta)
                if before:
                    self._backup(target, meta, before)
                result = None
                if writer is not None:
                    result = writer(staged)
                    _sync_file(staged)
                    meta["after"] = _fingerprint(staged)
                    if before:
                        # Retain original mode for text and document edits.
                        # Copy and media writers keep their own output mode.
                        if operation in ("write_file", "write_document"):
                            output_info = staged.stat()
                            shutil.copystat(target, staged)
                            os.utime(staged, ns=(output_info.st_atime_ns, output_info.st_mtime_ns))
                            _sync_file(staged)
                            meta["after"] = _fingerprint(staged)
                    _sync_dir(stage)
                self._save(meta)
                self._reserve(before["size"] if before else 0)
                if (meta["parent_id"] != parent_id or not self._parents_match(meta)
                        or not _matches(target, before) or not source_check()):
                    raise ValueError(f"Target changed. Request a new preview: {target}")
                if cancelled():
                    raise InterruptedError("Stopped.")
                meta["state"] = "prepared"
                self._save(meta)
                if cancelled():
                    raise InterruptedError("Stopped.")
                if (not self._stage_owned(meta) or not self._parents_match(meta)
                        or not _matches(target, before) or not _absent(previous)
                        or (writer is not None and not _matches(staged, meta["after"]))
                        or not source_check()):
                    raise ValueError(f"Target changed: {target}")
                if before:
                    move_exclusive(target, previous)
                    if not _matches(previous, before):
                        if _absent(target):
                            move_exclusive(previous, target)
                        raise ValueError(f"Original changed. Review the stage: {stage}")
                if writer is not None:
                    move_exclusive(staged, target)
                if not self._output_committed(meta):
                    raise ValueError(f"Action requires inspection: {meta['id']}")
                meta["state"] = "committed"
                self._save(meta)
                return result
            except Exception:
                # No automatic replay. Retain partial output and displaced files.
                record = self._load(meta["id"])
                if record["state"] == "staging" and self._stage_owned(record):
                    if not _absent(staged):
                        record["after"] = _fingerprint(staged)
                        self._save(record)
                record = self._reconcile(record)
                if record["state"] == "aborted":
                    self._clean_stage(record)
                raise

    def _output_committed(self, meta):
        target = Path(meta["original_path"])
        return (self._parents_match(meta) and self._stage_owned(meta)
                and _matches(target, meta["after"])
                and _matches(self._stage(meta) / "previous", meta["before"]))

    def list_snapshots(self):
        result = [self._load(path.parent.name) for path in self.root.glob("*/meta.json")]
        return sorted(result, key=lambda item: (item.get("sequence", 0), item["timestamp"], item["id"]),
                      reverse=True)

    def _reconcile(self, meta):
        state = meta.get("state")
        if state not in ("staging", "prepared", "undoing"):
            return meta
        source = Path(meta["original_path"])
        target = Path(meta["destination"]) if meta.get("destination") else None
        next_state = "uncertain"
        if state == "staging":
            # No public file effect can start until the prepared record is durable.
            next_state = "aborted"
        elif self._parents_match(meta, check_destination=state != "undoing"):
            if meta.get("kind") == "output":
                if self._stage_owned(meta):
                    stage = self._stage(meta)
                    previous, discard = stage / "previous", stage / "discard"
                    before, after = meta["before"], meta["after"]
                    previous_safe = _absent(previous) or _matches(previous, before)
                    if state == "prepared":
                        if self._output_committed(meta):
                            next_state = "committed"
                        elif _matches(source, before) and previous_safe:
                            next_state = "aborted"
                    elif (_matches(source, before) and previous_safe and
                          (_matches(discard, after) or
                           (meta.get("partial_undo") and _absent(discard)))):
                        next_state = "undone"
                    elif self._output_committed(meta) and (
                            _absent(discard) or _matches(discard, after)):
                        next_state = "committed"
            elif meta.get("kind") == "directory":
                if state == "prepared" and _absent(source):
                    next_state = "aborted"
                elif state == "undoing":
                    if _absent(source):
                        next_state = "undone"
                    elif source.is_dir() and _directory_id(source) == meta.get("directory_id"):
                        next_state = "committed"
            elif state == "prepared":
                if meta.get("pending_parent") and not _absent(target.parent):
                    next_state = "uncertain"
                elif target and _absent(source) and _matches(target, meta):
                    next_state = "committed"
                elif _matches(source, meta) and (not target or _absent(target)):
                    next_state = "aborted"
            elif target and _matches(source, meta) and _absent(target):
                next_state = "undone"
            elif target and _absent(source) and _matches(target, meta):
                next_state = "committed"
            elif not target and _absent(source) and not meta.get("stage_id"):
                next_state = "committed"
            elif not target and meta.get("restored") and _matches(source, meta["restored"]):
                next_state = "undone"
        meta["state"] = next_state
        if next_state in _TERMINAL:
            meta["ended_at"] = datetime.now(timezone.utc).isoformat()
        self._save(meta)
        if next_state in _TERMINAL:
            self._clean_stage(meta)
            self._clean_move_directory(meta)
        elif next_state == "committed" and meta.get("kind") == "output":
            stage = self._stage(meta)
            for name in (meta["staged_name"], "discard"):
                candidate = stage / name
                if meta["after"] and _matches(candidate, meta["after"]):
                    candidate.unlink()
                    _sync_dir(stage)
        return meta

    def batch(self, job_id=None):
        with self._transaction():
            active = [self._reconcile(meta) for meta in self.list_snapshots()
                      if "job_id" in meta and meta.get("state") not in _TERMINAL]
            active = [meta for meta in active if meta["state"] not in _TERMINAL]
            if not active:
                return []
            job_id = job_id or active[0]["job_id"]
            return [meta for meta in active if meta["job_id"] == job_id]

    def peek_last_batch(self):
        return self.batch()

    def available(self):
        """Read status without recovery while an effect can be active."""
        try:
            return any("job_id" in row and row.get("state") not in _TERMINAL
                       for row in self.list_snapshots())
        except (OSError, ValueError, TypeError, KeyError):
            return True  # A damaged record requires manual review.

    def has_snapshots(self):
        return bool(self.peek_last_batch())

    def observation(self, ids):
        """Bind approval to record and path identities without any recovery."""
        from emberos.policy import digest, path_observation
        rows = []
        for ident in ids:
            meta = self._load(ident)
            paths = [meta["original_path"]]
            if meta.get("destination"):
                paths.append(meta["destination"])
            if meta.get("stage_id"):
                stage = self._stage(meta)
                paths.extend(str(stage / name) for name in
                             ("previous", "discard", meta.get("staged_name", "restore")))
            if meta.get("kind") != "directory":
                paths.append(str(self._folder(ident) / "original"))
            observations = []
            for path in paths:
                try:
                    observations.append(path_observation((path,)))
                except (OSError, ValueError, RuntimeError) as exc:
                    observations.append((path, type(exc).__name__))
            rows.append((meta, observations))
        return digest(rows)

    def _verify_backup(self, meta, before):
        backup = self._folder(meta["id"]) / "original"
        local_path(str(backup))
        if (not backup.is_file() or _digest(backup) != before["digest"] or
                (meta.get("backup") and not _matches(backup, meta["backup"]))):
            raise ValueError(f"Backup changed: {backup}")
        return backup

    def _finish_output_undo(self, meta, cancelled):
        source = Path(meta["original_path"])
        stage = self._stage(meta)
        previous, discard = stage / "previous", stage / "discard"
        before, after = meta["before"], meta["after"]
        if (not self._stage_owned(meta) or
                (before and not _matches(previous, before))):
            raise ValueError(f"Conflict: retained original unavailable: {stage}")
        if before:
            self._verify_backup(meta, before)
        if meta["state"] == "uncertain":
            # An interrupted replace can leave an exact original in the stage
            # with a vacant public path. Only restore that original on approval.
            if not before or not _absent(source):
                raise ValueError(f"Review required: {stage}")
        elif not _matches(source, after) or not _absent(discard):
            raise ValueError(f"Conflict: output changed or occupied: {source}")
        if cancelled():
            return "Stopped."
        meta["partial_undo"] = meta["state"] == "uncertain"
        meta["state"] = "undoing"
        self._save(meta)
        if cancelled():
            self._reconcile(meta)
            return "Stopped."
        expected = None if meta["partial_undo"] else after
        if (not self._parents_match(meta) or not self._stage_owned(meta)
                or not _matches(source, expected) or not _matches(previous, before)
                or (not meta["partial_undo"] and not _absent(discard))):
            raise ValueError(f"Conflict: recovery target changed: {source}")
        if not _absent(source):
            move_exclusive(source, discard)
            if not _matches(discard, after):
                # Restore a displaced edit if its public path is still vacant.
                if _absent(source):
                    move_exclusive(discard, source)
                raise ValueError(f"Conflict: displaced output changed: {source}")
        if before:
            move_exclusive(previous, source)
        if not _matches(source, before):
            raise ValueError(f"Recovery requires inspection: {source}")
        meta["state"] = "undone"
        meta["ended_at"] = datetime.now(timezone.utc).isoformat()
        self._save(meta)
        self._clean_stage(meta)
        return f"Restored: {source}" if before else f"Removed output: {source}"

    def _clean_move_directory(self, meta):
        if not meta.get("destination") or not meta.get("created_dir_id"):
            return
        source, parent = Path(meta["original_path"]), Path(meta["destination"]).parent
        if parent.parent != source.parent:
            return
        try:
            if _directory_id(parent) == meta["created_dir_id"]:
                parent.rmdir()
                _sync_dir(parent.parent)
        except (OSError, ValueError):
            pass  # Never remove a replacement or nonempty directory.

    @staticmethod
    def _unlink_private(path):
        # Windows can deny removal of a read-only file. Change mode only
        # when the private file has no other links.
        try:
            path.unlink()
        except PermissionError:
            info = path.stat()
            if os.name != "nt" or info.st_nlink != 1 or info.st_mode & stat.S_IWRITE:
                raise
            os.chmod(path, stat.S_IMODE(info.st_mode) | stat.S_IWRITE)
            path.unlink()

    def _clean_stage(self, meta):
        """Remove only verified private artifacts from terminal records."""
        if not self._stage_owned(meta):
            return
        stage = self._stage(meta)
        try:
            for name, version in ((meta.get("staged_name"), meta.get("after")),
                                  ("discard", meta.get("after")),
                                  ("restore", meta.get("restored"))):
                if name and version and _matches(stage / name, version):
                    self._unlink_private(stage / name)
            before = meta.get("before")
            if (before and _matches(Path(meta["original_path"]), before)
                    and _matches(stage / "previous", before)):
                self._unlink_private(stage / "previous")
            stage.rmdir()
            _sync_dir(stage.parent)
        except OSError:
            pass  # Retain inaccessible or unexpected recovery files.

    def recovery_location(self, meta):
        text = f"Backup: {self._folder(meta['id'])}"
        if meta.get("stage_id") or meta.get("kind") == "output":
            text += f"\nStage: {self._stage(meta)}"
        return text

    def describe(self, meta):
        path = meta["original_path"]
        if meta.get("kind") == "output":
            action = "restore original" if meta["before"] else "remove output"
        elif meta.get("kind") == "directory":
            action = "remove empty directory"
        else:
            action = "restore"
            if meta.get("destination"):
                path += " from " + meta["destination"]
        text = f"{action} {path} ({meta['state']})"
        if meta["state"] == "uncertain":
            text += f". Review the retained files.\n{self.recovery_location(meta)}"
        return text

    def rollback_by_id(self, ident, *, cancelled=lambda: False):
        with self._transaction():
            try:
                meta = self._load(ident)
                if "job_id" not in meta:
                    return f"Review required (legacy): {self._folder(ident)}"
                meta = self._reconcile(meta)
                if not self._parents_match(meta, check_destination=False):
                    raise ValueError("Conflict: a parent path changed.")
                state = meta.get("state")
                if meta.get("kind") == "output" and state in ("committed", "uncertain"):
                    return self._finish_output_undo(meta, cancelled)
                if state != "committed":
                    return f"Review required ({state}): {self._folder(ident)}"
                src = Path(meta["original_path"])
                dst = Path(meta["destination"]) if meta["destination"] else None
                if meta.get("kind") == "directory":
                    if (_directory_id(src) != meta.get("directory_id") or
                            ("directory_mode" in meta and stat.S_IMODE(src.stat().st_mode) != meta["directory_mode"])):
                        raise ValueError(f"Conflict: directory identity or mode changed: {src}")
                    if any(src.iterdir()):
                        return f"Conflict: directory contains files: {src}"
                else:
                    backup = self._verify_backup(meta, meta)
                    if not _absent(src) or (dst and not _matches(dst, meta)):
                        raise ValueError(f"Conflict: file occupied, missing or modified: {src}")
                if cancelled():
                    return "Stopped."
                meta["state"] = "undoing"
                self._save(meta)
                if cancelled():
                    self._reconcile(meta)
                    return "Stopped."
                if not self._parents_match(meta, check_destination=False):
                    raise ValueError(f"Conflict: parent changed: {src}")
                if meta.get("kind") == "directory":
                    if (_directory_id(src) != meta.get("directory_id") or
                            ("directory_mode" in meta and stat.S_IMODE(src.stat().st_mode) != meta["directory_mode"])):
                        raise ValueError(f"Conflict: directory changed: {src}")
                    src.rmdir()
                    _sync_dir(src.parent)
                elif dst:
                    if not _absent(src) or not _matches(dst, meta):
                        raise ValueError(f"Conflict: file changed: {src}")
                    move_exclusive(dst, src)
                    if not _matches(src, meta):
                        raise ValueError(f"Recovery requires inspection: {src}")
                else:
                    # A committed old deletion has no retained original inode.
                    stage = self._stage(meta)
                    stage.mkdir(mode=0o700)
                    meta["stage_id"] = _directory_id(stage)
                    self._save(meta)
                    restored = stage / "restore"
                    backup_version = _fingerprint(self._verify_backup(meta, meta))
                    if backup_version["digest"] != meta["digest"]:
                        raise ValueError(f"Backup changed: {backup}")
                    copy_verified(backup, restored, backup_version)
                    _sync_file(restored)
                    meta["restored"] = _fingerprint(restored)
                    self._save(meta)
                    move_exclusive(restored, src)
                    if not _matches(src, meta["restored"]):
                        raise ValueError(f"Recovery requires inspection: {src}")
                meta["state"] = "undone"
                meta["ended_at"] = datetime.now(timezone.utc).isoformat()
                self._save(meta)
                self._clean_stage(meta)
                self._clean_move_directory(meta)
                return f"Restored: {src}"
            except (ValueError, OSError, RuntimeError) as exc:
                # Retain the exact paths and any displaced data for review.
                try:
                    self._reconcile(self._load(ident))
                except (OSError, ValueError, RuntimeError):
                    pass
                return f"Recovery requires inspection: {exc}. Action {ident}."

    def rollback_last_batch(self):
        batch = self.peek_last_batch()
        return "\n".join(self.rollback_by_id(meta["id"]) for meta in batch) or "Nothing to undo."

    def rollback_last(self):
        return self.rollback_last_batch()

    def cleanup_old(self, days=7):
        with self._transaction():
            cutoff = datetime.now(timezone.utc) - timedelta(days=days)
            for meta in self.list_snapshots():
                if "job_id" not in meta or meta.get("state") not in _TERMINAL:
                    continue
                if datetime.fromisoformat(meta.get("ended_at", meta["timestamp"])) >= cutoff:
                    continue
                self._clean_stage(meta)
                if (meta.get("stage_id") or meta.get("kind") == "output") and not _absent(self._stage(meta)):
                    continue
                folder = self._folder(meta["id"])
                if any(path.name not in ("original", "meta.json") for path in folder.iterdir()):
                    continue  # Preserve unexpected files and incomplete metadata.
                backup = folder / "original"
                if not _absent(backup):
                    expected = meta.get("before") if meta.get("kind") == "output" else meta
                    if not expected or not backup.is_file() or backup.is_symlink():
                        continue
                    if (_digest(backup) != expected.get("digest") or
                            (meta.get("backup") and not _matches(backup, meta["backup"]))):
                        continue
                    try:
                        self._unlink_private(backup)
                    except OSError:
                        continue
                (folder / "meta.json").unlink()
                folder.rmdir()
                _sync_dir(self.root)
