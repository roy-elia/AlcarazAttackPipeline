"""Hermetic tests for owned YouTube post-performance learning."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from config import Settings
from models import Platform
from services.publish_ledger import PublishLedger
from services.youtube_performance import (
    AnalyticsNotEnabledError,
    WindowMetrics,
    YouTubePerformanceService,
    YouTubePerformanceSnapshot,
    YouTubePerformanceStore,
)


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "mock_mode": False,
        "mock_scraper": True,
        "mock_strategist": True,
        "mock_renderer": True,
        "mock_telegram": True,
        "mock_optimizer": True,
        "mock_publisher": True,
        "youtube_performance_enabled": True,
        "youtube_access_token": "test-access-token",
        "publish_ledger_path": tmp_path / "publish.sqlite",
        "youtube_performance_ledger_path": tmp_path / "performance.sqlite",
        "publisher_allow_test_endpoints": True,
    }
    values.update(overrides)
    return Settings(**values, _env_file=None)


def _live_settings(tmp_path: Path, **overrides: object) -> Settings:
    """Build the deployed shape: a live publisher under the master mock flag.

    Live publishing implies a live renderer and approval service, so the mocks
    have to come off together. This mirrors the real deployment, where
    MOCK_MODE stays true while every individual service mock is false.
    """

    values: dict[str, object] = {
        "mock_mode": True,
        "mock_publisher": False,
        "mock_renderer": False,
        "mock_telegram": False,
        "telegram_bot_token": "test-bot-token",
        "telegram_chat_id": "test-chat-id",
        "telegram_allowed_user_ids": {1},
        "source_rights_confirmed": True,
        "approved_source_accounts": {"tenniscreator"},
        "youtube_performance_enabled": True,
        "youtube_access_token": "test-access-token",
        "publish_ledger_path": tmp_path / "publish.sqlite",
        "youtube_performance_ledger_path": tmp_path / "performance.sqlite",
        "publisher_allow_test_endpoints": True,
    }
    values.update(overrides)
    return Settings(**values, _env_file=None)


def _published_record(
    ledger: PublishLedger,
    *,
    thread_id: str = "thread-one",
    video_id: str = "VideoId1234",
    account: str = "tenniscreator",
    duration_seconds: float = 36.0,
) -> dict[str, object]:
    ledger.claim(
        thread_id=thread_id,
        source_platform=Platform.TIKTOK,
        source_key=f"tiktok:{thread_id}",
        destination_platform=Platform.YOUTUBE_SHORTS,
        render_id=f"render-{thread_id}",
        content_sha256=(thread_id[0] * 64),
        origin_account=account,
        source_id=f"source-{thread_id}",
        hook_text="A rally turns at full stretch",
        metadata_title="Alcaraz turns defense into attack",
        duration_seconds=duration_seconds,
    )
    ledger.mark_success(
        thread_id=thread_id,
        platform=Platform.YOUTUBE_SHORTS,
        render_id=f"render-{thread_id}",
        url=f"https://youtube.com/shorts/{video_id}",
        publication_id=video_id,
    )
    return ledger.successful_publications(
        destination_platform=Platform.YOUTUBE_SHORTS
    )[0]


@pytest.mark.asyncio
async def test_collect_due_batches_statistics_and_records_analytics(
    tmp_path: Path,
) -> None:
    settings = _live_settings(tmp_path)
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))
    observed_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed_requests.append(request)
        assert request.headers["Authorization"] == "Bearer test-access-token"
        if request.url.path.endswith("/videos"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "VideoId1234",
                            "statistics": {
                                "viewCount": "1500",
                                "likeCount": "120",
                                "commentCount": "18",
                            },
                        }
                    ]
                },
            )
        assert request.url.path.endswith("/reports")
        assert request.url.params["filters"] == "video==VideoId1234"
        return httpx.Response(
            200,
            json={
                "columnHeaders": [
                    {"name": "day"},
                    {"name": "views"},
                    {"name": "estimatedMinutesWatched"},
                    {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"},
                    {"name": "likes"},
                    {"name": "comments"},
                    {"name": "subscribersGained"},
                ],
                "rows": [["2026-07-02", 1400, 620.5, 24.8, 68.9, 115, 17, 4]],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(hours=73)
            )

    assert summary.due == 1
    assert summary.collected == 1
    assert summary.missing == 0
    assert len(observed_requests) == 2
    snapshot = YouTubePerformanceStore(settings=settings).snapshots()[0]
    assert snapshot.window_hours == 24
    # 1400 from the analytics day series, not the 1500 channel-cumulative figure
    # the public statistics report. The cumulative number keeps climbing after
    # the window shuts, so only the windowed one compares between videos.
    assert snapshot.views == 1400
    assert snapshot.metrics_source == "analytics_window"
    assert snapshot.average_view_percentage == 68.9
    assert snapshot.subscribers_gained == 4
    assert snapshot.origin_account == "tenniscreator"


@pytest.mark.asyncio
async def test_a_window_is_still_collected_weeks_after_it_closed(
    tmp_path: Path,
) -> None:
    """Downtime must delay a measurement, never destroy it.

    The collector used to require the machine to be awake inside a fixed grace
    period; a laptop asleep across those hours lost the window permanently. Two
    of the first six real snapshots were lost exactly this way. The analytics
    day series is historical, so a late read is an accurate read.
    """

    settings = _live_settings(tmp_path)
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))
    report_ranges: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/videos"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": str(record["publication_id"]),
                            "statistics": {
                                "viewCount": "99999",
                                "likeCount": "500",
                                "commentCount": "40",
                            },
                        }
                    ]
                },
            )
        report_ranges.append(
            (
                request.url.params["startDate"],
                request.url.params["endDate"],
            )
        )
        return httpx.Response(
            200,
            json={
                "columnHeaders": [
                    {"name": "day"},
                    {"name": "views"},
                    {"name": "estimatedMinutesWatched"},
                    {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"},
                    {"name": "likes"},
                    {"name": "comments"},
                    {"name": "subscribersGained"},
                ],
                "rows": [["2026-07-02", 900, 300.0, 20.0, 55.0, 40, 3, 1]],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(days=30)
            )

    assert summary.due == 2
    assert summary.collected == 2
    snapshots = {
        snapshot.window_hours: snapshot
        for snapshot in YouTubePerformanceStore(settings=settings).snapshots()
    }
    # The window's own days, not the 99,999 the channel had accumulated by now.
    assert snapshots[24].views == 900
    assert snapshots[24].average_view_percentage == 55.0
    # The publication day counts as day one. A Short earns most of its traffic
    # in the first hours, so a window that skipped that day would miss the
    # launch spike the metadata is being tuned to produce.
    publication_day = published_at.date().isoformat()
    assert {start for start, _end in report_ranges} == {publication_day}
    assert sorted(end for _start, end in report_ranges) == [
        publication_day,
        (published_at.date() + timedelta(days=2)).isoformat(),
    ]


@pytest.mark.asyncio
async def test_analytics_averages_are_weighted_by_each_day_views(
    tmp_path: Path,
) -> None:
    """A two-view tail day must not count as much as a nine-hundred-view day.

    Short-form view curves decay hard, and the quiet tail days carry the wild
    retention percentages - one real day in this channel's history reads 127%.
    An unweighted mean would let those days dominate the number.
    """

    settings = _live_settings(tmp_path)
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/videos"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": str(record["publication_id"]),
                            "statistics": {
                                "viewCount": "1000",
                                "likeCount": "10",
                                "commentCount": "1",
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "columnHeaders": [
                    {"name": "day"},
                    {"name": "views"},
                    {"name": "estimatedMinutesWatched"},
                    {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"},
                    {"name": "likes"},
                    {"name": "comments"},
                    {"name": "subscribersGained"},
                ],
                "rows": [
                    ["2026-07-02", 900, 300.0, 20.0, 50.0, 40, 3, 1],
                    ["2026-07-03", 100, 40.0, 30.0, 150.0, 5, 0, 0],
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            await service.collect_due(now=published_at + timedelta(days=30))

    snapshot = {
        item.window_hours: item
        for item in YouTubePerformanceStore(settings=settings).snapshots()
    }[24]
    assert snapshot.views == 1000
    assert snapshot.likes == 45
    # (900*50 + 100*150) / 1000 == 60, not the unweighted mean of 100.
    assert snapshot.average_view_percentage == pytest.approx(60.0)


@pytest.mark.asyncio
async def test_a_disabled_analytics_api_is_raised_not_degraded(
    tmp_path: Path,
) -> None:
    """A project-wide outage must not masquerade as a per-video gap.

    This is how six consecutive snapshots were written with every analytics
    column null and nobody noticed: 403 was folded into the degraded count.
    """

    settings = _live_settings(tmp_path)
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/videos"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": str(record["publication_id"]),
                            "statistics": {
                                "viewCount": "10",
                                "likeCount": "1",
                                "commentCount": "0",
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            403,
            json={
                "error": {
                    "code": 403,
                    "message": "YouTube Analytics API has not been used in project",
                    "errors": [{"reason": "accessNotConfigured"}],
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            with pytest.raises(AnalyticsNotEnabledError):
                await service.collect_due(now=published_at + timedelta(days=30))


def test_repair_restates_counts_and_leaves_settled_rows_alone(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    store = YouTubePerformanceStore(settings=settings)
    instant = datetime(2026, 7, 5, tzinfo=timezone.utc)

    def _snapshot(video_id: str, **overrides: object) -> YouTubePerformanceSnapshot:
        values: dict[str, object] = {
            "video_id": video_id,
            "thread_id": "thread",
            "source_platform": Platform.TIKTOK,
            "source_key": "tiktok:key",
            "window_hours": 24,
            "published_at": instant,
            "fetched_at": instant,
            "views": 100,
            "likes": 5,
            "comments": 1,
        }
        values.update(overrides)
        return YouTubePerformanceSnapshot(**values)

    store.record(_snapshot("BlankVideo1"))
    store.record(
        _snapshot(
            "SettledVid1",
            analytics_views=42,
            average_view_percentage=61.0,
            metrics_source="analytics_window",
        )
    )

    assert [row[0] for row in store.rows_needing_repair()] == ["BlankVideo1"]

    repair = WindowMetrics(
        views=777,
        likes=9,
        comments=2,
        estimated_minutes_watched=120.0,
        average_view_duration_seconds=18.0,
        average_view_percentage=72.5,
        subscribers_gained=3,
    )
    assert store.fill_analytics("BlankVideo1", 24, repair) is True
    # Already stated in the window's own currency, so it is not recomputed.
    assert store.fill_analytics("SettledVid1", 24, repair) is False

    repaired = {item.video_id: item for item in store.snapshots()}
    # The counts are restated too, not just the analytics columns: a cumulative
    # total sitting in a windowed column is what makes 72h read lower than 24h.
    assert repaired["BlankVideo1"].views == 777
    assert repaired["BlankVideo1"].likes == 9
    assert repaired["BlankVideo1"].average_view_percentage == 72.5
    assert repaired["BlankVideo1"].metrics_source == "analytics_window"
    assert repaired["SettledVid1"].views == 100
    assert repaired["SettledVid1"].analytics_views == 42

    # Idempotent: a second pass finds nothing left to do.
    assert store.rows_needing_repair() == []


def test_repair_candidates_respect_the_per_poll_ceiling(tmp_path: Path) -> None:
    """Repair costs one API call per row, so a backlog must drain, not burst."""

    settings = _settings(tmp_path, youtube_performance_max_items_per_poll=2)
    store = YouTubePerformanceStore(settings=settings)
    instant = datetime(2026, 7, 5, tzinfo=timezone.utc)
    for index in range(5):
        store.record(
            YouTubePerformanceSnapshot(
                video_id=f"Backlog{index:05d}",
                thread_id="thread",
                source_platform=Platform.TIKTOK,
                source_key=f"tiktok:key-{index}",
                window_hours=24,
                published_at=instant,
                fetched_at=instant,
                views=10,
            )
        )

    assert len(store.rows_needing_repair()) == 5
    assert len(store.rows_needing_repair(limit=2)) == 2


@pytest.mark.asyncio
async def test_collect_due_makes_no_request_before_an_observation_is_due(
    tmp_path: Path,
) -> None:
    # Live publisher, so the window is the only thing that can suppress the call.
    settings = _live_settings(tmp_path)
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))

    def forbidden(_request: httpx.Request) -> httpx.Response:
        pytest.fail("collector made a network request before an observation was due")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(hours=12)
            )

    assert summary.due == 0
    assert summary.collected == 0


@pytest.mark.asyncio
async def test_collect_due_runs_when_only_the_master_mock_flag_is_set(
    tmp_path: Path,
) -> None:
    """A live publisher under MOCK_MODE=true still produces measurable posts.

    The collector used to gate on the bare master flag, so a deployment that
    left MOCK_MODE=true while explicitly setting MOCK_PUBLISHER=false published
    real Shorts and silently recorded nothing, permanently: an observation
    window that closes unobserved can never be reopened.
    """

    settings = _live_settings(tmp_path)
    assert settings.mock_mode is True
    assert settings.use_mock_publisher is False
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/videos"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": str(record["publication_id"]),
                            "statistics": {
                                "viewCount": "1200",
                                "likeCount": "84",
                                "commentCount": "7",
                            },
                        }
                    ]
                },
            )
        assert request.url.path.endswith("/reports")
        return httpx.Response(
            200,
            json={
                "columnHeaders": [
                    {"name": "day"},
                    {"name": "views"},
                    {"name": "estimatedMinutesWatched"},
                    {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"},
                    {"name": "likes"},
                    {"name": "comments"},
                    {"name": "subscribersGained"},
                ],
                "rows": [["2026-07-02", 1150, 410.0, 21.4, 61.2, 80, 6, 2]],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(hours=73)
            )

    assert summary.due == 1
    assert summary.collected == 1


@pytest.mark.asyncio
async def test_collect_due_stays_silent_when_the_publisher_is_mocked(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    assert settings.use_mock_publisher is True
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))

    def forbidden(_request: httpx.Request) -> httpx.Response:
        pytest.fail("collector made a network request for a mocked publication")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(hours=73)
            )

    assert summary.due == 0
    assert summary.collected == 0


def test_mature_snapshots_generate_capped_account_learning(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = YouTubePerformanceStore(settings=settings)
    instant = datetime(2026, 7, 1, tzinfo=timezone.utc)
    samples = (
        ("VideoA12345", "strong", 9000, 700, 65.0, 8, 35.0),
        ("VideoB12345", "strong", 7000, 500, 58.0, 5, 37.0),
        ("VideoC12345", "weak", 500, 12, 20.0, 0, 44.0),
    )
    for index, (video_id, account, views, likes, retention, subs, duration) in enumerate(
        samples
    ):
        store.record(
            YouTubePerformanceSnapshot(
                video_id=video_id,
                thread_id=f"thread-{index}",
                source_platform=Platform.TIKTOK,
                source_key=f"tiktok:{index}",
                origin_account=account,
                source_id=f"source-{index}",
                hook_text="Grounded hook",
                metadata_title="A concise tennis title",
                duration_seconds=duration,
                window_hours=72,
                published_at=instant,
                fetched_at=instant + timedelta(hours=72),
                views=views,
                likes=likes,
                comments=index,
                analytics_views=views,
                estimated_minutes_watched=100.0,
                average_view_duration_seconds=24.0,
                average_view_percentage=retention,
                subscribers_gained=subs,
            )
        )

    scores = store.account_scores()
    assert 0 < scores["strong"] <= 4
    assert -4 <= scores["weak"] < 0
    instructions = store.learned_instructions()
    assert any("seconds" in instruction for instruction in instructions)
    assert any("title words" in instruction for instruction in instructions)
