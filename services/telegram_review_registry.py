"""Private registry linking Telegram review messages to rendered assets."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from pydantic import Field

from config import Settings, get_settings
from models import Platform, StrictSchema
from services.checkpoint_security import (
    dedicated_storage_path,
    ensure_dedicated_storage_directory,
    migrate_legacy_sqlite,
    secure_private_file,
)


#: 'drafted' is deliberately not a kind of 'published'. A draft reached the
#: creator's drafts and only they can turn it into a post, so folding the two
#: together would credit a review with an audience the video does not have.
ReviewStatus = Literal[
    "pending",
    "queued",
    "published",
    "drafted",
    "rejected",
    "failed",
    "superseded",
]
_REVIEW_STATUSES = frozenset(
    (
        "pending",
        "queued",
        "published",
        "drafted",
        "rejected",
        "failed",
        "superseded",
    )
)


class TelegramReviewLink(StrictSchema):
    """Metadata needed to scope a Telegram reply to one rendered asset."""

    message_id: int = Field(..., gt=0)
    thread_id: str = Field(..., min_length=1, max_length=200)
    render_id: str = Field(..., min_length=1, max_length=200)
    content_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    approved: bool
    status: ReviewStatus = "pending"
    source_platform: Platform
    destination_platform: Platform
    origin_account: str | None = Field(default=None, max_length=200)
    source_id: str | None = Field(default=None, max_length=300)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TelegramReviewRegistry:
    """Concurrency-safe private SQLite store for Telegram review links."""

    def __init__(self, path: Path) -> None:
        self.requested_path = path.expanduser().absolute()
        self.path = dedicated_storage_path(self.requested_path, "telegram-reviews")
        self._prepare_database()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "TelegramReviewRegistry":
        resolved = settings or get_settings()
        return cls(resolved.telegram_review_registry_path)

    def register(self, link: TelegramReviewLink) -> None:
        """Insert or refresh the link for a Telegram review message."""

        normalized = TelegramReviewLink.model_validate(link)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    """
                    UPDATE telegram_review_links SET status = 'superseded'
                    WHERE thread_id = ? AND message_id != ? AND status = 'pending'
                    """,
                    (normalized.thread_id, normalized.message_id),
                )
                connection.execute(
                    """
                    INSERT INTO telegram_review_links (
                        message_id, thread_id, render_id, content_sha256, approved,
                        status, source_platform, destination_platform, origin_account,
                        source_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(message_id) DO UPDATE SET
                        thread_id = excluded.thread_id,
                        render_id = excluded.render_id,
                        content_sha256 = excluded.content_sha256,
                        approved = excluded.approved,
                        status = excluded.status,
                        source_platform = excluded.source_platform,
                        destination_platform = excluded.destination_platform,
                        origin_account = excluded.origin_account,
                        source_id = excluded.source_id,
                        created_at = excluded.created_at
                    """,
                    (
                        normalized.message_id,
                        normalized.thread_id,
                        normalized.render_id,
                        normalized.content_sha256,
                        int(normalized.approved),
                        normalized.status,
                        normalized.source_platform.value,
                        normalized.destination_platform.value,
                        normalized.origin_account,
                        normalized.source_id,
                        normalized.created_at.astimezone(timezone.utc).isoformat(),
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def get(self, message_id: int) -> TelegramReviewLink | None:
        """Return the link for a Telegram message, if it is registered."""

        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM telegram_review_links WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        if row is None:
            return None
        return self._link(row)

    @staticmethod
    def _link(row: sqlite3.Row) -> "TelegramReviewLink":
        return TelegramReviewLink(
            message_id=int(row["message_id"]),
            thread_id=str(row["thread_id"]),
            render_id=str(row["render_id"]),
            content_sha256=str(row["content_sha256"]),
            approved=bool(row["approved"]),
            status=str(row["status"]),
            source_platform=Platform(str(row["source_platform"])),
            destination_platform=Platform(str(row["destination_platform"])),
            origin_account=row["origin_account"],
            source_id=row["source_id"],
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    def update_status(self, message_id: int, status: ReviewStatus) -> None:
        """Update the terminal state without changing the asset identity."""

        if status not in _REVIEW_STATUSES:
            raise ValueError("unsupported Telegram review status")
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE telegram_review_links SET status = ? WHERE message_id = ?",
                (status, message_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Telegram review message is not registered")

    def reconcile_terminal_threads(self, terminal_stages: dict[str, str]) -> int:
        """Settle pending links for runs whose audit snapshot is terminal.

        A revision can leave an older review message behind, and a killed worker
        can miss the normal registry update entirely. The audit snapshot is the
        durable run outcome; a newer non-pending link makes the old message
        superseded, otherwise the terminal run stage supplies its final status.
        """

        stage_status: dict[str, ReviewStatus] = {
            "published": "published",
            "rejected": "rejected",
            "failed": "failed",
        }
        normalized = {
            thread_id: stage_status[stage]
            for thread_id, stage in terminal_stages.items()
            if thread_id and stage in stage_status
        }
        if not normalized:
            return 0
        reconciled = 0
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                for thread_id, status in normalized.items():
                    replacement = connection.execute(
                        """
                        SELECT 1 FROM telegram_review_links
                        WHERE thread_id = ? AND status != 'pending'
                        LIMIT 1
                        """,
                        (thread_id,),
                    ).fetchone()
                    cursor = connection.execute(
                        """
                        UPDATE telegram_review_links SET status = ?
                        WHERE thread_id = ? AND status = 'pending'
                        """,
                        (
                            "superseded" if replacement is not None else status,
                            thread_id,
                        ),
                    )
                    reconciled += cursor.rowcount
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return reconciled

    def status_counts(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> dict[str, int]:
        """Count review outcomes, over a half-open UTC window or over everything."""

        clauses: list[str] = []
        parameters: list[str] = []
        for bound, comparison in ((since, ">="), (until, "<")):
            if bound is None:
                continue
            if bound.tzinfo is None:
                raise ValueError("status counts require timezone-aware bounds")
            clauses.append(f"created_at {comparison} ?")
            parameters.append(bound.astimezone(timezone.utc).isoformat())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT status, COUNT(*) AS total FROM telegram_review_links
                {where}
                GROUP BY status
                """,
                tuple(parameters),
            ).fetchall()
        return {str(row["status"]): int(row["total"]) for row in rows}

    def links_by_render_reference(
        self,
        reference: str,
        *,
        limit: int = 5,
    ) -> list["TelegramReviewLink"]:
        """Resolve the short handle an operator types off a notification.

        An exact render id wins outright. Otherwise every render containing the
        reference comes back, so a caller that gets more than one can ask which
        was meant instead of acting on the wrong video.
        """

        normalized = reference.strip().casefold()
        if not normalized:
            return []
        with self._connection() as connection:
            exact = connection.execute(
                "SELECT * FROM telegram_review_links WHERE lower(render_id) = ?",
                (normalized,),
            ).fetchall()
            rows = exact or connection.execute(
                """
                SELECT * FROM telegram_review_links
                WHERE instr(lower(render_id), ?) > 0
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (normalized, max(1, limit)),
            ).fetchall()
        return [self._link(row) for row in rows]

    def record_request(self, instruction: dict[str, str]) -> int:
        """Durably record a requested action for another process to carry out."""

        action = instruction.get("action")
        if not action:
            raise ValueError("a command request needs an action")
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO telegram_command_requests
                    (action, video_id, query, requested_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    str(action),
                    instruction.get("video_id"),
                    instruction.get("query"),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        return int(cursor.lastrowid)

    def pending_requests(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Return requests nothing has carried out yet, oldest first."""

        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM telegram_command_requests
                WHERE consumed_at IS NULL
                ORDER BY id ASC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_request_consumed(self, request_id: int) -> None:
        """Close out a request so it is not carried out twice."""

        with self._connection() as connection:
            connection.execute(
                "UPDATE telegram_command_requests SET consumed_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), request_id),
            )

    def rejected_source_keys(
        self,
        *,
        source_platform: Platform,
        destination_platform: Platform,
        since: datetime,
    ) -> set[str]:
        """Return canonical source keys rejected on this route since a UTC instant."""

        if since.tzinfo is None:
            raise ValueError("since must be timezone-aware")
        threshold = since.astimezone(timezone.utc).isoformat()
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT source_id FROM telegram_review_links
                WHERE source_platform = ? AND destination_platform = ?
                  AND status = 'rejected' AND source_id IS NOT NULL
                  AND created_at >= ?
                """,
                (
                    source_platform.value,
                    destination_platform.value,
                    threshold,
                ),
            ).fetchall()
        return {
            f"{source_platform.value}:{str(row['source_id']).casefold()}"
            for row in rows
            if str(row["source_id"]).strip()
        }

    def cursor(self) -> int | None:
        """Return the next Telegram update offset consumed by the feedback worker."""

        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM telegram_review_state WHERE key = 'update_offset'"
            ).fetchone()
        return int(row["value"]) if row is not None else None

    def advance_cursor(self, next_offset: int) -> None:
        """Persist the next Telegram update offset atomically.

        The offset is shared by the approval wait and the feedback worker, and
        Telegram deletes every update below it. A rewind therefore recovers
        nothing and only makes the next consumer re-handle what the other
        already did, so the move is clamped here rather than trusted from two
        call sites.
        """

        if next_offset < 0:
            raise ValueError("Telegram update offset cannot be negative")
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO telegram_review_state (key, value) VALUES ('update_offset', ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = MAX(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))
                """,
                (str(next_offset),),
            )

    def _prepare_database(self) -> None:
        ensure_dedicated_storage_directory(self.requested_path.parent, "telegram-reviews")
        migrate_legacy_sqlite(self.requested_path, self.path, category="telegram-reviews")
        secure_private_file(self.path, category="telegram-reviews")
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_review_links (
                    message_id INTEGER PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    render_id TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    approved INTEGER NOT NULL CHECK (approved IN (0, 1)),
                    status TEXT NOT NULL,
                    source_platform TEXT NOT NULL,
                    destination_platform TEXT NOT NULL,
                    origin_account TEXT,
                    source_id TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_review_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_command_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    video_id TEXT,
                    query TEXT,
                    requested_at TEXT NOT NULL,
                    consumed_at TEXT
                )
                """
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        secure_private_file(self.path, category="telegram-reviews")
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            yield connection
        finally:
            connection.close()
            for suffix in ("", "-wal", "-shm"):
                secure_private_file(
                    Path(f"{self.path}{suffix}"),
                    category="telegram-reviews",
                )
