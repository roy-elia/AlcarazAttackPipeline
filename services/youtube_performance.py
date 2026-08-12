"""Bounded owned-post performance collection for published YouTube Shorts."""

from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Literal, Mapping
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import Field
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings, secret_value
from models import Platform, StrictSchema
from services.checkpoint_security import (
    dedicated_storage_path,
    ensure_dedicated_storage_directory,
    migrate_legacy_sqlite,
    secure_private_file,
)
from services.oauth_tokens import (
    AccessTokenSource,
    OAuthTokenStore,
    build_access_token_source,
)
from services.publish_ledger import PublishLedger


YOUTUBE_READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
YOUTUBE_ANALYTICS_READONLY_SCOPE = (
    "https://www.googleapis.com/auth/yt-analytics.readonly"
)
REQUIRED_YOUTUBE_PERFORMANCE_SCOPES = frozenset(
    {YOUTUBE_READONLY_SCOPE, YOUTUBE_ANALYTICS_READONLY_SCOPE}
)
OBSERVATION_WINDOWS_HOURS = (24, 72)
#: How long after a window opens the observation is still worth taking. The
#: collector only runs when the supervisor cycles, and cycling is bursty rather
#: than regular - two days passed between cycles on 9-11 August 2026 - so a
#: bound tight enough to assume daily polling silently discards real posts.
#: Past this the reading is not a late window, it is a different measurement,
#: and `_snapshot_quality_score` normalizes for the age that remains.
OBSERVATION_MAX_LATENESS_HOURS = 48
YOUTUBE_DATA_API_HOST = "www.googleapis.com"
YOUTUBE_ANALYTICS_API_HOST = "youtubeanalytics.googleapis.com"
YOUTUBE_VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
RETRYABLE_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}
# Channel-level analytics can be unavailable while public statistics still are:
# the Analytics API may be disabled for the Cloud project, or the grant may not
# carry the analytics scope. Neither is worth discarding a closing window over.
_ANALYTICS_OPTIONAL_STATUS_CODES = frozenset({401, 403, 404})
ANALYTICS_METRICS = (
    "views",
    "estimatedMinutesWatched",
    "averageViewDuration",
    "averageViewPercentage",
    "likes",
    "comments",
    "subscribersGained",
)


class YouTubePerformanceSnapshot(StrictSchema):
    """One immutable observation of a pipeline-published YouTube Short."""

    video_id: str = Field(..., min_length=6, max_length=64)
    thread_id: str = Field(..., min_length=1, max_length=200)
    source_platform: Platform
    source_key: str = Field(..., min_length=1, max_length=600)
    origin_account: str | None = Field(default=None, max_length=200)
    source_id: str | None = Field(default=None, max_length=300)
    hook_text: str | None = Field(default=None, max_length=120)
    metadata_title: str | None = Field(default=None, max_length=100)
    duration_seconds: float | None = Field(default=None, gt=0, le=600)
    window_hours: Literal[24, 72]
    published_at: datetime
    fetched_at: datetime
    views: int = Field(..., ge=0)
    likes: int = Field(default=0, ge=0)
    comments: int = Field(default=0, ge=0)
    analytics_views: int | None = Field(default=None, ge=0)
    estimated_minutes_watched: float | None = Field(default=None, ge=0)
    average_view_duration_seconds: float | None = Field(default=None, ge=0)
    average_view_percentage: float | None = Field(default=None, ge=0)
    subscribers_gained: int | None = Field(default=None, ge=0)

    @property
    def observed_age_hours(self) -> float:
        """How old the post actually was when read, not the window it stands for.

        A snapshot collected late still carries `window_hours` as its label, so
        this is what tells a reading taken on time apart from one recovered two
        days afterwards.
        """

        elapsed = self.fetched_at - self.published_at
        return max(0.0, elapsed.total_seconds() / 3600.0)


@dataclass(frozen=True, slots=True)
class DueObservation:
    """A successful publication whose bounded observation window is open."""

    video_id: str
    thread_id: str
    source_platform: Platform
    source_key: str
    origin_account: str | None
    source_id: str | None
    hook_text: str | None
    metadata_title: str | None
    duration_seconds: float | None
    window_hours: int
    published_at: datetime


