"""Local SQLite records and bounded model context."""

import json
from collections import deque
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger("emberos.memory")


class ConversationStore:
    """SQLite-backed persistent conversation log."""

    def __init__(self, db_path: str):
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.Lock()
        self._create_table()
        self._volatile = deque(maxlen=24)
        self._volatile_lost = set()
        self._volatile_sequence = 0

    def _create_table(self):
        self._conn.execute("""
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
        """)
        self._conn.commit()

    def add(self, session_id: str, role: str, content: str,
            tool_calls: Optional[str] = None, context_snapshot: Optional[str] = None,
            is_summary: bool = False, *, volatile=False) -> int:
        with self._lock:
            ts = datetime.now(timezone.utc).isoformat()
            if volatile:
                # Keep raw transcripts and any answer derived from them in RAM.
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
                record = self._row_to_dict((-sequence, session_id, ts, role, content,
                                            tool_calls, context_snapshot, is_summary))
                record["_order"] = (row[0] if row else 0, sequence)
                self._volatile.append(record)
                return record["id"]
            cur = self._conn.execute(
                "INSERT INTO conversations (session_id, timestamp, role, content, tool_calls, context_snapshot, is_summary) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, ts, role, content, tool_calls, context_snapshot, is_summary))
            self._conn.commit()
            return cur.lastrowid

    def get_recent(self, session_id: Optional[str], n: int = 50) -> list[dict]:
        with self._lock:
            if n <= 0:
                return []
            query = ("SELECT id, session_id, timestamp, role, content, tool_calls, context_snapshot, is_summary "
                     "FROM conversations ")
            if session_id is None:
                rows = self._conn.execute(query + "ORDER BY id DESC LIMIT ?", (n,)).fetchall()
            else:
                rows = self._conn.execute(query + "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                                          (session_id, n)).fetchall()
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
            rows = self._conn.execute(
                "SELECT DISTINCT session_id FROM conversations"
            ).fetchall()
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
        with self._lock:
            removed = set(row_ids)
            for row in self._volatile:
                if row["id"] in removed:
                    self._volatile_lost.add(row["session_id"])
            self._volatile = deque((row for row in self._volatile if row["id"] not in removed),
                                   maxlen=self._volatile.maxlen)
            placeholders = ",".join("?" for _ in row_ids)
            self._conn.execute(
                f"DELETE FROM conversations WHERE id IN ({placeholders})",
                row_ids,
            )
            self._conn.commit()

    def search_keyword(self, query: str, limit: int = 10) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, session_id, timestamp, role, content, tool_calls, context_snapshot, is_summary "
                "FROM conversations WHERE content LIKE ? ORDER BY timestamp DESC LIMIT ?",
                (f"%{query}%", limit),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def enforce_max(self, max_total: int = 10000):
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            if count > max_total:
                excess = count - max_total
                self._conn.execute(
                    "DELETE FROM conversations WHERE id IN "
                    "(SELECT id FROM conversations ORDER BY id ASC LIMIT ?)",
                    (excess,),
                )
                self._conn.commit()

    def close(self):
        try:
            self._volatile.clear()
            self._conn.close()
        except Exception:
            pass

    @staticmethod
    def _row_to_dict(row) -> dict:
        return {
            "id": row[0],
            "session_id": row[1],
            "timestamp": row[2],
            "role": row[3],
            "content": row[4],
            "tool_calls": row[5],
            "context_snapshot": row[6],
            "is_summary": bool(row[7]),
        }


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
