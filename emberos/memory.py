"""Local SQLite records and bounded model context."""

import json
from collections import deque
import os
import re
import stat
import logging
from contextlib import closing, contextmanager
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from uuid import UUID

from emberos.config import ROOT_DIR
from emberos.policy import digest

MAX_RECORD_BYTES = 128 * 1024
MAX_PAGE_BYTES = 512 * 1024
MAX_LEGACY_RECORD_BYTES = 16 * 1024 * 1024
MAX_RESULTS = 50
MAX_RETENTION_DAYS = 36500

# These patterns protect stored data. They do not select operations or intents.
SECRET_PATTERN = re.compile(
    r"""(?ix)
    -----BEGIN[ ](?:[A-Z0-9]+[ ])*PRIVATE[ ]KEY-----
    |\b(?:password|passphrase|passwd|api[ _-]?key|access[ _-]?token|refresh[ _-]?token|
         client[ _-]?secret|secret[ _-]?key|authorization|social[ _-]?security[ _-]?number|
         passport[ _-]?number|bank[ _-]?account|credit[ _-]?card[ _-]?number)["'\\]*\s*(?:[:=]|\bis\b)\s*\S
    |\bBearer\s+[A-Za-z0-9._~+/=-]{8,}
    |\b(?:hf_|gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{12,}
    |://[^\s/:@]{1,256}:[^\s/@]{1,1024}@
    |(?<![A-Z0-9._%+-])[A-Z0-9._%+-]{1,64}@[A-Z0-9.-]{1,253}\.[A-Z]{2,63}\b
    |\b\d{3}-\d{2}-\d{4}\b
    """)
# The payment card check uses a checksum to avoid treating every long number as a card.
CARD_PATTERN = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def contains_sensitive(*values):
    for value in values:
        if not value:
            continue
        if SECRET_PATTERN.search(value):
            return True
        for match in CARD_PATTERN.finditer(value):
            digits = [int(char) for char in match[0] if char.isdigit()]
            if not 13 <= len(digits) <= 19:
                continue
            total = sum(digit if index % 2 == 0 else digit * 2 - (9 if digit > 4 else 0)
                        for index, digit in enumerate(reversed(digits)))
            if total % 10 == 0:
                return True
    return False


def record_size(record):
    return len(json.dumps(record, ensure_ascii=True).encode("ascii"))


