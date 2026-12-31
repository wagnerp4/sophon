from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .protocols import MemoryStore
from .tiers import MemoryEntry
from .types import MemoryScope, StoredTurn

SCHEMA_VERSION = 2

_SCHEMA_SQL = (
    """
    CREATE TABLE IF NOT EXISTS schema_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        user_id TEXT,
        created_at REAL NOT NULL,
        last_seen_at REAL NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        rowid INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        user_id TEXT,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at REAL NOT NULL,
        meta_json TEXT NOT NULL DEFAULT '{}',
        FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, rowid);",
    "CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, rowid);",
    """
    CREATE TABLE IF NOT EXISTS episodes (
        rowid INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        user_id TEXT,
        summary TEXT NOT NULL,
        turn_count INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_episodes_created ON episodes(created_at);",
    "CREATE INDEX IF NOT EXISTS idx_episodes_user ON episodes(user_id, created_at);",
    """
    CREATE TABLE IF NOT EXISTS facts_index (
        fact_id TEXT PRIMARY KEY,
        tier TEXT NOT NULL,
        text_hash TEXT NOT NULL,
        text TEXT NOT NULL,
        confidence TEXT,
        source TEXT,
        user_id TEXT,
        created_at REAL NOT NULL,
        revoked_at REAL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_facts_hash ON facts_index(text_hash);",
)


def _text_hash(text: str) -> str:
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()


class SqliteMemoryStore(MemoryStore):
    """SQLite-backed chat memory using stdlib sqlite3. File path may be ':memory:' for ephemeral use."""

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            self._path = str(Path(self._path).expanduser())
        self._conn = sqlite3.connect(self._path, isolation_level=None, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON;")
        if self._path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        try:
            for stmt in _SCHEMA_SQL:
                cur.execute(stmt)
            cur.execute(
                "INSERT INTO schema_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value;",
                ("schema_version", str(SCHEMA_VERSION)),
            )
        finally:
            cur.close()

    def _ensure_session(self, scope: MemoryScope, now: float) -> None:
        cur = self._conn.cursor()
        try:
            cur.execute(
                "INSERT INTO sessions(session_id, user_id, created_at, last_seen_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET last_seen_at = excluded.last_seen_at, "
                "user_id = COALESCE(sessions.user_id, excluded.user_id);",
                (scope.session_id, scope.user_id, now, now),
            )
        finally:
            cur.close()

    def append_turn(
        self,
        scope: MemoryScope,
        role: str,
        content: str,
        *,
        meta: dict[str, Any] | None = None,
    ) -> StoredTurn:
        now = time.time()
        self._ensure_session(scope, now)
        meta_payload = json.dumps(meta or {}, ensure_ascii=False, sort_keys=True)
        cur = self._conn.cursor()
        try:
            cur.execute(
                "INSERT INTO messages(session_id, user_id, role, content, created_at, meta_json) "
                "VALUES (?, ?, ?, ?, ?, ?);",
                (scope.session_id, scope.user_id, role, content, now, meta_payload),
            )
            rowid = int(cur.lastrowid) if cur.lastrowid is not None else None
        finally:
            cur.close()
        return StoredTurn(
            role=role,
            content=content,
            created_at=now,
            session_id=scope.session_id,
            user_id=scope.user_id,
            meta=dict(meta or {}),
            rowid=rowid,
        )

    def load_recent_turns(self, scope: MemoryScope, limit: int) -> list[StoredTurn]:
        if limit <= 0:
            return []
        cur = self._conn.cursor()
        try:
            cur.execute(
                "SELECT rowid, session_id, user_id, role, content, created_at, meta_json "
                "FROM messages WHERE session_id = ? ORDER BY rowid DESC LIMIT ?;",
                (scope.session_id, int(limit)),
            )
            rows = cur.fetchall()
        finally:
            cur.close()
        turns: list[StoredTurn] = []
        for rowid, session_id, user_id, role, content, created_at, meta_json in rows:
            try:
                meta = json.loads(meta_json) if meta_json else {}
            except json.JSONDecodeError:
                meta = {}
            turns.append(
                StoredTurn(
                    role=str(role),
                    content=str(content),
                    created_at=float(created_at),
                    session_id=str(session_id),
                    user_id=user_id,
                    meta=meta if isinstance(meta, dict) else {},
                    rowid=int(rowid),
                )
            )
        turns.reverse()
        return turns

    def clear_scope(self, scope: MemoryScope) -> int:
        cur = self._conn.cursor()
        try:
            cur.execute("DELETE FROM messages WHERE session_id = ?;", (scope.session_id,))
            removed = int(cur.rowcount or 0)
            cur.execute("DELETE FROM sessions WHERE session_id = ?;", (scope.session_id,))
        finally:
            cur.close()
        return removed

    def forget_session(self, session_id: str) -> None:
        """Remove all that was kept under one session id: turns and summaries, also from the file.

        Raises sqlite3.Error when another program holds the file."""
        self._conn.execute("PRAGMA secure_delete = ON;")
        for table in ("messages", "episodes", "sessions"):
            self._conn.execute(
                f"DELETE FROM {table} WHERE session_id = ?;", (session_id,)
            )
        busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()[0]
        if busy:
            raise sqlite3.OperationalError("another program is reading the file")

    def forget_exchange(self, scope: MemoryScope, is_it: Callable[[str], bool]) -> bool:
        """Remove the newest message of the user and the answer to it, if is_it knows that message.
        An older one with the same text stays. Whether it was removed. Raises sqlite3.Error."""
        rows = self._conn.execute(
            "SELECT rowid, role, content FROM messages WHERE session_id = ? "
            "ORDER BY rowid DESC LIMIT 40;",
            (scope.session_id,),
        ).fetchall()
        after: tuple[int, str] | None = None
        for rowid, role, content in rows:
            if role == "user":
                if not is_it(content):
                    return False
                answer = [after[0]] if after is not None and after[1] == "assistant" else []
                self._conn.execute("PRAGMA secure_delete = ON;")
                self._conn.executemany(
                    "DELETE FROM messages WHERE rowid = ?;", [(one,) for one in (rowid, *answer)]
                )
                return True
            after = rowid, role
        return False

    def add_episode(self, scope: MemoryScope, summary: str, turn_count: int) -> None:
        text = str(summary or "").strip()
        if not text:
            return
        now = time.time()
        cur = self._conn.cursor()
        try:
            cur.execute(
                "INSERT INTO episodes(session_id, user_id, summary, turn_count, created_at) "
                "VALUES (?, ?, ?, ?, ?);",
                (scope.session_id, scope.user_id, text, int(turn_count), now),
            )
        finally:
            cur.close()

    def load_recent_episodes(self, scope: MemoryScope, limit: int) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        cur = self._conn.cursor()
        try:
            if scope.user_id:
                cur.execute(
                    "SELECT rowid, session_id, user_id, summary, turn_count, created_at "
                    "FROM episodes WHERE user_id = ? OR session_id = ? "
                    "ORDER BY created_at DESC LIMIT ?;",
                    (scope.user_id, scope.session_id, int(limit)),
                )
            else:
                cur.execute(
                    "SELECT rowid, session_id, user_id, summary, turn_count, created_at "
                    "FROM episodes ORDER BY created_at DESC LIMIT ?;",
                    (int(limit),),
                )
            rows = cur.fetchall()
        finally:
            cur.close()
        episodes: list[dict[str, Any]] = []
        for rowid, session_id, user_id, summary, turn_count, created_at in rows:
            episodes.append(
                {
                    "rowid": int(rowid),
                    "session_id": str(session_id),
                    "user_id": user_id,
                    "summary": str(summary),
                    "turn_count": int(turn_count),
                    "created_at": float(created_at),
                }
            )
        return episodes

    def search_episodes(self, query: str, limit: int) -> list[dict[str, Any]]:
        needle = str(query or "").strip()
        if not needle or limit <= 0:
            return []
        cur = self._conn.cursor()
        try:
            cur.execute(
                "SELECT rowid, session_id, user_id, summary, turn_count, created_at "
                "FROM episodes WHERE summary LIKE ? ORDER BY created_at DESC LIMIT ?;",
                (f"%{needle}%", int(limit)),
            )
            rows = cur.fetchall()
        finally:
            cur.close()
        return [
            {
                "rowid": int(rowid),
                "session_id": str(session_id),
                "user_id": user_id,
                "summary": str(summary),
                "turn_count": int(turn_count),
                "created_at": float(created_at),
            }
            for rowid, session_id, user_id, summary, turn_count, created_at in rows
        ]

    def upsert_fact(self, entry: MemoryEntry) -> None:
        entry.with_id()
        cur = self._conn.cursor()
        try:
            cur.execute(
                "INSERT INTO facts_index(fact_id, tier, text_hash, text, confidence, source, user_id, created_at, revoked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(fact_id) DO UPDATE SET "
                "tier=excluded.tier, text_hash=excluded.text_hash, text=excluded.text, "
                "confidence=excluded.confidence, source=excluded.source, revoked_at=excluded.revoked_at;",
                (
                    entry.id,
                    entry.tier,
                    _text_hash(entry.text),
                    entry.text,
                    entry.confidence,
                    entry.source,
                    entry.user_id,
                    entry.created_at or time.time(),
                    entry.revoked_at,
                ),
            )
        finally:
            cur.close()

    def revoke_fact(self, fact_id: str) -> bool:
        now = time.time()
        cur = self._conn.cursor()
        try:
            cur.execute(
                "UPDATE facts_index SET revoked_at = ? WHERE fact_id = ? AND revoked_at IS NULL;",
                (now, fact_id),
            )
            changed = int(cur.rowcount or 0)
        finally:
            cur.close()
        return changed > 0

    def fact_hash_active(self, text: str) -> bool:
        cur = self._conn.cursor()
        try:
            cur.execute(
                "SELECT 1 FROM facts_index WHERE text_hash = ? AND revoked_at IS NULL LIMIT 1;",
                (_text_hash(text),),
            )
            return cur.fetchone() is not None
        finally:
            cur.close()

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass
