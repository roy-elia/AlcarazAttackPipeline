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
                    {"name": "views"},
                    {"name": "estimatedMinutesWatched"},
                    {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"},
                    {"name": "likes"},
                    {"name": "comments"},
                    {"name": "subscribersGained"},
                ],
                "rows": [[1400, 620.5, 24.8, 68.9, 115, 17, 4]],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(hours=25)
            )

    assert summary.due == 1
    assert summary.collected == 1
    assert summary.missing == 0
    assert len(observed_requests) == 2
    snapshot = YouTubePerformanceStore(settings=settings).snapshots()[0]
    assert snapshot.window_hours == 24
    assert snapshot.views == 1500
    assert snapshot.average_view_percentage == 68.9
    assert snapshot.subscribers_gained == 4
    assert snapshot.origin_account == "tenniscreator"


@pytest.mark.asyncio
async def test_collect_due_makes_no_request_outside_observation_window(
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
                    {"name": "views"},
                    {"name": "estimatedMinutesWatched"},
                    {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"},
                    {"name": "likes"},
                    {"name": "comments"},
                    {"name": "subscribersGained"},
                ],
                "rows": [[1150, 410.0, 21.4, 61.2, 80, 6, 2]],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(hours=25)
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
                now=published_at + timedelta(hours=25)
            )

    assert summary.due == 0
    assert summary.collected == 0


@pytest.mark.asyncio
async def test_collect_due_recovers_a_window_the_poll_cadence_missed(
    tmp_path: Path,
) -> None:
    """A poll that arrives after the window closed still records the observation.

    The collector only runs when the supervisor cycles, and cycling is bursty:
    two days passed between cycles on 9-11 August 2026, which silently cost the
    72-hour observation of a real published Short. A window nobody polled is
    worth recording late; the snapshot carries its own age, so lateness stays
    visible rather than being disguised as an on-time reading.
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
                            "id": "VideoId1234",
                            "statistics": {
                                "viewCount": "2335",
                                "likeCount": "29",
                                "commentCount": "3",
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "columnHeaders": [
                    {"name": "views"},
                    {"name": "estimatedMinutesWatched"},
                    {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"},
                    {"name": "likes"},
                    {"name": "comments"},
                    {"name": "subscribersGained"},
                ],
                "rows": [[2300, 900.0, 23.4, 61.0, 29, 3, 5]],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(hours=118)
            )

    # The 24-hour window is long past its own bound by now and stays abandoned;
    # only the 72-hour reading is still close enough to mean what it says.
    assert summary.due == 1
    assert summary.collected == 1
    store = YouTubePerformanceStore(settings=settings)
    recovered = store.snapshots()
    assert [snapshot.window_hours for snapshot in recovered] == [72]
    assert recovered[0].observed_age_hours == pytest.approx(118.0, abs=0.1)


@pytest.mark.asyncio
async def test_collect_due_abandons_a_window_past_the_lateness_bound(
    tmp_path: Path,
) -> None:
    """Past the bound a reading is not a late 72-hour number but a different one."""

    settings = _live_settings(tmp_path)
    ledger = PublishLedger(settings=settings)
    record = _published_record(ledger)
    published_at = datetime.fromisoformat(str(record["updated_at"]))

    def forbidden(_request: httpx.Request) -> httpx.Response:
        pytest.fail("collector reopened a window that is far too old to compare")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        async with YouTubePerformanceService(
            settings=settings,
            client=client,
            publish_ledger=ledger,
        ) as service:
            summary = await service.collect_due(
                now=published_at + timedelta(days=14)
            )

    assert summary.due == 0
    assert summary.collected == 0


def test_scoring_does_not_reward_a_snapshot_for_being_collected_late(
    tmp_path: Path,
) -> None:
    """Rank by accumulation rate, so poll timing cannot outrank real performance.

    Raw views only ever grow, so widening the collection window would otherwise
    hand the top rank to whichever post the scheduler happened to read latest.
    """

    settings = _settings(tmp_path)
    store = YouTubePerformanceStore(settings=settings)
    instant = datetime(2026, 7, 1, tzinfo=timezone.utc)
    # "punctual" accumulated 6000 views in 72h; "late" only 6500 in 120h, a
    # materially worse rate that raw totals would have ranked higher.
    samples = (
        ("VideoA12345", "punctual", 6000, 400, 72),
        ("VideoB12345", "late", 6500, 400, 120),
        ("VideoC12345", "punctual", 5800, 380, 73),
    )
    for index, (video_id, account, views, likes, age_hours) in enumerate(samples):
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
                duration_seconds=36.0,
                window_hours=72,
                published_at=instant,
                fetched_at=instant + timedelta(hours=age_hours),
                views=views,
                likes=likes,
                comments=2,
                analytics_views=views,
                estimated_minutes_watched=100.0,
                average_view_duration_seconds=24.0,
                average_view_percentage=60.0,
                subscribers_gained=2,
            )
        )

    scores = store.account_scores()
    assert scores["punctual"] > scores["late"]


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


def test_a_column_from_another_branch_does_not_make_rows_unreadable(
    tmp_path: Path,
) -> None:
    """A ledger is shared state; a reader must not fail over a column it ignores.

    On 2026-08-12 another worktree running against this same private file left a
    `metrics_source` column behind. The snapshot schema forbids extras, so every
    row became unreadable, the strategist raised on each cycle, and the only
    publishing route stopped for a day.
    """

    import sqlite3

    settings = _settings(tmp_path)
    store = YouTubePerformanceStore(settings=settings)
    instant = datetime(2026, 8, 1, tzinfo=timezone.utc)
    store.record(
        YouTubePerformanceSnapshot(
            video_id="VideoZ12345",
            thread_id="thread-z",
            source_platform=Platform.TIKTOK,
            source_key="tiktok:z",
            origin_account="creator",
            source_id="source-z",
            hook_text="Grounded hook",
            metadata_title="A concise tennis title",
            duration_seconds=36.0,
            window_hours=72,
            published_at=instant,
            fetched_at=instant + timedelta(hours=72),
            views=1000,
            likes=50,
            comments=3,
        )
    )
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "ALTER TABLE youtube_performance_snapshots "
            "ADD COLUMN metrics_source TEXT DEFAULT 'analytics_window'"
        )

    recovered = YouTubePerformanceStore(settings=settings).snapshots()

    assert [snapshot.video_id for snapshot in recovered] == ["VideoZ12345"]
