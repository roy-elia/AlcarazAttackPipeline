"""Composing the deep weekly report from the stores."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import Settings
from models import Platform
from services.digest_report import build_deep_report
from services.youtube_performance import (
    YouTubePerformanceSnapshot,
    YouTubePerformanceStore,
)

NOW = datetime(2026, 8, 18, 9, 0, tzinfo=timezone.utc)


def _settings(tmp_path) -> Settings:
    return Settings(
        mock_mode=True,
        competitor_intelligence_ledger_path=tmp_path / "competitor.sqlite",
        youtube_performance_ledger_path=tmp_path / "performance.sqlite",
        publish_ledger_path=tmp_path / "publish_ledger.sqlite",
        telegram_review_registry_path=tmp_path / "reviews.sqlite",
        _env_file=None,
    )


def test_an_empty_deployment_reports_its_limits_instead_of_advice(tmp_path) -> None:
    """Saying there is not enough data is a real answer; inventing a tip is not."""

    report = build_deep_report(_settings(tmp_path), now=NOW)

    assert report.actions == ()
    assert report.videos == ()
    assert any("not enough" in limit.lower() for limit in report.limits)


def _snapshot(video_id: str, *, days_ago: int) -> YouTubePerformanceSnapshot:
    published = NOW - timedelta(days=days_ago)
    return YouTubePerformanceSnapshot(
        # video_id requires >= 6 chars; pad the test's short label rather than
        # relaxing the model to fit the test.
        video_id=f"video-{video_id}",
        thread_id=f"thread-{video_id}",
        source_platform=Platform.TIKTOK,
        source_key=f"tiktok:{video_id}",
        metadata_title=f"title {video_id}",
        duration_seconds=30.0,
        window_hours=24,
        published_at=published,
        fetched_at=NOW,
        views=1000,
        average_view_percentage=55.0,
    )


def test_only_posts_inside_the_period_are_reviewed_but_baseline_uses_all_of_them(
    tmp_path: Path,
) -> None:
    """The window bounds what is shown; it must not bound what medians rest on."""

    settings = _settings(tmp_path)
    store = YouTubePerformanceStore(settings=settings)
    recent_one = _snapshot("recent1", days_ago=1)
    recent_two = _snapshot("recent2", days_ago=3)
    old = _snapshot("old", days_ago=40)
    for snapshot in (recent_one, recent_two, old):
        assert store.record(snapshot)

    report = build_deep_report(settings, now=NOW, performance_store=store)

    assert {video.video_id for video in report.videos} == {
        recent_one.video_id,
        recent_two.video_id,
    }
    assert report.baseline_posts == 3
