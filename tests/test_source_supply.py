from __future__ import annotations

from datetime import datetime, timezone

from config import Settings
from services.source_supply import build_source_supply_forecast


def test_source_supply_reports_runway_and_event_aware_retry() -> None:
    settings = Settings(
        scheduler_youtube_daily_post_goal_enabled=True,
        weekly_digest_youtube_daily_target=1,
        candidate_queue_target_depth=2,
        supervisor_no_candidate_max_backoff_seconds=7200,
    )

    quiet = build_source_supply_forecast(
        settings,
        ready_items=0,
        healthy_sources=1,
        blocker="discovery_already_used",
        now=datetime(2026, 9, 25, tzinfo=timezone.utc),
    )
    active = build_source_supply_forecast(
        settings,
        ready_items=2,
        healthy_sources=1,
        blocker=None,
        now=datetime(2026, 10, 8, tzinfo=timezone.utc),
    )

    assert quiet.drought_active is True
    assert quiet.runway_days == 0
    assert quiet.recommended_retry_seconds == 7200
    assert active.runway_days == 2
    assert active.tournament_activity == "Shanghai Masters:active"
    assert active.recommended_retry_seconds == 900
