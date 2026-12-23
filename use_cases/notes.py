"""User-approved local notes and temporary update previews."""

import json
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from emberos.config import ROOT_DIR
from emberos.memory import (MemorySource, MAX_RECORD_BYTES, MAX_RESULTS, record_size,
                            contains_sensitive, within_retention)
from emberos.policy import APPROVAL_SECONDS, digest, parse_json


class NotesManager(MemorySource):
    """SQLite notes with source consent and exact replacement checks."""

    def __init__(self, db_path: str = None):
        self._draft = None
        self._recovery_review = None
        self._recovery_ready = False
        super().__init__(db_path or ROOT_DIR / "data" / "ember.db", "notes", """
            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                tags TEXT DEFAULT ''
            )
        """, ("id", "title", "content", "timestamp", "tags"), ("title", "content", "tags"))

        # The recovery row belongs to the notes source. Any source revision
        # invalidates it, including changes from a second SQLite connection.
        try:
            with self._transaction():
                self._conn.execute("""
                    CREATE TABLE IF NOT EXISTS note_recovery (
                        slot INTEGER PRIMARY KEY CHECK(slot=1), id TEXT NOT NULL UNIQUE, note_id INTEGER NOT NULL,
                        previous TEXT NOT NULL, previous_timestamp TEXT NOT NULL,
                        previous_digest TEXT NOT NULL, observation TEXT NOT NULL
                    )
                """)
                self._conn.execute("""
                    CREATE TRIGGER IF NOT EXISTS note_recovery_invalidate
                    AFTER UPDATE OF revision ON memory_sources
                    WHEN NEW.source='notes' AND NEW.revision<>OLD.revision
                    BEGIN DELETE FROM note_recovery; END
                """)
                self._conn.execute("""
                    CREATE TRIGGER IF NOT EXISTS note_recovery_cleanup
                    AFTER DELETE ON note_recovery
                    BEGIN
                        UPDATE memory_sources SET cleanup_pending=2 WHERE source='notes';
                    END
                """)
            self._recovery_ready = True
            self.prune()
        except Exception:
            self._conn.close()
            raise

    def _prune(self, cutoff=None):
        removed = super()._prune(cutoff)
        days = self._settings()[1]
        if self._recovery_ready and days:
            cutoff = cutoff or (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
            expired = self._conn.execute("DELETE FROM note_recovery WHERE previous_timestamp < ?", (cutoff,)).rowcount
            if expired:
                self._conn.execute("UPDATE memory_sources SET revision=revision+1 WHERE source='notes'")
        return removed

    @staticmethod
    def _validate(title, content, tags):
        if (not isinstance(title, str) or not title.strip() or len(title) > 4096
                or not isinstance(content, str) or len(content) > 65536
                or not isinstance(tags, list) or len(tags) > 64
                or any(not isinstance(tag, str) or len(tag) > 256 or "," in tag or not tag.strip()
                       for tag in tags)):
            raise ValueError("Invalid note title, content or tags.")
        if any("\x00" in value for value in (title, content, *tags)):
            raise ValueError("A note cannot contain a null character.")
        if (record_size({"title": title, "content": content, "tags": tags}) > MAX_RECORD_BYTES - 1024
                or contains_sensitive(title + ': ' + content, *tags)):
            raise ValueError("The note exceeds the storage limit or contains sensitive data.")

    def _require_consent(self):
        if not self.enabled():
            raise ValueError("Enable consent for saved notes before use.")

    def add(self, title: str, content: str, tags: list[str] = None, *, expected=None,
            cancelled=lambda: False) -> dict:
        tags = [] if tags is None else tags
        self._validate(title, content, tags)
        self.prune()
        with self._transaction():
            self._require_consent()
            self.check_binding(expected)
            if self.count() >= 10000:
                raise ValueError("The note store reached its record limit. Remove old notes first.")
            if cancelled():
                raise InterruptedError("The note review expired or the task stopped.")
            revision = self._settings()[2]
            ts = datetime.now(timezone.utc).isoformat()
            cur = self._conn.execute(
                "INSERT INTO notes (title, content, timestamp, tags) VALUES (?, ?, ?, ?)",
                (title, content, ts, ",".join(tags)))
            self._after_insert(cur.lastrowid, revision)
            if cancelled():
                raise InterruptedError("The note review expired or the task stopped.")
            result = self._get(cur.lastrowid)
        self.finish_cleanup()
        return result

    def _get(self, note_id):
        row = self._conn.execute(
            "SELECT id,title,content,timestamp,tags FROM notes WHERE id=?", (note_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def get_by_id(self, note_id: int) -> dict | None:
        self.prune()
        with self._lock:
            return self._get(note_id)

    def get_recent(self, n: int = 10) -> list[dict]:
        self.prune()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id,title,content,timestamp,tags FROM notes ORDER BY id DESC LIMIT ?",
                (max(0, min(n, 50)),)).fetchall()
            return [self._row_to_dict(row) for row in rows]

    @staticmethod
    def validate_id(note_id):
        if type(note_id) is not int or not 0 < note_id <= 2**63-1:
            raise ValueError("Select an exact note ID.")

    def _observed(self, note_id):
        self._require_consent()
        previous = self._get(note_id)
        if previous is None:
            raise ValueError("The note is unavailable.")
        if not within_retention(previous["timestamp"], self._settings()[1]):
            raise ValueError("The note expired. Select a current record.")
        if record_size(previous) > MAX_RECORD_BYTES:
            raise ValueError("The previous note exceeds the review limit.")
        return previous, digest({"source": self.binding(), "record": previous})

    def observe_update(self, note_id):
        self.validate_id(note_id)
        self.prune()
        with self._transaction():
            return self._observed(note_id)

    def prepare_update(self, note_id, title, content, tags):
        """Keep one exact, expiring replacement in RAM until the user approves it."""
        self._validate(title, content, tags)
        self.validate_id(note_id)
        self.prune()
        with self._transaction():
            previous, observation = self._observed(note_id)
            replacement = {"title": title, "content": content, "tags": list(tags)}
            token = uuid4().hex
            self._draft = {"id": token, "before": previous, "after": replacement,
                           "observation": observation,
                           "expires": time.monotonic() + APPROVAL_SECONDS}
            return {"update_id": token, "before": previous, "after": replacement,
                    "expires_in_seconds": APPROVAL_SECONDS}

    def _replace_locked(self, note_id, replacement, expected, cancelled):
        previous, observation = self._observed(note_id)
        if observation != expected:
            raise ValueError("The note or its source changed. Prepare a new review.")
        self._validate(**replacement)
        if cancelled():
            raise InterruptedError("The note review expired or the task stopped.")
        self._conn.execute(
            "UPDATE notes SET title=?, content=?, tags=?, timestamp=? WHERE id=?",
            (replacement["title"], replacement["content"], ",".join(replacement["tags"]),
             datetime.now(timezone.utc).isoformat(), previous["id"]))
        self._mark_cleanup()
        self._rebuild_index(cancelled=cancelled)
        current, observation = self._observed(note_id)
        # Never retain a second copy of an excluded legacy record.
        if self._recoverable(previous):
            self._conn.execute(
                "INSERT INTO note_recovery VALUES (1, ?, ?, ?, ?, ?, ?)",
                (uuid4().hex, note_id, json.dumps(previous, ensure_ascii=True),
                 previous["timestamp"], digest(previous), observation))
        if cancelled():
            raise InterruptedError("The note review expired or the task stopped.")
        return current

    def replace(self, note_id, title, content, tags, *, expected, cancelled=lambda: False):
        """Apply the exact replacement from a consumed registry approval."""
        self.validate_id(note_id)
        replacement = {"title": title, "content": content, "tags": tags}
        self.prune()
        with self._transaction():
            result = self._replace_locked(note_id, replacement, expected, cancelled)
        self.finish_cleanup()
        return result

    def apply_update(self, token, *, cancelled=lambda: False):
        self.prune()
        with self._transaction():
            draft = self._draft
            if draft is None or token != draft["id"]:
                raise ValueError("The note review expired. Prepare a new review.")
            self._draft = None
            if time.monotonic() >= draft["expires"]:
                raise ValueError("The note review expired. Prepare a new review.")
            result = self._replace_locked(
                draft["before"]["id"], draft["after"], draft["observation"],
                lambda: cancelled() or time.monotonic() >= draft["expires"])
        self.finish_cleanup()
        return result

    def _recoverable(self, record):
        try:
            self._validate(record["title"], record["content"], record["tags"])
            return self._safe_record(record)
        except (KeyError, TypeError, ValueError):
            return False

    def _recovery_record(self):
        row = self._conn.execute(
            "SELECT id, note_id, previous, previous_timestamp, previous_digest, observation FROM note_recovery"
        ).fetchone()
        if row is None:
            return None
        current = self._get(row[1])
        if current is None or not isinstance(row[2], str) or len(row[2]) > MAX_RECORD_BYTES:
            raise ValueError("The note recovery source changed.")
        try:
            observation = digest({"source": self.binding(), "record": current})
        except (TypeError, ValueError):
            raise ValueError("The note recovery source changed.") from None
        if row[5] != observation:
            raise ValueError("The note recovery source changed.")
        try:
            previous = parse_json(row[2])
        except (ValueError, RecursionError):
            raise ValueError("The note recovery record is invalid.") from None
        if (not isinstance(previous, dict) or set(previous) != set(current)
                or type(previous["id"]) is not int or previous["id"] != current["id"]
                or previous["source"] != "notes"
                or previous["timestamp"] != row[3] or digest(previous) != row[4]
                or not self._recoverable(previous)):
            raise ValueError("The note recovery record is invalid.")
        return row[0], current, previous, observation

    def page(self, after=0, limit=MAX_RESULTS, revision=None):
        page = super().page(after, limit, revision)
        if after == 0:
            with self._transaction():
                if page["revision"] != self._settings()[2]:
                    raise ValueError("The source changed. Start inspection or export again.")
                try:
                    recovery = self._recovery_record()
                except ValueError as exc:
                    page["recovery_error"] = str(exc)
                    return page
                if recovery is not None:
                    _, current, previous, observation = recovery
                    page["recovery"] = {"source": "notes", "record_type": "note_recovery",
                                        "note_id": current["id"], "previous": previous,
                                        "observation": observation}
        return page

    def preview_recovery(self):
        self.prune()
        with self._transaction():
            self._recovery_review = None
            self._require_consent()
            recovery = self._recovery_record()
            if recovery is None:
                return {"available": False}
            ident, current, previous, _ = recovery
            token = uuid4().hex
            self._recovery_review = (token, ident, digest(recovery), time.monotonic() + APPROVAL_SECONDS)
            return {"available": True, "recovery_id": token, "before": current,
                    "after": previous, "expires_in_seconds": APPROVAL_SECONDS}

    def restore_update(self, token, *, cancelled=lambda: False):
        self.prune()
        with self._transaction():
            review = self._recovery_review
            if review is None or token != review[0]:
                raise ValueError("The note recovery review expired. Prepare a new review.")
            self._recovery_review = None
            self._require_consent()
            recovery = self._recovery_record()
            if recovery is None or (recovery[0], digest(recovery)) != review[1:3]:
                raise ValueError("The note recovery source changed. Prepare a new review.")
            _, current, previous, _ = recovery
            replacement = {key: previous[key] for key in ("title", "content", "tags")}
            self._validate(**replacement)
            if cancelled() or time.monotonic() >= review[3]:
                raise ValueError("The note recovery review expired or the task stopped.")
            self._conn.execute("UPDATE notes SET title=?,content=?,tags=?,timestamp=? WHERE id=?",
                               (previous["title"], previous["content"], ",".join(previous["tags"]),
                                previous["timestamp"], current["id"]))
            self._mark_cleanup()
            self._rebuild_index(cancelled=lambda: cancelled() or time.monotonic() >= review[3])
            if cancelled() or time.monotonic() >= review[3]:
                raise ValueError("The note recovery review expired or the task stopped.")
            restored = self._get(current["id"])
        self.finish_cleanup()
        return restored

    def cancel_update(self):
        with self._lock:
            self._draft = None
            self._recovery_review = None

    def set_consent(self, enabled):
        self.cancel_update()
        return super().set_consent(enabled)

    def set_retention(self, days):
        self.cancel_update()
        return super().set_retention(days)

    def remove_all(self):
        self.cancel_update()
        return super().remove_all()

    def update_tags(self, note_id: int, tags: list[str]):
        self.prune()
        with self._transaction():
            self._require_consent()
            previous = self._get(note_id)
            if previous is None:
                return
            self._validate(previous["title"], previous["content"], tags)
            self._conn.execute("UPDATE notes SET tags=?, timestamp=? WHERE id=?",
                               (",".join(tags), datetime.now(timezone.utc).isoformat(), note_id))
            self._draft = None
            self._mark_cleanup()
            self._rebuild_index()
        self.finish_cleanup()

    def delete(self, note_id: int) -> bool:
        with self._transaction():
            removed = self._conn.execute("DELETE FROM notes WHERE id=?", (note_id,)).rowcount
            if removed:
                self._draft = None
                self._mark_cleanup()
                self._rebuild_index()
        self.finish_cleanup()
        return bool(removed)

    def count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]

    def close(self):
        self.cancel_update()
        super().close()

    @staticmethod
    def _row_to_dict(row) -> dict:
        return {"source": "notes", "id": row[0], "title": row[1], "content": row[2],
                "timestamp": row[3], "tags": row[4].split(",") if row[4] else []}
