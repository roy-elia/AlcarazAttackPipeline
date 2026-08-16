"""Tests that a scheduled capture skips itself while the ledger is still fresh."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from config import Settings
from services.competitor_intelligence import (
    CompetitorIntelligenceStore,
    CompetitorVideo,
)


NOW = datetime(2026, 8, 16, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def store(tmp_path) -> CompetitorIntelligenceStore:
    return CompetitorIntelligenceStore(
        settings=Settings(
            competitor_intelligence_ledger_path=tmp_path / "competitor.sqlite",
            mock_mode=True,
            _env_file=None,
        )
    )


def _video(video_id: str) -> CompetitorVideo:
    return CompetitorVideo(
        video_id=video_id,
        channel_id="UC123",
        channel_title="Peer AEP",
        channel_followers=2000,
        title="Alcaraz rally",
        description="",
        tags=(),
        duration_seconds=32.0,
        view_count=1000,
        like_count=10,
        comment_count=1,
        published_on="20260815",
    )


def test_an_empty_ledger_has_never_been_captured(store) -> None:
    assert store.last_captured_at() is None


def test_the_newest_observation_is_what_freshness_is_measured_from(store) -> None:
    store.record(_video("a"), observed_at=NOW - timedelta(hours=30))
    store.record(_video("b"), observed_at=NOW - timedelta(hours=2))

    assert store.last_captured_at() == NOW - timedelta(hours=2)


def test_a_fresh_ledger_is_not_due_for_recapture(store) -> None:
    """The supervisor cycles every 15 minutes; the niche does not."""

    store.record(_video("a"), observed_at=NOW - timedelta(hours=2))

    assert store.is_capture_due(max_age_hours=24, now=NOW) is False


def test_a_stale_ledger_is_due(store) -> None:
    store.record(_video("a"), observed_at=NOW - timedelta(hours=30))

    assert store.is_capture_due(max_age_hours=24, now=NOW) is True


def test_an_empty_ledger_is_always_due(store) -> None:
    assert store.is_capture_due(max_age_hours=24, now=NOW) is True


def test_no_max_age_means_always_due_so_manual_runs_are_unaffected(store) -> None:
    """A human typing the command means it now, whatever the ledger says."""

    store.record(_video("a"), observed_at=NOW)

    assert store.is_capture_due(max_age_hours=None, now=NOW) is True
