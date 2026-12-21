"""Local SQLite records and bounded model context."""

import json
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
            is_summary: bool = False) -> int:
        with self._lock:
            ts = datetime.now(timezone.utc).isoformat()
            cur = self._conn.execute(
                "INSERT INTO conversations (session_id, timestamp, role, content, tool_calls, context_snapshot, is_summary) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, ts, role, content, tool_calls, context_snapshot, 1 if is_summary else 0),
            )
            self._conn.commit()
            return cur.lastrowid

    def get_recent(self, session_id: str, n: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, session_id, timestamp, role, content, tool_calls, context_snapshot, is_summary "
                "FROM conversations WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, n),
            ).fetchall()
        rows.reverse()  # chronological order
        return [self._row_to_dict(r) for r in rows]

    def get_all_sessions(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT session_id FROM conversations"
            ).fetchall()
        return [r[0] for r in rows]

    def get_session_count(self, session_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM conversations WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return row[0]

    def mark_as_summarized(self, row_ids: list[int]):
        if not row_ids:
            return
        with self._lock:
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
            data = {"history": records, "history_complete": len(records) == count,
                    "latest": request}
            return [system, {"role": "user", "content": json.dumps(
                data, ensure_ascii=False, separators=(",", ":"))}]

        completion_payload(messages([]), 0, output_tokens, context)
        prior = []
        for row in reversed(history):
            record = {"history_role": row["role"], "data": row["content"]}
            if row["context_snapshot"]:
                record["context"] = row["context_snapshot"]
            candidate = [record, *prior]
            try:
                completion_payload(messages(candidate), 0, output_tokens, context)
            except ModelError:
                break
            prior = candidate
        return messages(prior)
