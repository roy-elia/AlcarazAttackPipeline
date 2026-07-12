"""Transactional local publish ledger for deduplication and fail-safe retries."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import Settings, get_settings
from models import Platform


class PublishLedger:
    """Atomically claim source/platform publications before external side effects."""

    def __init__(
        self,
        settings: Settings | None = None,
        runs_dir: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        raw_path = (
            runs_dir / "publish_ledger.sqlite"
            if runs_dir is not None
            else self.settings.publish_ledger_path
        ).expanduser()
        # Keep mock canary attempts in a separate ledger so a mock success can
        # never poison the live source/content dedup gate (and vice versa).
        if self.settings.use_mock_publisher:
            raw_path = raw_path.with_name(f"{raw_path.stem}.mock{raw_path.suffix}")
        if raw_path.is_symlink() or raw_path.parent.is_symlink():
            raise ValueError("publish ledger path must not use a symlink")
        self.path = raw_path.resolve()
        self._prepare_database()

    def record_for(
        self,
        thread_id: str,
        platform: Platform,
        render_id: str,
    ) -> dict[str, Any] | None:
        """Return a prior attempt for this thread/render/platform."""

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM publish_attempts
                WHERE thread_id = ? AND destination_platform = ? AND render_id = ?
                """,
                (thread_id, platform.value, render_id),
            ).fetchone()
        return self._record(row)

    def successful_source_keys(
        self,
        *,
        source_platform: Platform,
        destination_platform: Platform,
    ) -> set[str]:
        """Return source keys already published to the selected destination."""

        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT source_key FROM publish_attempts
                WHERE source_platform = ? AND destination_platform = ? AND status = 'success'
                """,
                (source_platform.value, destination_platform.value),
            ).fetchall()
        return {str(row["source_key"]) for row in rows}

    def successful_publish_count(
        self,
        *,
        destination_platform: Platform,
        since: datetime,
    ) -> int:
        """Count successful posts to a destination at or after a UTC instant."""

        if since.tzinfo is None:
            raise ValueError("since must be timezone-aware")
        threshold = since.astimezone(timezone.utc).isoformat()
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total FROM publish_attempts
                WHERE destination_platform = ? AND status = 'success'
                  AND updated_at >= ?
                """,
                (destination_platform.value, threshold),
            ).fetchone()
        return int(row["total"]) if row is not None else 0

    def has_successful_post(self, *, destination_platform: Platform) -> bool:
        """Return whether any prior post to this destination already succeeded."""

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM publish_attempts
                WHERE destination_platform = ? AND status = 'success'
                LIMIT 1
                """,
                (destination_platform.value,),
            ).fetchone()
        return row is not None

    def claim(
        self,
        *,
        thread_id: str,
        source_platform: Platform,
        source_key: str,
        destination_platform: Platform,
        render_id: str,
        content_sha256: str,
    ) -> dict[str, Any]:
        """Reserve one source/destination and content digest in a single transaction."""

        if len(content_sha256) != 64:
            raise ValueError("publish claim requires a SHA-256 content digest")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    """
                    SELECT * FROM publish_attempts
                    WHERE (
                        source_platform = ? AND source_key = ? AND destination_platform = ?
                    ) OR (
                        destination_platform = ? AND content_sha256 = ?
                    )
                    LIMIT 1
                    """,
                    (
                        source_platform.value,
                        source_key,
                        destination_platform.value,
                        destination_platform.value,
                        content_sha256,
                    ),
                ).fetchone()
                if existing is not None:
                    connection.commit()
                    record = self._record(existing) or {}
                    record["claimed"] = False
                    return record

                now = self._now()
                connection.execute(
                    """
                    INSERT INTO publish_attempts (
                        thread_id, source_platform, source_key, destination_platform,
                        render_id, content_sha256, status, url, error_message, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'in_progress', NULL, NULL, ?)
                    """,
                    (
                        thread_id,
                        source_platform.value,
                        source_key,
                        destination_platform.value,
                        render_id,
                        content_sha256,
                        now,
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        return {
            "thread_id": thread_id,
            "source_platform": source_platform.value,
            "source_key": source_key,
            "destination_platform": destination_platform.value,
            "render_id": render_id,
            "content_sha256": content_sha256,
            "status": "in_progress",
            "url": None,
            "error_message": None,
            "updated_at": now,
            "claimed": True,
        }

    def mark_success(
        self,
        thread_id: str,
        platform: Platform,
        render_id: str,
        url: str,
    ) -> None:
        """Mark a claimed attempt as successfully published."""

        self._mark(
            thread_id=thread_id,
            platform=platform,
            render_id=render_id,
            status="success",
            url=url,
            error_message=None,
        )

    def mark_needs_reconciliation(
        self,
        thread_id: str,
        platform: Platform,
        render_id: str,
        error_message: str,
    ) -> None:
        """Block blind retries after an uncertain external side effect."""

        self._mark(
            thread_id=thread_id,
            platform=platform,
            render_id=render_id,
            status="needs_reconciliation",
            url=None,
            error_message=error_message[:200],
        )

    def _mark(
        self,
        *,
        thread_id: str,
        platform: Platform,
        render_id: str,
        status: str,
        url: str | None,
        error_message: str | None,
    ) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE publish_attempts
                SET status = ?, url = ?, error_message = ?, updated_at = ?
                WHERE thread_id = ? AND destination_platform = ? AND render_id = ?
                """,
                (
                    status,
                    url,
                    error_message,
                    self._now(),
                    thread_id,
                    platform.value,
                    render_id,
                ),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                raise RuntimeError("publish attempt was not claimed by this thread")
            connection.commit()

    def _prepare_database(self) -> None:
        if self.path.exists() and self.path.is_symlink():
            raise ValueError("publish ledger cannot be a symlink")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.parent.is_symlink():
            raise ValueError("publish ledger parent must not be a symlink")
        if hasattr(os, "getuid") and self.path.parent.stat().st_uid != os.getuid():
            raise PermissionError("publish ledger parent must be owned by the current user")
        self.path.parent.chmod(0o700)
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self.path, flags, 0o600)
        os.close(fd)
        if hasattr(os, "getuid") and self.path.stat().st_uid != os.getuid():
            raise PermissionError("publish ledger must be owned by the current user")
        os.chmod(self.path, 0o600)
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS publish_attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    source_platform TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    destination_platform TEXT NOT NULL,
                    render_id TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('in_progress', 'success', 'needs_reconciliation')
                    ),
                    url TEXT,
                    error_message TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE (source_platform, source_key, destination_platform),
                    UNIQUE (destination_platform, content_sha256)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS publish_attempt_thread_idx
                ON publish_attempts (thread_id, destination_platform, render_id)
                """
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.path,
            timeout=30,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
        try:
            yield connection
        finally:
            connection.close()
            self._tighten_sidecar_permissions()

    def _tighten_sidecar_permissions(self) -> None:
        os.chmod(self.path, 0o600)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{self.path}{suffix}")
            if sidecar.exists():
                os.chmod(sidecar, 0o600)

    @staticmethod
    def _record(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