def _retention_cutoff(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def within_retention(timestamp, days):
    if not isinstance(timestamp, str) or type(days) is not int or not 0 <= days <= MAX_RETENTION_DAYS:
        return False
    if not days:
        return True
    try:
        saved = datetime.fromisoformat(timestamp)
    except ValueError:
        return False
    return saved.tzinfo is not None and saved >= datetime.now(timezone.utc) - timedelta(days=days)


def memory_connection(path):
    path = Path(path)
    if path.resolve() != path.absolute():
        raise ValueError("Select a resolved memory database path.")
    path.parent.mkdir(parents=True, exist_ok=True)
    # SQLite follows links. Reject them before SQLite opens its files.
    for item in (path, *(Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        if not os.path.lexists(item):
            continue
        info = item.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("The memory database path is redirected or has multiple links.")
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    if os.name != "nt":
        path.chmod(0o600)
    conn = sqlite3.connect(str(path), timeout=2, check_same_thread=False, cached_statements=0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA secure_delete=ON")
    except Exception:
        conn.close()
        raise
    return conn


class MemorySource:
    """One consent scope, with a derived FTS index and bounded manual export."""

    def __init__(self, path, source, schema, columns, searchable):
        self.source = source
        self.columns = columns
        self.searchable = searchable
        self.index = source + "_fts"
        self._conn = memory_connection(path)
        self._lock = threading.RLock()
        try:
            with self._transaction():
                self._conn.execute(schema)
                self._conn.execute("""
                    CREATE TABLE IF NOT EXISTS memory_sources (
                        source TEXT PRIMARY KEY,
                        enabled INTEGER NOT NULL DEFAULT 0,
                        retention_days INTEGER NOT NULL DEFAULT 0,
                        revision INTEGER NOT NULL DEFAULT 0,
                        index_revision INTEGER NOT NULL DEFAULT -1,
                        cleanup_pending INTEGER NOT NULL DEFAULT 0
                    )
                """)
                settings_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(memory_sources)")}
                if "cleanup_pending" not in settings_columns:
                    self._conn.execute("ALTER TABLE memory_sources ADD COLUMN cleanup_pending INTEGER NOT NULL DEFAULT 0")
                self._conn.execute("INSERT OR IGNORE INTO memory_sources(source) VALUES (?)", (source,))
                # Detect changes from other SQLite connections, including legacy clients.
                for verb in ("INSERT", "UPDATE", "DELETE"):
                    self._conn.execute(f"""
                        CREATE TRIGGER IF NOT EXISTS memory_{source}_{verb.lower()}
                        AFTER {verb} ON {source} BEGIN
                            UPDATE memory_sources SET revision = revision + 1 WHERE source = '{source}';
                        END
                    """)
                self._conn.execute(f"CREATE INDEX IF NOT EXISTS memory_{source}_time ON {source}(timestamp)")
            self.fts_available = self._check_fts()
            self.prune()
        except Exception:
            self._conn.close()
            raise

    @contextmanager
    def _transaction(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    @contextmanager
    def _suggestion_snapshot(self):
        """Read committed source data without a writer lock or a busy wait."""
        if not self._lock.acquire(blocking=False):
            raise ValueError("The selected source is unavailable.")
        try:
            if self._conn.in_transaction:
                raise ValueError("The selected source is unavailable.")
            timeout = self._conn.execute("PRAGMA busy_timeout").fetchone()[0]
            self._conn.execute("PRAGMA busy_timeout=0")
            try:
                self._conn.execute("BEGIN")
                try:
                    yield
                finally:
                    self._conn.rollback()
            finally:
                self._conn.execute(f"PRAGMA busy_timeout={timeout}")
        finally:
            self._lock.release()

    def _check_fts(self):
        try:
            self._conn.execute("CREATE VIRTUAL TABLE temp.emberos_fts_probe USING fts5(content)")
            self._conn.execute("DROP TABLE temp.emberos_fts_probe")
            return True
        except sqlite3.OperationalError:
            return False

    def _settings(self):
        return self._conn.execute(
            "SELECT enabled, retention_days, revision, index_revision FROM memory_sources WHERE source=?",
            (self.source,)).fetchone()

    def enabled(self):
        with self._lock:
            return self.fts_available and bool(self._settings()[0])

    def binding(self):
        with self._lock:
            enabled, _, revision, _ = self._settings()
            return {"source": self.source, "enabled": bool(enabled), "revision": revision}

    def status(self):
        self.prune()
        with self._lock:
            enabled, days, revision, indexed = self._settings()
            count = self._conn.execute(f"SELECT COUNT(*) FROM {self.source}").fetchone()[0]
            searchable = None
            if self.fts_available and enabled and indexed == revision and self._index_exists():
                searchable = self._conn.execute(f"SELECT COUNT(*) FROM {self.index}").fetchone()[0]
            return {"source": self.source, "enabled": bool(enabled), "retention_days": days,
                    "revision": revision, "search_available": self.fts_available,
                    "cleanup_pending": bool(self._cleanup_state()),
                    "records": count, "searchable_records": searchable}

    def _index_exists(self):
        return self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (self.index,)).fetchone() is not None

    def _drop_index(self):
        if self._index_exists():
            self._mark_cleanup(vacuum=not self.fts_available)
            if self.fts_available:
                self._conn.execute(f"DROP TABLE {self.index}")
        self._conn.execute("UPDATE memory_sources SET index_revision=-1 WHERE source=?", (self.source,))

    def _safe_record(self, record):
        values = [value for value in record.values() if isinstance(value, str)]
        if isinstance(record.get("tags"), list):
            values.extend(record["tags"])
        if sum(map(len, values)) > MAX_RECORD_BYTES or record_size(record) > MAX_RECORD_BYTES:
            return False
        if isinstance(record.get("tags"), list):
            values.append(record["title"] + ": " + record["content"])
        return not any("\x00" in value for value in values) and not contains_sensitive(*values)

    def _index_row(self, row):
        record = self._row_to_dict(row)
        if self._safe_record(record):
            fields = ", ".join(self.searchable)
            values = [row[self.columns.index(field)] for field in self.searchable]
            placeholders = ", ".join("?" for _ in range(len(values) + 1))
            self._conn.execute(f"INSERT INTO {self.index}(rowid, {fields}) VALUES ({placeholders})",
                               (record["id"], *values))

    def _index_current(self):
        self._conn.execute(
            "UPDATE memory_sources SET index_revision=revision WHERE source=?", (self.source,))

    def _rebuild_index(self, *, cancelled=lambda: False):
        self._drop_index()
        if not self.fts_available or not self._settings()[0]:
            return
        fields = ", ".join(self.searchable)
        self._conn.execute(f"CREATE VIRTUAL TABLE {self.index} USING fts5({fields})")
        for row in self._conn.execute(f"SELECT {', '.join(self.columns)} FROM {self.source} ORDER BY id"):
            if cancelled():
                raise InterruptedError("The memory update stopped.")
            self._index_row(row)
        self._index_current()

    def _ensure_index(self):
        _, _, revision, indexed = self._settings()
        if revision != indexed or not self._index_exists():
            self._rebuild_index()

    def _after_insert(self, row_id, revision_before):
        _, _, _, indexed = self._settings()
        if indexed != revision_before or not self._index_exists():
            self._rebuild_index()
        else:
            row = self._conn.execute(
                f"SELECT {', '.join(self.columns)} FROM {self.source} WHERE id=?", (row_id,)).fetchone()
            self._index_row(row)
            self._index_current()

    def _mark_cleanup(self, *, vacuum=False):
        self._conn.execute(
            "UPDATE memory_sources SET cleanup_pending=MAX(cleanup_pending, ?) WHERE source=?",
            (2 if vacuum else 1, self.source))

    def _cleanup_state(self):
        return self._conn.execute(
            "SELECT cleanup_pending FROM memory_sources WHERE source=?", (self.source,)).fetchone()[0]

    def finish_cleanup(self, *, strict=False):
        """Resume page cleanup after a crash or an active external reader."""
        with self._lock:
            pending = self._cleanup_state()
            if not pending:
                return True
            if not self.fts_available and self._index_exists():
                if strict:
                    raise ValueError("SQLite FTS5 is unavailable. Index removal is pending.")
                return False
            revision = self._settings()[2]
            try:
                if pending == 2:
                    # Remove free pages left by builds without secure_delete.
                    self._conn.execute("VACUUM")
                busy, _, _ = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if busy:
                    raise sqlite3.OperationalError("SQLite reader is active.")
                with self._transaction():
                    self._conn.execute(
                        "UPDATE memory_sources SET cleanup_pending=0 WHERE source=? "
                        "AND cleanup_pending=? AND revision=?", (self.source, pending, revision))
                if not self._cleanup_state():
                    return True
                if strict:
                    raise ValueError("Database page cleanup is pending. Retry the memory control.")
                return False
            except (OSError, sqlite3.Error):
                if strict:
                    raise ValueError("Records changed. Database page cleanup is pending. Close readers and retry.") from None
                return False

    def set_consent(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Select a valid source consent.")
        if enabled and not self.fts_available:
            raise ValueError("SQLite FTS5 is unavailable. Source consent cannot be enabled.")
        with self._transaction():
            self._conn.execute(
                "UPDATE memory_sources SET enabled=?, revision=revision+1 WHERE source=?",
                (int(enabled), self.source))
            self._prune()
            self._rebuild_index()
        self.finish_cleanup(strict=not enabled)
        return self.status()

    def set_retention(self, days):
        if type(days) is not int or not 0 <= days <= MAX_RETENTION_DAYS:
            raise ValueError("Select retention from 0 to 36500 days.")
        with self._transaction():
            self._conn.execute(
                "UPDATE memory_sources SET retention_days=?, revision=revision+1 WHERE source=?",
                (days, self.source))
            self._prune()
            self._rebuild_index()
            if days:
                self._mark_cleanup(vacuum=True)
        self.finish_cleanup(strict=True)
        return self.status()

    def _prune(self, cutoff=None):
        days = self._settings()[1]
        if not days:
            return 0
        if cutoff is None:
            cutoff = _retention_cutoff(days)
        removed = self._conn.execute(
            f"DELETE FROM {self.source} WHERE timestamp < ?", (cutoff,)).rowcount
        if removed:
            self._mark_cleanup()
        return removed

    def prune(self):
        with self._lock:
            if not self._settings()[1] and not self._cleanup_state():
                return 0
        with self._transaction():
            removed = self._prune()
            enabled, _, revision, indexed = self._settings()
            # A compatible SQLite build can finish index cleanup after an earlier
            # revocation or retention operation on a build without FTS5.
            if removed or (self._cleanup_state() and self.fts_available
                           and self._index_exists() and (not enabled or revision != indexed)):
                self._rebuild_index()
        self.finish_cleanup()
        return removed

    @staticmethod
    def validate_search(query, limit):
        if (not isinstance(query, str) or not query.strip() or "\x00" in query
                or len(query.encode("utf-8")) > 1024
                or type(limit) is not int or not 1 <= limit <= MAX_RESULTS):
            raise ValueError("Use a search string of at most 1024 bytes and a limit from 1 to 50.")

    def check_binding(self, expected):
        if expected is not None and digest(self.binding()) != expected:
            raise ValueError("The memory source changed. Request a new review.")

    def search(self, query, limit=10, *, expected=None):
        self.validate_search(query, limit)
        self.prune()
        with self._transaction():
            if not self.enabled():
                raise ValueError("Enable consent for this source and check SQLite FTS5.")
            self.check_binding(expected)
            self._ensure_index()
            # The search field is literal text. FTS operators cannot modify the query.
            literal = '"' + query.replace('"', '""') + '"'
            fields = ", ".join(f"r.{field}" for field in self.columns)
            statement = (f"SELECT {fields} FROM {self.index} JOIN {self.source} r ON r.id={self.index}.rowid "
                         f"WHERE {self.index} MATCH ? ORDER BY rank, r.id DESC LIMIT ?")
            records = [self._row_to_dict(row) for row in self._conn.execute(statement, (literal, limit))]
            if any(not self._safe_record(record) for record in records):
                self._rebuild_index()
                records = [self._row_to_dict(row) for row in self._conn.execute(statement, (literal, limit))]
            if record_size(records) > MAX_PAGE_BYTES:
                raise ValueError("Search results exceed the display limit. Select a smaller limit.")
        self.finish_cleanup()
        return records

    def suggestion_current(self, record_id, binding):
        """Check the saved record during inference and before disclosure."""
        try:
            with self._suggestion_snapshot():
                settings = self._settings()
                if settings is None or not self.fts_available:
                    return False
                enabled, days, revision, _ = settings
                if enabled != 1 or binding != {"source": self.source, "enabled": True, "revision": revision}:
                    return False
                row = self._conn.execute(
                    f"SELECT timestamp FROM {self.source} WHERE id=? AND length(CAST(timestamp AS BLOB))<=64",
                    (record_id,)).fetchone()
                return row is not None and within_retention(row[0], days)
        except (OSError, ValueError, sqlite3.Error):
            return False

    def suggestion_source(self, record_id, *, recheck=False):
        """Read one eligible persisted record and its consent version."""
        if type(record_id) is not int or not 0 < record_id <= 2**63-1:
            raise ValueError("Select an exact record ID.")
        if not recheck:
            self.prune()
        # An active suggestion can exclude expired data even if retention
        # cleanup is blocked. Normal memory operations retry that cleanup.
        with (self._suggestion_snapshot() if recheck else self._transaction()):
            settings = self._settings()
            if settings is None or not self.fts_available or settings[0] != 1:
                raise ValueError("Enable consent for the selected memory source.")
            # Reject oversized legacy rows before they enter model context.
            size = " + ".join(f"COALESCE(length(CAST({field} AS BLOB)), 0)" for field in self.columns)
            row = self._conn.execute(
                f"SELECT {', '.join(self.columns)} FROM {self.source} WHERE id=? AND {size}<=?",
                (record_id, MAX_RECORD_BYTES)).fetchone()
            if row is None:
                raise ValueError("The selected record is unavailable or exceeds the review limit.")
            if not within_retention(row[self.columns.index("timestamp")], settings[1]):
                raise ValueError("The selected record expired or has an invalid date.")
            try:
                record = self._row_to_dict(row)
                eligible = self._safe_record(record)
            except (TypeError, ValueError):
                eligible = False
            if not eligible:
                raise ValueError("The record contains excluded data or exceeds the review limit.")
            binding = self.binding()
            return record, binding, digest({"source": binding, "record": record})

    def page(self, after=0, limit=MAX_RESULTS, revision=None):
        if (type(after) is not int or not 0 <= after <= 2**63-1
                or type(limit) is not int or not 1 <= limit <= MAX_RESULTS
                or revision is not None and (type(revision) is not int or revision < 0)):
            raise ValueError("Invalid memory page.")
        self.prune()
        with self._transaction():
            current = self._settings()[2]
            if revision is not None and revision != current:
                raise ValueError("The source changed. Start inspection or export again.")
            rows = self._conn.execute(
                f"SELECT {', '.join(self.columns)} FROM {self.source} WHERE id>? ORDER BY id LIMIT ?",
                (after, limit + 1))
            records = []
            remaining = MAX_PAGE_BYTES
            more = False
            for row in rows:
                record = self._row_to_dict(row)
                size = record_size(record) + 2
                if len(records) == limit or (records and size > remaining):
                    more = True
                    break
                if size > MAX_LEGACY_RECORD_BYTES:
                    raise ValueError("A retained record exceeds the 16 MiB export limit. Inspect it in the local database.")
                records.append(record)
                remaining -= size
            return {"source": self.source, "revision": current, "records": records,
                    "next": records[-1]["id"] if more else None}

    def remove_all(self):
        with self._transaction():
            removed = self._conn.execute(f"DELETE FROM {self.source}").rowcount
            self._conn.execute(
                "UPDATE memory_sources SET enabled=0, revision=revision+1 WHERE source=?", (self.source,))
            self._drop_index()
            self._mark_cleanup(vacuum=True)
        if not self.finish_cleanup(strict=True):
            raise ValueError("Database page cleanup is pending. Retry removal.")
        return removed

    def close(self):
        with self._lock:
            self._conn.close()


class ConversationStore(MemorySource):
    """Consent-controlled conversation records and bounded session memory."""

    def __init__(self, db_path: str):
        self._volatile = deque(maxlen=24)
        self._volatile_lost = set()
        self._private_sessions = set()
        self._volatile_sequence = 0
        self._current_session = None
        super().__init__(db_path, "conversations", """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tool_calls TEXT,
                context_snapshot TEXT,
                is_summary INTEGER DEFAULT 0
            )
        """, ("id", "session_id", "timestamp", "role", "content", "tool_calls",
              "context_snapshot", "is_summary"), ("content",))
        with self._transaction():
            self._conn.execute("""CREATE TABLE IF NOT EXISTS memory_maintenance (
                id INTEGER PRIMARY KEY CHECK(id=1), legacy_cleanup_pending INTEGER NOT NULL DEFAULT 0
            )""")
            self._conn.execute("INSERT OR IGNORE INTO memory_maintenance(id) VALUES (1)")

    def legacy_cleanup_pending(self):
        with self._lock:
            return bool(self._conn.execute(
                "SELECT legacy_cleanup_pending FROM memory_maintenance WHERE id=1").fetchone()[0])

    def set_legacy_cleanup_pending(self, pending):
        with self._transaction():
            self._conn.execute("UPDATE memory_maintenance SET legacy_cleanup_pending=? WHERE id=1",
                               (int(pending),))

    def make_private(self, session_id):
        with self._lock:
            self._private_sessions.add(session_id)

    def begin_session(self, session_id):
        with self._lock:
            self._current_session = session_id
            self._private_sessions.clear()
            self._volatile_lost.clear()

    def _mark_lost(self, session_ids):
        active = {row["session_id"] for row in self._volatile}
        active.add(self._current_session)
        self._volatile_lost.intersection_update(active)
        self._volatile_lost.update(session_id for session_id in session_ids if session_id in active)

    def clear_volatile(self):
        with self._lock:
            self._volatile.clear()
            self._volatile_lost.clear()
            self._private_sessions.clear()

    def _prune(self):
        days = self._settings()[1]
        if not days:
            return 0
        cutoff = _retention_cutoff(days)
        self._mark_lost(row[0] for row in self._conn.execute(
            "SELECT DISTINCT session_id FROM conversations WHERE timestamp < ?", (cutoff,)))
        return super()._prune(cutoff)

    def add(self, session_id: str, role: str, content: str,
            tool_calls: Optional[str] = None, context_snapshot: Optional[str] = None,
            is_summary: bool = False, *, volatile=False) -> int:
        self.prune()
        with self._transaction():
            self._current_session = session_id
            active = {row["session_id"] for row in self._volatile}
            active.add(session_id)
            self._private_sessions.intersection_update(active)
            self._volatile_lost.intersection_update(active)
            ts = datetime.now(timezone.utc).isoformat()
            record = self._row_to_dict((0, session_id, ts, role, content,
                                        tool_calls, context_snapshot, is_summary))
            if not self._safe_record(record):
                self._private_sessions.add(session_id)
            if volatile or not self.enabled() or session_id in self._private_sessions:
                self._private_sessions.add(session_id)
                total = sum(len(value.encode("utf-8")) for value in
                            (content, tool_calls or "", context_snapshot or ""))
                if total > 1024 * 1024:
                    self._volatile_lost.add(session_id)
                    return 0
                if len(self._volatile) == self._volatile.maxlen:
                    self._volatile_lost.add(self._volatile[0]["session_id"])
                row = self._conn.execute(
                    "SELECT seq FROM sqlite_sequence WHERE name = 'conversations'").fetchone()
                self._volatile_sequence += 1
                sequence = self._volatile_sequence
                record["id"] = -sequence
                record["_order"] = (row[0] if row else 0, sequence)
                self._volatile.append(record)
                return record["id"]
            revision = self._settings()[2]
            cur = self._conn.execute(
                "INSERT INTO conversations (session_id,timestamp,role,content,tool_calls,context_snapshot,is_summary) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, ts, role, content, tool_calls, context_snapshot, is_summary))
            self._after_insert(cur.lastrowid, revision)
            return cur.lastrowid

    def suggestion_source(self, record_id, *, recheck=False):
        record, binding, observation = super().suggestion_source(record_id, recheck=recheck)
        if (record["role"] not in ("user", "assistant") or record["is_summary"]
                or record["tool_calls"] is not None or record["context_snapshot"] is not None):
            raise ValueError("Select an ordinary saved text record.")
        return record, binding, observation

    def get_recent(self, session_id: Optional[str], n: int = 50) -> list[dict]:
        self.prune()
        with self._lock:
            if n <= 0:
                return []
            query = ("SELECT id, session_id, timestamp, role, content, tool_calls, context_snapshot, is_summary "
                     "FROM conversations ")
            if session_id is None:
                rows = self._conn.execute(query + "ORDER BY id DESC LIMIT ?", (n,)).fetchall()
            else:
                rows = self._conn.execute(query + "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                                          (session_id, n)).fetchall() if self.enabled() else []
            records = [self._row_to_dict(row) for row in rows]
            records.extend(row.copy() for row in self._volatile
                           if session_id is None or row["session_id"] == session_id)
            records = sorted(records, key=lambda row: row.get("_order", (row["id"], 0)))[-n:]
            for record in records:
                record.pop("_order", None)
            return records

    def history_lost(self, session_id):
        with self._lock:
            return session_id in self._volatile_lost

    def get_all_sessions(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT DISTINCT session_id FROM conversations").fetchall()
            return sorted({r[0] for r in rows} | {row["session_id"] for row in self._volatile})

    def get_session_count(self, session_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM conversations WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            return row[0] + sum(record["session_id"] == session_id for record in self._volatile)

    def mark_as_summarized(self, row_ids: list[int]):
        if not row_ids:
            return
        with self._transaction():
            removed = set(row_ids)
            for row in self._volatile:
                if row["id"] in removed:
                    self._volatile_lost.add(row["session_id"])
            self._volatile = deque((row for row in self._volatile if row["id"] not in removed),
                                   maxlen=self._volatile.maxlen)
            placeholders = ",".join("?" for _ in row_ids)
            self._mark_lost(row[0] for row in self._conn.execute(
                f"SELECT session_id FROM conversations WHERE id IN ({placeholders})", row_ids))
            if self._conn.execute(f"DELETE FROM conversations WHERE id IN ({placeholders})", row_ids).rowcount:
                self._mark_cleanup()
                self._rebuild_index()
        self.finish_cleanup()

    def search_keyword(self, query: str, limit: int = 10) -> list[dict]:
        return self.search(query, limit)

    def enforce_max(self, max_total: int = 10000):
        if type(max_total) is not int or max_total < 0:
            raise ValueError("Invalid conversation retention limit.")
        with self._transaction():
            count = self._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            if count > max_total:
                self._mark_lost(row[0] for row in self._conn.execute(
                    "SELECT session_id FROM conversations ORDER BY id ASC LIMIT ?", (count - max_total,)))
                self._conn.execute(
                    "DELETE FROM conversations WHERE id IN "
                    "(SELECT id FROM conversations ORDER BY id ASC LIMIT ?)", (count - max_total,))
                self._mark_cleanup()
                self._rebuild_index()
        self.finish_cleanup()

    def remove_all(self):
        self.clear_volatile()
        return super().remove_all()

    def close(self):
        self.clear_volatile()
        super().close()

    @staticmethod
    def _row_to_dict(row) -> dict:
        return {
            "source": "conversations",
            "id": row[0], "session_id": row[1], "timestamp": row[2], "role": row[3],
            "content": row[4], "tool_calls": row[5], "context_snapshot": row[6],
            "is_summary": bool(row[7]),
        }

def export_memory_pages(fetch_page, destination):
    """Export one source revision to a new user-selected file."""
    destination = Path(destination)
    fd = None
    identity = None
    try:
        fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
        identity = os.fstat(fd)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as writer:
            fd = None
            after, revision, count = 0, None, 0
            while True:
                page = fetch_page(after, revision)
                revision = page["revision"]
                for row in page["records"]:
                    writer.write(json.dumps(row, ensure_ascii=True) + "\n")
                    count += 1
                if "recovery_error" in page:
                    raise ValueError(page["recovery_error"])
                if "recovery" in page:
                    writer.write(json.dumps(page["recovery"], ensure_ascii=True) + "\n")
                    count += 1
                after = page["next"]
                if after is None:
                    break
            writer.flush()
            os.fsync(writer.fileno())
            if not os.path.samestat(identity, destination.lstat()):
                raise ValueError("The export destination changed.")
        return count
    except BaseException:
        if fd is not None:
            os.close(fd)
        if identity is not None:
            try:
                if os.path.samestat(identity, destination.lstat()):
                    destination.unlink()
            except OSError:
                raise ValueError("Export failed. Remove the incomplete export file.") from None
        raise



class MemoryArtifacts:
    """Known legacy copies of memory data. No document or model scans."""

    def __init__(self, config, root=ROOT_DIR):
        self.database = config.abs_memory_db_path
        self.vector_path = config.abs_vector_store_path
        self.history_path = root / "data" / "cli_history"
        log_files = {root / "logs" / "emberos.log"}
        self.logs = {path.with_name(path.name + suffix) for path in log_files
                     for suffix in ("", ".1", ".2", ".3")}
        if root == ROOT_DIR and os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            launcher_logs = Path(os.environ["LOCALAPPDATA"]) / "EmberOS" / "logs"
            self.logs.update(launcher_logs / name for name in ("launcher.log", "backend-startup.log"))

    def protected_paths(self):
        return (self.database, *(Path(str(self.database) + suffix) for suffix in ("-wal", "-shm", "-journal")),
                self.vector_path, self.history_path, *sorted(self.logs))

    @staticmethod
    def _ordinary(path, *, directory=False):
        info = path.lstat()
        test = stat.S_ISDIR if directory else stat.S_ISREG
        if (not test(info.st_mode) or (not directory and info.st_nlink != 1)
                or path.resolve() != path.absolute()
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("A legacy memory path is redirected or shared. Review the configured paths.")
        return info

    def _vector_entries(self):
        root = self.vector_path
        if not os.path.lexists(root):
            return [], []
        self._ordinary(root, directory=True)
        database = root / "chroma.sqlite3"
        if not os.path.lexists(database):
            if next(root.iterdir(), None) is None:
                return [], []
            raise ValueError("The legacy vector directory is unrecognized. Review it before removal.")
        self._ordinary(database)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(database) + suffix)
            if os.path.lexists(sidecar):
                self._ordinary(sidecar)
        try:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                conn.execute("PRAGMA trusted_schema=OFF")
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collections'").fetchone():
                    raise sqlite3.OperationalError("Missing collection table.")
                names = conn.execute("SELECT substr(name,1,64) FROM collections LIMIT 2").fetchall()
        except sqlite3.Error:
            raise ValueError("The legacy vector database schema is unrecognized.") from None
        if names != [("ember_conversations",)]:
            raise ValueError("The legacy vector database can contain other collections. Review it before removal.")
        files, directories = [], []
        database_names = {"chroma.sqlite3", "chroma.sqlite3-wal", "chroma.sqlite3-shm", "chroma.sqlite3-journal"}
        segment_names = {"header.bin", "data_level0.bin", "length.bin", "link_lists.bin", "index_metadata.pickle"}
        for entry in root.iterdir():
            if len(files) + len(directories) >= 4096:
                raise ValueError("The legacy vector directory exceeds the removal limit.")
            if entry.name in database_names:
                self._ordinary(entry)
                files.append(entry)
                continue
            try:
                UUID(entry.name)
            except ValueError:
                raise ValueError("The legacy vector directory contains unrecognized data.") from None
            self._ordinary(entry, directory=True)
            directories.append(entry)
            for file in entry.iterdir():
                if file.name not in segment_names:
                    raise ValueError("A legacy vector segment contains unrecognized data.")
                self._ordinary(file)
                files.append(file)
        return files, [*directories, root]

    def _truncate(self, path):
        if not os.path.lexists(path):
            return
        before = self._ordinary(path)
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
        try:
            current = os.fstat(fd)
            if (not os.path.samestat(before, current) or current.st_nlink != 1
                    or not os.path.samestat(current, path.lstat())):
                raise ValueError("A legacy memory file changed. Retry removal.")
            os.ftruncate(fd, 0)
            os.fsync(fd)
        finally:
            os.close(fd)

    def remove(self):
        # Validate the exact layout before removing any legacy vector files.
        files, directories = self._vector_entries()
        candidates = [self.history_path, *sorted(self.logs)]
        for path in candidates:
            if os.path.lexists(path):
                self._ordinary(path)
        # The user can configure paths. Never remove a live database or its sidecars.
        database = self.database.resolve()
        for path in (*files, *candidates):
            if path.resolve() in {database, *(Path(str(database) + suffix) for suffix in ("-wal", "-shm", "-journal"))}:
                raise ValueError("The configured legacy memory paths overlap the database.")
        # Keep the collection database until its segment files are gone.
        metadata = self.vector_path / "chroma.sqlite3"
        for path in files:
            if path.parent != self.vector_path:
                self._ordinary(path)
                path.unlink()
        for path in directories:
            if path != self.vector_path:
                self._ordinary(path, directory=True)
                path.rmdir()
        for path in files:
            if path.parent == self.vector_path and path != metadata:
                self._ordinary(path)
                path.unlink()
        if metadata in files:
            self._ordinary(metadata)
            metadata.unlink()
        if self.vector_path in directories:
            self._ordinary(self.vector_path, directory=True)
            self.vector_path.rmdir()
        # Hold the service log lock across the base file and all rotations.
        handlers = [handler for handler in logging.getLogger().handlers
                    if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) in self.logs]
        for handler in handlers:
            handler.acquire()
        try:
            for handler in handlers:
                handler.flush()
            for path in candidates:
                self._truncate(path)
        finally:
            for handler in reversed(handlers):
                handler.release()



class VectorStore:
    """The embedding capability requires its own verified offline catalog."""

    def __init__(self, vector_path: str, cache_dir: str = "data/models/sentence_transformer", *, model_path: str):
        from emberos.model_catalog import ModelError
        raise ModelError("No verified local embedding catalog is available. SQLite remains active.")


class ContextWindowManager:
    """Build bounded model context from intact local history records."""

    def __init__(self, config, conv_store):
        self.config = config
        self.conv_store = conv_store

    def get_messages_for_llm(self, session_id, system_prompt, request, output_tokens):
        from emberos.model_http import completion_payload
        from emberos.model_packs import ModelError

        config = self.config
        if (type(config.max_context_tokens) is not int or config.max_context_tokens <= 0
                or type(config.turns_to_keep_verbatim) is not int
                or config.turns_to_keep_verbatim < 0):
            raise ModelError("Invalid local context limit.")
        context = min(config.context_size, config.max_context_tokens + output_tokens)
        count = self.conv_store.get_session_count(session_id)
        history = self.conv_store.get_recent(
            session_id, n=min(12, config.turns_to_keep_verbatim * 2))
        system = {"role": "system", "content": system_prompt}
        if isinstance(request, str):
            request = {"request": request}

        def messages(records):
            data = {"history": records, "history_complete": len(records) == count and not self.conv_store.history_lost(session_id),
                    "latest": request}
            return [system, {"role": "user", "content": json.dumps(
                data, ensure_ascii=False, separators=(",", ":"))}]

        completion_payload(messages([]), 0, output_tokens, context)
        prior = []
        for row in reversed(history):
            role = row["role"]
            # Prior builds used tool_result for status text, including failures.
            if role == "tool_result" and not row["tool_calls"]:
                role = "status"
            record = {"history_role": role, "data": row["content"]}
            if row["tool_calls"]:
                try:
                    outcome = json.loads(row["tool_calls"])
                except (ValueError, RecursionError):
                    record["history_role"] = "status"
                else:
                    if isinstance(outcome, dict) and outcome.get("status") == "settled" and role == "tool_result":
                        record = {"history_role": role, "outcome": outcome}
                    elif isinstance(outcome, dict):
                        record = {"history_role": role if role != "tool_result" else "status",
                                  "outcome": outcome}
                    else:
                        record["history_role"] = "status"
            if row["context_snapshot"]:
                record["context"] = row["context_snapshot"]
            record["timestamp"] = row["timestamp"]
            candidate = [record, *prior]
            try:
                completion_payload(messages(candidate), 0, output_tokens, context)
            except ModelError:
                break
            prior = candidate
        return messages(prior)
