"""Cursor tracking for event projections in KGK."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Protocol

from storage.atomic import sqlite_write


class CursorTracker(Protocol):
    """Protocol for tracking projection stream offsets."""

    def get_cursor(self, target_name: str) -> tuple[int, str | None]: ...

    def advance(self, target_name: str, rowid: int, event_id: str) -> None: ...

    def reset(self, target_name: str) -> None: ...


class SqliteCursorTracker:
    """Tracks projection stream progress in SQLite."""

    def __init__(self, connection: sqlite3.Connection | None = None, db_path: str = ":memory:") -> None:
        self._conn = connection if connection is not None else sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with sqlite_write(self._conn):
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS projection_cursor (
                    target_name TEXT PRIMARY KEY,
                    last_event_id TEXT,
                    last_rowid INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def get_cursor(self, target_name: str) -> tuple[int, str | None]:
        cursor = self._conn.execute(
            "SELECT last_rowid, last_event_id FROM projection_cursor WHERE target_name = ?",
            (target_name,),
        )
        row = cursor.fetchone()
        if not row:
            return (0, None)
        return (row["last_rowid"], row["last_event_id"])

    def advance(self, target_name: str, rowid: int, event_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with sqlite_write(self._conn):
            self._conn.execute(
                """
                INSERT INTO projection_cursor (target_name, last_event_id, last_rowid, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(target_name) DO UPDATE SET
                    last_event_id = excluded.last_event_id,
                    last_rowid = excluded.last_rowid,
                    updated_at = excluded.updated_at
                """,
                (target_name, event_id, rowid, now),
            )

    def reset(self, target_name: str) -> None:
        with sqlite_write(self._conn):
            self._conn.execute(
                "DELETE FROM projection_cursor WHERE target_name = ?",
                (target_name,),
            )


class InMemoryCursorTracker:
    """In-memory cursor tracker for unit tests."""

    def __init__(self) -> None:
        self._cursors: dict[str, tuple[int, str | None]] = {}

    def get_cursor(self, target_name: str) -> tuple[int, str | None]:
        return self._cursors.get(target_name, (0, None))

    def advance(self, target_name: str, rowid: int, event_id: str) -> None:
        self._cursors[target_name] = (rowid, event_id)

    def reset(self, target_name: str) -> None:
        self._cursors.pop(target_name, None)
