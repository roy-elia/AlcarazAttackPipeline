"""Pre-registered creative variants with settled owned-post outcomes."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from config import Settings, get_settings
from models import Platform
from services.checkpoint_security import (
    dedicated_storage_path,
    ensure_dedicated_storage_directory,
    migrate_legacy_sqlite,
    secure_private_file,
)


CreativeVariant = Literal["highlight", "analysis"]


class CreativeExperimentStore:
    """Keep assignment immutable and attach only the settled 72-hour result."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        path: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        requested = (path or self.settings.creative_experiment_ledger_path).expanduser()
        self.requested_path = requested
        self.path = dedicated_storage_path(requested, "ledgers")
        self._prepare_database()

    def record_publication(
        self,
        *,
        experiment_id: str,
        variant: CreativeVariant,
        thread_id: str,
        video_id: str,
        source_key: str,
        origin_account: str,
        hook_text: str,
        published_at: datetime | None = None,
    ) -> bool:
        if variant not in {"highlight", "analysis"}:
            raise ValueError("unsupported creative experiment variant")
        instant = published_at or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            raise ValueError("creative publication timestamp must be timezone-aware")
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO creative_experiment_posts (
                    experiment_id, variant, thread_id, video_id,
                    destination_platform, source_key, origin_account, hook_text,
                    published_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    experiment_id,
                    variant,
                    thread_id[:200],
                    video_id[:300],
                    Platform.YOUTUBE_SHORTS.value,
                    source_key[:600],
                    origin_account.strip().casefold().lstrip("@")[:200],
                    hook_text[:100],
                    instant.astimezone(timezone.utc).isoformat(),
                ),
            )
        return cursor.rowcount == 1

    def record_outcome(
        self,
        *,
        video_id: str,
        views: int,
        subscribers_gained: int,
        average_view_percentage: float | None,
        comments: int,
        settled_at: datetime | None = None,
    ) -> bool:
        if min(views, subscribers_gained, comments) < 0:
            raise ValueError("creative experiment outcomes cannot be negative")
        if average_view_percentage is not None and not (
            0 <= average_view_percentage <= 200
        ):
            raise ValueError("creative retention outcome is out of range")
        retention = (
            average_view_percentage / 100.0
            if average_view_percentage is not None
            else None
        )
        instant = settled_at or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            raise ValueError("creative outcome timestamp must be timezone-aware")
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE creative_experiment_posts
                SET views = ?, subscribers_gained = ?, retention = ?, comments = ?,
                    settled_at = ?
                WHERE video_id = ? AND settled_at IS NULL
                """,
                (
                    views,
                    subscribers_gained,
                    retention,
                    comments,
                    instant.astimezone(timezone.utc).isoformat(),
                    video_id,
                ),
            )
        return cursor.rowcount == 1

    def summary(self, *, experiment_id: str | None = None) -> dict[str, Any]:
        selected_id = experiment_id or self.settings.creative_experiment_id
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT variant, COUNT(*) AS published,
                       SUM(CASE WHEN settled_at IS NOT NULL THEN 1 ELSE 0 END) AS settled,
                       COALESCE(SUM(views), 0) AS views,
                       COALESCE(SUM(subscribers_gained), 0) AS subscribers,
                       CASE
                           WHEN SUM(
                               CASE WHEN retention IS NOT NULL THEN views ELSE 0 END
                           ) > 0
                           THEN SUM(
                               CASE WHEN retention IS NOT NULL
                                   THEN retention * views ELSE 0 END
                           ) * 1.0 / SUM(
                               CASE WHEN retention IS NOT NULL THEN views ELSE 0 END
                           )
                           ELSE NULL
                       END AS retention,
                       COALESCE(SUM(comments), 0) AS comments
                FROM creative_experiment_posts
                WHERE experiment_id = ?
                GROUP BY variant
                """,
                (selected_id,),
            ).fetchall()
        derived_allowed = self.settings.youtube_derived_metrics_compliance_accepted
        variants: dict[str, dict[str, Any]] = {}
        for row in rows:
            views = int(row["views"] or 0)
            subscribers = int(row["subscribers"] or 0)
            variants[str(row["variant"])] = {
                "published": int(row["published"]),
                "settled": int(row["settled"] or 0),
                "views": views,
                "subscribers": subscribers,
                "subscriber_conversion": (
                    subscribers / views if views and derived_allowed else None
                ),
                "conversion_target_met": (
                    subscribers / views
                    >= self.settings.creative_subscriber_conversion_target
                    if views and derived_allowed
                    else None
                ),
                "retention": (
                    float(row["retention"])
                    if row["retention"] is not None and derived_allowed
                    else None
                ),
                "comments": int(row["comments"] or 0),
            }
        minimum = self.settings.creative_experiment_minimum_posts_per_variant
        ready = all(
            variants.get(variant, {}).get("settled", 0) >= minimum
            for variant in ("highlight", "analysis")
        )
        eligible = {
            variant: values
            for variant, values in variants.items()
            if values["retention"] is not None
            and values["retention"] >= self.settings.creative_retention_guardrail
            and values["subscriber_conversion"] is not None
        }
        winner = None
        if ready and eligible and derived_allowed:
            winner = max(
                eligible,
                key=lambda variant: eligible[variant]["subscriber_conversion"],
            )
        return {
            "enabled": self.settings.creative_experiment_enabled,
            "experiment_id": selected_id,
            "status": "ready" if ready else "collecting",
            "minimum_posts_per_variant": minimum,
            "conversion_target": self.settings.creative_subscriber_conversion_target,
            "retention_guardrail": self.settings.creative_retention_guardrail,
            "variants": variants,
            "winner": winner,
            "derived_metrics_available": derived_allowed,
            "derived_metrics_label": (
                "Independently calculated; not supplied by YouTube."
                if derived_allowed
                else None
            ),
        }

    def delete_video_ids(self, video_ids: set[str]) -> int:
        """Delete experiment projections for unavailable YouTube videos."""

        normalized = sorted(video_id[:300] for video_id in video_ids if video_id)
        if not normalized:
            return 0
        placeholders = ",".join("?" for _ in normalized)
        with self._connection() as connection:
            cursor = connection.execute(
                f"DELETE FROM creative_experiment_posts "  # noqa: S608
                f"WHERE video_id IN ({placeholders})",
                normalized,
            )
        return cursor.rowcount

    def delete_published_before(self, cutoff: datetime) -> int:
        """Delete experiment rows outside the YouTube retention window."""

        if cutoff.tzinfo is None:
            raise ValueError("YouTube retention cutoff must be timezone-aware")
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM creative_experiment_posts WHERE published_at < ?",
                (cutoff.astimezone(timezone.utc).isoformat(),),
            )
        return cursor.rowcount

    def delete_all(self) -> int:
        """Delete every locally stored YouTube experiment projection."""

        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM creative_experiment_posts")
        return cursor.rowcount

    def _prepare_database(self) -> None:
        ensure_dedicated_storage_directory(self.requested_path.parent, "ledgers")
        migrate_legacy_sqlite(self.requested_path, self.path, category="ledgers")
        secure_private_file(self.path, category="ledgers")
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS creative_experiment_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_id TEXT NOT NULL,
                    variant TEXT NOT NULL CHECK (variant IN ('highlight', 'analysis')),
                    thread_id TEXT NOT NULL UNIQUE,
                    video_id TEXT NOT NULL UNIQUE,
                    destination_platform TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    origin_account TEXT NOT NULL,
                    hook_text TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    views INTEGER,
                    subscribers_gained INTEGER,
                    retention REAL,
                    comments INTEGER,
                    settled_at TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS creative_experiment_variant_idx
                ON creative_experiment_posts (experiment_id, variant, settled_at)
                """
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        self._tighten_sidecar_permissions()
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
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
        secure_private_file(self.path, category="ledgers")
        for suffix in ("-wal", "-shm"):
            secure_private_file(Path(f"{self.path}{suffix}"), category="ledgers")


__all__ = ["CreativeExperimentStore", "CreativeVariant"]
