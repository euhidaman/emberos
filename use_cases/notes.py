"""User-approved local notes and temporary update previews."""

import time
from datetime import datetime, timezone
from uuid import uuid4

from emberos.config import ROOT_DIR
from emberos.memory import MemorySource, MAX_RECORD_BYTES, record_size, contains_sensitive
from emberos.policy import APPROVAL_SECONDS, digest


class NotesManager(MemorySource):
    """SQLite notes with source consent and exact replacement checks."""

    def __init__(self, db_path: str = None):
        self._draft = None
        super().__init__(db_path or ROOT_DIR / "data" / "ember.db", "notes", """
            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                tags TEXT DEFAULT ''
            )
        """, ("id", "title", "content", "timestamp", "tags"), ("title", "content", "tags"))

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
        self._rebuild_index()
        if cancelled():
            raise InterruptedError("The note review expired or the task stopped.")
        return self._get(note_id)

    def replace(self, note_id, title, content, tags, *, expected, cancelled=lambda: False):
        """Apply the exact replacement from a consumed registry approval."""
        self.validate_id(note_id)
        replacement = {"title": title, "content": content, "tags": tags}
        self.prune()
        with self._transaction():
            result = self._replace_locked(note_id, replacement, expected, cancelled)
        self.finish_cleanup()
        return result

    def apply_update(self, token):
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
                lambda: time.monotonic() >= draft["expires"])
        self.finish_cleanup()
        return result

    def cancel_update(self):
        with self._lock:
            self._draft = None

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
