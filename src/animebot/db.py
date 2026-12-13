from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import aiosqlite

from animebot.models import (
    DownloadPlan,
    Task,
    TaskKind,
    TaskState,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    source_url TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    chat_id INTEGER,
    status_message_id INTEGER,
    plan_json TEXT,
    progress REAL NOT NULL DEFAULT 0,
    downloaded_bytes INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER,
    resume_offset INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state, created_at);

CREATE TABLE IF NOT EXISTS guard_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_guard_day ON guard_events(day, kind);
CREATE INDEX IF NOT EXISTS idx_guard_ts ON guard_events(ts);

CREATE TABLE IF NOT EXISTS cooldowns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    until TEXT NOT NULL,
    reason TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS traffic (
    day TEXT PRIMARY KEY,
    bytes INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("database is not connected")
        return self._conn

    # ── tasks ────────────────────────────────────────────────────────

    async def add_task(self, task: Task) -> bool:
        cursor = await self.conn.execute(
            """
            INSERT OR IGNORE INTO tasks (
                id, dedupe_key, source_url, kind, state, chat_id, status_message_id,
                plan_json, progress, downloaded_bytes, total_bytes, resume_offset,
                attempts, error, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task.id,
                task.dedupe_key,
                task.source_url,
                task.kind.value,
                task.state.value,
                task.chat_id,
                task.status_message_id,
                task.plan.to_json() if task.plan else None,
                task.progress,
                task.downloaded_bytes,
                task.total_bytes,
                task.resume_offset,
                task.attempts,
                task.error,
                task.created_at,
                task.updated_at,
            ),
        )
        await self.conn.commit()
        return cursor.rowcount > 0

    async def save_task(self, task: Task) -> None:
        await self.conn.execute(
            """
            UPDATE tasks SET
                source_url = ?, state = ?, chat_id = ?, status_message_id = ?,
                plan_json = ?, progress = ?, downloaded_bytes = ?, total_bytes = ?,
                resume_offset = ?, attempts = ?, error = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                task.source_url,
                task.state.value,
                task.chat_id,
                task.status_message_id,
                task.plan.to_json() if task.plan else None,
                task.progress,
                task.downloaded_bytes,
                task.total_bytes,
                task.resume_offset,
                task.attempts,
                task.error,
                task.updated_at,
                task.id,
            ),
        )
        await self.conn.commit()

    async def task_by_id(self, task_id: str) -> Task | None:
        cursor = await self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_task(row) if row else None

    async def task_by_dedupe(self, dedupe_key: str) -> Task | None:
        cursor = await self.conn.execute("SELECT * FROM tasks WHERE dedupe_key = ?", (dedupe_key,))
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_task(row) if row else None

    async def list_tasks(
        self, states: Iterable[TaskState] | None = None, limit: int = 50
    ) -> list[Task]:
        if states:
            values = [state.value for state in states]
            placeholders = ",".join("?" for _ in values)
            sql = f"SELECT * FROM tasks WHERE state IN ({placeholders}) ORDER BY created_at"
            params: tuple[Any, ...] = (*values, limit)
        else:
            sql = "SELECT * FROM tasks ORDER BY created_at LIMIT ?"
            params = (limit,)
        if states:
            sql = sql.replace("ORDER BY created_at", "ORDER BY created_at LIMIT ?")
        cursor = await self.conn.execute(sql, params)
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_task(row) for row in rows]

    async def next_queued(self) -> Task | None:
        cursor = await self.conn.execute(
            "SELECT * FROM tasks WHERE state = ? ORDER BY created_at LIMIT 1",
            (TaskState.QUEUED.value,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_task(row) if row else None

    async def count_tasks(self, states: Iterable[TaskState]) -> int:
        values = [state.value for state in states]
        placeholders = ",".join("?" for _ in values)
        cursor = await self.conn.execute(
            f"SELECT COUNT(*) AS n FROM tasks WHERE state IN ({placeholders})", values
        )
        row = await cursor.fetchone()
        await cursor.close()
        return int(row["n"]) if row else 0

    async def recover_running(self) -> int:
        cursor = await self.conn.execute(
            "UPDATE tasks SET state = ?, error = ? WHERE state IN (?, ?, ?)",
            (
                TaskState.QUEUED.value,
                "进程重启，已自动恢复",
                TaskState.FETCHING.value,
                TaskState.DOWNLOADING.value,
                TaskState.ORGANIZING.value,
            ),
        )
        await self.conn.commit()
        return cursor.rowcount

    # ── guard ────────────────────────────────────────────────────────

    async def add_guard_event(
        self, day: str, ts: str, kind: str, event: str, detail: str = ""
    ) -> None:
        await self.conn.execute(
            "INSERT INTO guard_events (day, ts, kind, event, detail) VALUES (?, ?, ?, ?, ?)",
            (day, ts, kind, event, detail),
        )
        await self.conn.commit()

    async def count_guard(self, day: str, kind: str) -> int:
        cursor = await self.conn.execute(
            "SELECT COUNT(*) AS n FROM guard_events WHERE day = ? AND kind = ? AND event = ?",
            (day, kind, "acquired"),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return int(row["n"]) if row else 0

    async def last_guard_ts(self) -> str | None:
        cursor = await self.conn.execute(
            "SELECT ts FROM guard_events WHERE event = ? ORDER BY id DESC LIMIT 1",
            ("acquired",),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return str(row["ts"]) if row else None

    async def add_traffic(self, day: str, nbytes: int) -> None:
        await self.conn.execute(
            """
            INSERT INTO traffic (day, bytes) VALUES (?, ?)
            ON CONFLICT(day) DO UPDATE SET bytes = bytes + excluded.bytes
            """,
            (day, nbytes),
        )
        await self.conn.commit()

    async def traffic_bytes(self, day: str) -> int:
        cursor = await self.conn.execute("SELECT bytes FROM traffic WHERE day = ?", (day,))
        row = await cursor.fetchone()
        await cursor.close()
        return int(row["bytes"]) if row else 0

    async def active_cooldown(self, now_iso: str) -> tuple[str, str] | None:
        await self.conn.execute(
            "UPDATE cooldowns SET active = 0 WHERE active = 1 AND until <= ?", (now_iso,)
        )
        await self.conn.commit()
        cursor = await self.conn.execute(
            "SELECT until, reason FROM cooldowns WHERE active = 1 ORDER BY until DESC LIMIT 1"
        )
        row = await cursor.fetchone()
        await cursor.close()
        return (str(row["until"]), str(row["reason"])) if row else None

    async def set_cooldown(self, until_iso: str, reason: str) -> None:
        await self.conn.execute(
            "INSERT INTO cooldowns (until, reason, active) VALUES (?, ?, 1)",
            (until_iso, reason),
        )
        await self.conn.commit()

    async def get_meta(self, key: str) -> str | None:
        cursor = await self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,))
        row = await cursor.fetchone()
        await cursor.close()
        return str(row["value"]) if row else None

    async def set_meta(self, key: str, value: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        await self.conn.commit()


def _row_to_task(row: aiosqlite.Row) -> Task:
    return Task(
        id=str(row["id"]),
        dedupe_key=str(row["dedupe_key"]),
        source_url=str(row["source_url"]),
        kind=TaskKind(row["kind"]),
        state=TaskState(row["state"]),
        chat_id=row["chat_id"],
        status_message_id=row["status_message_id"],
        plan=DownloadPlan.from_json(row["plan_json"]),
        progress=float(row["progress"]),
        downloaded_bytes=int(row["downloaded_bytes"]),
        total_bytes=row["total_bytes"],
        resume_offset=int(row["resume_offset"]),
        attempts=int(row["attempts"]),
        error=row["error"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )
