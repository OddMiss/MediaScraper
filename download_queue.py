"""Durable queue for media downloads that must survive a bot restart."""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueuedDownload:
    """One normal media link accepted from a Telegram message."""

    id: str
    chat_id: int
    message_id: int
    source_url: str
    platform: str
    title_hint: str | None
    attempts: int


class DownloadQueue:
    """Persist unfinished single-link downloads in a small local SQLite database.

    The database deliberately lives under ``runtime/`` and contains no Telegram
    token or media URLs beyond links users explicitly sent to the bot.  A task
    becomes ``running`` before network work begins.  Therefore a power loss or
    terminated Python process leaves it recoverable on the next startup.
    """

    _ACTIVE_STATUSES = ("pending", "running")

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS download_tasks (
                    id TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    source_url TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    title_hint TEXT,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    failure_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_download_tasks_recovery
                ON download_tasks(status, created_at)
                """
            )

    def enqueue_or_get_active(
        self,
        *,
        chat_id: int,
        message_id: int,
        source_url: str,
        platform: str,
        title_hint: str | None,
    ) -> str:
        """Create a task, unless the same link is already unfinished.

        Telegram may redeliver an update after a connection interruption.  This
        prevents that delivery from starting a second concurrent local download.
        """
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """
                SELECT id FROM download_tasks
                WHERE source_url = ? AND status IN ('pending', 'running')
                ORDER BY created_at LIMIT 1
                """,
                (source_url,),
            ).fetchone()
            if row:
                return str(row[0])

            task_id = uuid.uuid4().hex
            now = self._timestamp()
            connection.execute(
                """
                INSERT INTO download_tasks (
                    id, chat_id, message_id, source_url, platform, title_hint,
                    status, attempts, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                """,
                (
                    task_id,
                    chat_id,
                    message_id,
                    source_url,
                    platform,
                    title_hint,
                    now,
                    now,
                ),
            )
        LOGGER.info("Queued persistent download task id=%s platform=%s", task_id, platform)
        return task_id

    def mark_running(self, task_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE download_tasks
                SET status = 'running', attempts = attempts + 1,
                    failure_reason = NULL, updated_at = ?
                WHERE id = ?
                """,
                (self._timestamp(), task_id),
            )

    def mark_completed(self, task_id: str) -> None:
        self._set_terminal_status(task_id, "completed", None)

    def mark_failed(self, task_id: str, reason: str) -> None:
        self._set_terminal_status(task_id, "failed", reason[:500])

    def recoverable_tasks(self) -> list[QueuedDownload]:
        """Return tasks left unfinished by a previous process.

        ``running`` is converted back to ``pending`` in the same transaction so
        the returned state accurately represents a recovery attempt.
        """
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, chat_id, message_id, source_url, platform, title_hint, attempts
                FROM download_tasks
                WHERE status IN ('pending', 'running')
                ORDER BY created_at, id
                """
            ).fetchall()
            if rows:
                connection.execute(
                    """
                    UPDATE download_tasks
                    SET status = 'pending', updated_at = ?
                    WHERE status IN ('pending', 'running')
                    """,
                    (self._timestamp(),),
                )
        return [
            QueuedDownload(
                id=str(row[0]),
                chat_id=int(row[1]),
                message_id=int(row[2]),
                source_url=str(row[3]),
                platform=str(row[4]),
                title_hint=str(row[5]) if row[5] is not None else None,
                attempts=int(row[6]),
            )
            for row in rows
        ]

    def has_active_tasks(self) -> bool:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM download_tasks
                WHERE status IN ('pending', 'running') LIMIT 1
                """
            ).fetchone()
        return row is not None

    def _set_terminal_status(
        self, task_id: str, status: str, failure_reason: str | None
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE download_tasks
                SET status = ?, failure_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, failure_reason, self._timestamp(), task_id),
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