@dataclass(frozen=True, slots=True)
class CollectionSummary:
    """Safe operational summary without access tokens or raw provider payloads."""

    due: int
    collected: int
    missing: int
    degraded: int = 0


class YouTubePerformanceStore:
    """Private SQLite store for immutable 24-hour and 72-hour snapshots."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        path: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        requested = (path or self.settings.youtube_performance_ledger_path).expanduser()
        self.requested_path = requested
        self.path = dedicated_storage_path(requested, "ledgers")
        self._prepare_database()

    def has_snapshot(self, video_id: str, window_hours: int) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM youtube_performance_snapshots
                WHERE video_id = ? AND window_hours = ?
                LIMIT 1
                """,
                (video_id, window_hours),
            ).fetchone()
        return row is not None

    def record(self, snapshot: YouTubePerformanceSnapshot) -> bool:
        """Insert one snapshot exactly once and report whether it was new."""

        values = snapshot.model_dump(mode="json")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO youtube_performance_snapshots (
                    video_id, thread_id, source_platform, source_key,
                    origin_account, source_id, hook_text, metadata_title,
                    duration_seconds, window_hours, published_at, fetched_at,
                    views, likes, comments, analytics_views,
                    estimated_minutes_watched, average_view_duration_seconds,
                    average_view_percentage, subscribers_gained
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    values["video_id"],
                    values["thread_id"],
                    values["source_platform"],
                    values["source_key"],
                    values["origin_account"],
                    values["source_id"],
                    values["hook_text"],
                    values["metadata_title"],
                    values["duration_seconds"],
                    values["window_hours"],
                    values["published_at"],
                    values["fetched_at"],
                    values["views"],
                    values["likes"],
                    values["comments"],
                    values["analytics_views"],
                    values["estimated_minutes_watched"],
                    values["average_view_duration_seconds"],
                    values["average_view_percentage"],
                    values["subscribers_gained"],
                ),
            )
            connection.commit()
        return cursor.rowcount == 1

    def snapshots(self, *, window_hours: int | None = None) -> list[YouTubePerformanceSnapshot]:
        query = "SELECT * FROM youtube_performance_snapshots"
        parameters: tuple[Any, ...] = ()
        if window_hours is not None:
            query += " WHERE window_hours = ?"
            parameters = (window_hours,)
        query += " ORDER BY fetched_at DESC"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        # SELECT * returns whatever columns the file happens to carry, and the
        # snapshot schema forbids extras, so one column added by a branch
        # running against the same private ledger makes every row unreadable.
        # That is what happened on 2026-08-12: a `metrics_source` column left by
        # another worktree crashed the strategist on every cycle and took the
        # only publishing route down. A reader has no business failing over a
        # column it does not need.
        known = set(YouTubePerformanceSnapshot.model_fields)
        snapshots: list[YouTubePerformanceSnapshot] = []
        for row in rows:
            payload = {key: value for key, value in dict(row).items() if key in known}
            payload.pop("id", None)
            snapshots.append(YouTubePerformanceSnapshot.model_validate(payload))
        return snapshots

    def account_scores(self) -> dict[str, float]:
        """Return small, relative source-account bonuses from mature snapshots."""

        snapshots = self.snapshots(window_hours=72)
        if len(snapshots) < 3:
            return {}
        scored = sorted(
            (
                (_snapshot_quality_score(snapshot), snapshot)
                for snapshot in snapshots
                if snapshot.origin_account
            ),
            key=lambda item: (item[0], item[1].video_id),
        )
        if len(scored) < 3:
            return {}
        denominator = max(1, len(scored) - 1)
        grouped: dict[str, list[float]] = defaultdict(list)
        for index, (_score, snapshot) in enumerate(scored):
            percentile = index / denominator
            bonus = (percentile - 0.5) * 8.0
            grouped[snapshot.origin_account.casefold().lstrip("@")].append(bonus)
        return {
            account: round(max(-4.0, min(4.0, sum(values) / len(values))), 2)
            for account, values in grouped.items()
        }

    def learned_instructions(self) -> tuple[str, ...]:
        """Return conservative aggregate guidance only after enough mature posts."""

        snapshots = self.snapshots(window_hours=72)
        if len(snapshots) < 3:
            return ()
        ranked = sorted(
            snapshots,
            key=lambda snapshot: (_snapshot_quality_score(snapshot), snapshot.video_id),
            reverse=True,
        )
        top = ranked[: max(2, math.ceil(len(ranked) / 2))]
        instructions: list[str] = []
        durations = sorted(
            snapshot.duration_seconds
            for snapshot in top
            if snapshot.duration_seconds is not None
        )
        if durations:
            midpoint = durations[len(durations) // 2]
            instructions.append(
                "Owned-post results weakly favor edits near "
                f"{midpoint:.0f} seconds; preserve a complete point over exact timing."
            )
        title_lengths = sorted(
            len(snapshot.metadata_title.split())
            for snapshot in top
            if snapshot.metadata_title
        )
        if title_lengths:
            midpoint = title_lengths[len(title_lengths) // 2]
            instructions.append(
                "Higher-performing owned posts used roughly "
                f"{midpoint} title words; keep wording source-grounded."
            )
        positive_accounts = [
            account
            for account, score in sorted(
                self.account_scores().items(),
                key=lambda item: (-item[1], item[0]),
            )
            if score > 0
        ][:3]
        if positive_accounts:
            instructions.append(
                "Recent owned-post results favor source accounts: "
                + ", ".join(positive_accounts)
                + "; this is a tie-breaker, never a rights or quality override."
            )
        return tuple(instructions[:3])

    def _prepare_database(self) -> None:
        ensure_dedicated_storage_directory(self.requested_path.parent, "ledgers")
        migrate_legacy_sqlite(
            self.requested_path,
            self.path,
            category="ledgers",
        )
        secure_private_file(self.path, category="ledgers")
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS youtube_performance_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    source_platform TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    origin_account TEXT,
                    source_id TEXT,
                    hook_text TEXT,
                    metadata_title TEXT,
                    duration_seconds REAL,
                    window_hours INTEGER NOT NULL CHECK (window_hours IN (24, 72)),
                    published_at TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    views INTEGER NOT NULL,
                    likes INTEGER NOT NULL,
                    comments INTEGER NOT NULL,
                    analytics_views INTEGER,
                    estimated_minutes_watched REAL,
                    average_view_duration_seconds REAL,
                    average_view_percentage REAL,
                    subscribers_gained INTEGER,
                    UNIQUE (video_id, window_hours)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS youtube_performance_window_idx
                ON youtube_performance_snapshots (window_hours, fetched_at DESC)
                """
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        self._tighten_permissions()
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
            self._tighten_permissions()

    def _tighten_permissions(self) -> None:
        secure_private_file(self.path, category="ledgers")
        for suffix in ("-wal", "-shm"):
            secure_private_file(Path(f"{self.path}{suffix}"), category="ledgers")


class YouTubePerformanceService:
    """Fetch due owned-post metrics without participating in publication."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        token_source: AccessTokenSource | None = None,
        publish_ledger: PublishLedger | None = None,
        store: YouTubePerformanceStore | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(
            timeout=self.settings.request_timeout_seconds
        )
        self._owns_client = client is None
        self._token_source = token_source
        if (
            self._token_source is None
            and self.settings.youtube_performance_enabled
            and not self.settings.use_mock_publisher
        ):
            self._token_source = build_access_token_source(
                "youtube", self.settings, client=self._client
            )
        self.publish_ledger = publish_ledger or PublishLedger(settings=self.settings)
        self.store = store or YouTubePerformanceStore(settings=self.settings)

    async def __aenter__(self) -> "YouTubePerformanceService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._token_source is not None:
            await self._token_source.aclose()
        if self._owns_client:
            await self._client.aclose()

    async def collect_due(
        self,
        *,
        now: datetime | None = None,
    ) -> CollectionSummary:
        """Collect only open, unobserved windows and return a safe summary."""

        # Gate on the publisher mock, not the bare master flag: a live publisher
        # with MOCK_MODE left on still produces real posts worth measuring, and
        # use_mock_publisher already falls back to mock_mode when unset.
        if (
            not self.settings.youtube_performance_enabled
            or self.settings.use_mock_publisher
        ):
            return CollectionSummary(due=0, collected=0, missing=0)
        instant = _aware_utc(now or datetime.now(timezone.utc))
        self._require_performance_scopes()
        due = self._due_observations(instant)
        if not due:
            return CollectionSummary(due=0, collected=0, missing=0)

        statistics = await self._fetch_video_statistics(
            list(dict.fromkeys(item.video_id for item in due))
        )
        collected = 0
        missing = 0
        degraded = 0
        for observation in due:
            public_metrics = statistics.get(observation.video_id)
            if public_metrics is None:
                missing += 1
                continue
            try:
                analytics = await self._fetch_video_analytics(observation, instant)
            except httpx.HTTPStatusError as exc:
                # An observation window closes permanently, so a channel-level
                # analytics problem must not also cost us the public metrics.
                # Record what is available and leave the analytics fields null.
                if exc.response.status_code not in _ANALYTICS_OPTIONAL_STATUS_CODES:
                    raise
                analytics = {}
                degraded += 1
            snapshot = YouTubePerformanceSnapshot(
                video_id=observation.video_id,
                thread_id=observation.thread_id,
                source_platform=observation.source_platform,
                source_key=observation.source_key,
                origin_account=observation.origin_account,
                source_id=observation.source_id,
                hook_text=observation.hook_text,
                metadata_title=observation.metadata_title,
                duration_seconds=observation.duration_seconds,
                window_hours=observation.window_hours,
                published_at=observation.published_at,
                fetched_at=instant,
                views=public_metrics["views"],
                likes=public_metrics["likes"],
                comments=public_metrics["comments"],
                analytics_views=_optional_nonnegative_int(analytics.get("views")),
                estimated_minutes_watched=_optional_nonnegative_float(
                    analytics.get("estimatedMinutesWatched")
                ),
                average_view_duration_seconds=_optional_nonnegative_float(
                    analytics.get("averageViewDuration")
                ),
                average_view_percentage=_optional_nonnegative_float(
                    analytics.get("averageViewPercentage")
                ),
                subscribers_gained=_optional_nonnegative_int(
                    analytics.get("subscribersGained")
                ),
            )
            if self.store.record(snapshot):
                collected += 1
        return CollectionSummary(
            due=len(due),
            collected=collected,
            missing=missing,
            degraded=degraded,
        )

    def _due_observations(self, now: datetime) -> list[DueObservation]:
        records = self.publish_ledger.successful_publications(
            destination_platform=Platform.YOUTUBE_SHORTS,
            limit=500,
        )
        due: list[DueObservation] = []
        for record in records:
            video_id = _publication_video_id(record)
            if video_id is None:
                continue
            try:
                published_at = _aware_utc(datetime.fromisoformat(str(record["updated_at"])))
                source_platform = Platform(str(record["source_platform"]))
            except (KeyError, TypeError, ValueError):
                continue
            age = now - published_at
            for window_hours in OBSERVATION_WINDOWS_HOURS:
                opens_at = timedelta(hours=window_hours)
                closes_at = timedelta(
                    hours=window_hours + OBSERVATION_MAX_LATENESS_HOURS
                )
                if not opens_at <= age < closes_at:
                    continue
                if self.store.has_snapshot(video_id, window_hours):
                    continue
                due.append(
                    DueObservation(
                        video_id=video_id,
                        thread_id=str(record["thread_id"])[:200],
                        source_platform=source_platform,
                        source_key=str(record["source_key"])[:600],
                        origin_account=_record_optional_text(record, "origin_account", 200),
                        source_id=_record_optional_text(record, "source_id", 300),
                        hook_text=_record_optional_text(record, "hook_text", 120),
                        metadata_title=_record_optional_text(
                            record, "metadata_title", 100
                        ),
                        duration_seconds=_record_optional_float(
                            record, "duration_seconds"
                        ),
                        window_hours=window_hours,
                        published_at=published_at,
                    )
                )
                if len(due) >= self.settings.youtube_performance_max_items_per_poll:
                    return due
        return due

    @retry(
        retry=retry_if_exception(lambda exc: _is_retryable_exception(exc)),
        wait=wait_exponential(multiplier=1, min=1, max=15),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _fetch_video_statistics(
        self,
        video_ids: list[str],
    ) -> dict[str, dict[str, int]]:
        token = await self._access_token()
        response = await self._client.get(
            self._api_url(
                self.settings.youtube_api_base_url,
                "/videos",
                official_host=YOUTUBE_DATA_API_HOST,
            ),
            params={
                "part": "statistics",
                "id": ",".join(video_ids[:50]),
                "fields": "items(id,statistics(viewCount,likeCount,commentCount))",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        payload = response.json()
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise ValueError("YouTube statistics response did not contain an item list")
        parsed: dict[str, dict[str, int]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            video_id = str(item.get("id") or "")
            stats = item.get("statistics")
            if not YOUTUBE_VIDEO_ID_PATTERN.fullmatch(video_id) or not isinstance(
                stats, dict
            ):
                continue
            parsed[video_id] = {
                "views": _nonnegative_int(stats.get("viewCount"), "viewCount"),
                "likes": _nonnegative_int(stats.get("likeCount", 0), "likeCount"),
                "comments": _nonnegative_int(
                    stats.get("commentCount", 0), "commentCount"
                ),
            }
        return parsed

    @retry(
        retry=retry_if_exception(lambda exc: _is_retryable_exception(exc)),
        wait=wait_exponential(multiplier=1, min=1, max=15),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _fetch_video_analytics(
        self,
        observation: DueObservation,
        now: datetime,
    ) -> dict[str, int | float]:
        token = await self._access_token()
        response = await self._client.get(
            self._api_url(
                self.settings.youtube_analytics_base_url,
                "/reports",
                official_host=YOUTUBE_ANALYTICS_API_HOST,
            ),
            params={
                "ids": "channel==MINE",
                "startDate": observation.published_at.date().isoformat(),
                "endDate": now.date().isoformat(),
                "metrics": ",".join(ANALYTICS_METRICS),
                "filters": f"video=={observation.video_id}",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("YouTube analytics response was not an object")
        rows = payload.get("rows")
        if rows is None:
            return {}
        headers = payload.get("columnHeaders")
        if (
            not isinstance(headers, list)
            or not isinstance(rows, list)
            or len(rows) > 1
        ):
            raise ValueError("YouTube analytics response shape was invalid")
        if not rows:
            return {}
        row = rows[0]
        if not isinstance(row, list) or len(row) != len(headers):
            raise ValueError("YouTube analytics row did not match its headers")
        names: list[str] = []
        for header in headers:
            if not isinstance(header, dict) or not isinstance(header.get("name"), str):
                raise ValueError("YouTube analytics headers were invalid")
            names.append(header["name"])
        return {
            name: value
            for name, value in zip(names, row, strict=True)
            if name in ANALYTICS_METRICS
        }

    def _require_performance_scopes(self) -> None:
        if not self.settings.oauth_refresh_enabled:
            return
        record = OAuthTokenStore(self.settings.oauth_token_store_path).load("youtube")
        if record is None:
            raise ValueError("YouTube performance collection requires OAuth authorization")
        granted = {scope.casefold() for scope in record.scopes}
        missing = {
            scope
            for scope in REQUIRED_YOUTUBE_PERFORMANCE_SCOPES
            if scope.casefold() not in granted
        }
        if missing:
            raise ValueError(
                "YouTube OAuth must be reauthorized for performance scope(s): "
                + ", ".join(sorted(missing))
            )

    async def _access_token(self) -> str:
        if self._token_source is not None:
            return await self._token_source.access_token()
        token = secret_value(self.settings.youtube_access_token)
        if token is None:
            raise ValueError(
                "YouTube performance collection requires a YouTube access token"
            )
        return token

    def _api_url(
        self,
        base_url: Any,
        path: str,
        *,
        official_host: str,
    ) -> str:
        url = httpx.URL(f"{str(base_url).rstrip('/')}/{path.lstrip('/')}")
        if not self.settings.publisher_allow_test_endpoints and (
            url.scheme != "https" or url.host != official_host
        ):
            raise ValueError(
                "YouTube performance requests must use an official HTTPS API host"
            )
        if url.username or url.password:
            raise ValueError("YouTube performance API URL must not contain credentials")
        return str(url)


def load_youtube_performance_account_scores(
    settings: Settings | None = None,
) -> dict[str, float]:
    """Load mature source-account performance bonuses when the store exists."""

    resolved = settings or get_settings()
    if not resolved.youtube_performance_enabled:
        return {}
    return YouTubePerformanceStore(settings=resolved).account_scores()


def learned_youtube_performance_instructions(
    settings: Settings | None = None,
) -> tuple[str, ...]:
    """Load bounded aggregate guidance for metadata generation."""

    resolved = settings or get_settings()
    if not resolved.youtube_performance_enabled:
        return ()
    return YouTubePerformanceStore(settings=resolved).learned_instructions()


def _snapshot_quality_score(snapshot: YouTubePerformanceSnapshot) -> float:
    views = max(0, snapshot.views)
    like_rate = snapshot.likes / max(1, views)
    comment_rate = snapshot.comments / max(1, views)
    # Views only ever grow, so comparing raw totals ranks posts by how late the
    # scheduler happened to read them. Rate them against the window they stand
    # for instead; an on-time reading is unchanged by this.
    views = round(
        views * (snapshot.window_hours / max(1.0, snapshot.observed_age_hours))
    )
    retention = (snapshot.average_view_percentage or 0.0) / 20.0
    subscribers = min(3.0, float(snapshot.subscribers_gained or 0))
    return (
        math.log1p(views)
        + min(5.0, like_rate * 100.0)
        + min(5.0, comment_rate * 300.0)
        + retention
        + subscribers
    )


def _publication_video_id(record: Mapping[str, Any]) -> str | None:
    direct = str(record.get("publication_id") or "").strip()
    if YOUTUBE_VIDEO_ID_PATTERN.fullmatch(direct):
        return direct
    raw_url = str(record.get("url") or "").strip()
    if not raw_url:
        return None
    parsed = urlsplit(raw_url)
    host = (parsed.hostname or "").casefold()
    candidate = ""
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if parsed.path.startswith("/shorts/"):
            candidate = parsed.path.split("/", 3)[2]
        elif parsed.path == "/watch":
            candidate = (parse_qs(parsed.query).get("v") or [""])[0]
    elif host == "youtu.be":
        candidate = parsed.path.lstrip("/").split("/", 1)[0]
    return candidate if YOUTUBE_VIDEO_ID_PATTERN.fullmatch(candidate) else None


def _record_optional_text(
    record: Mapping[str, Any],
    key: str,
    limit: int,
) -> str | None:
    value = record.get(key)
    if value is None:
        return None
    normalized = " ".join(str(value).split())
    return normalized[:limit] or None


def _record_optional_float(
    record: Mapping[str, Any],
    key: str,
) -> float | None:
    value = record.get(key)
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and 0 < parsed <= 600 else None


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("YouTube performance timestamps must include a timezone")
    return value.astimezone(timezone.utc)


def _nonnegative_int(value: Any, label: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"YouTube {label} was not an integer") from None
    if parsed < 0:
        raise ValueError(f"YouTube {label} must not be negative")
    return parsed


def _optional_nonnegative_int(value: Any) -> int | None:
    if value is None:
        return None
    return _nonnegative_int(value, "analytics metric")


def _optional_nonnegative_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise ValueError("YouTube analytics metric was not numeric") from None
    if not math.isfinite(parsed) or parsed < 0:
        raise ValueError("YouTube analytics metric must be finite and non-negative")
    return parsed


def _raise_for_retryable_status(response: httpx.Response) -> None:
    if response.status_code in RETRYABLE_HTTP_STATUS_CODES:
        raise httpx.HTTPStatusError(
            f"retryable YouTube response: {response.status_code}",
            request=response.request,
            response=response,
        )


def _is_retryable_exception(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code in RETRYABLE_HTTP_STATUS_CODES
    )


__all__ = [
    "CollectionSummary",
    "OBSERVATION_WINDOWS_HOURS",
    "REQUIRED_YOUTUBE_PERFORMANCE_SCOPES",
    "YouTubePerformanceService",
    "YouTubePerformanceSnapshot",
    "YouTubePerformanceStore",
    "learned_youtube_performance_instructions",
    "load_youtube_performance_account_scores",
]
