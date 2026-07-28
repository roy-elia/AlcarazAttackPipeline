"""Tests for the secret-free cached YouTube OAuth health verdict."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import Settings
from services.youtube_oauth_health import YouTubeOAuthHealthStore


NOW = datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc)


def _store(tmp_path: Path) -> YouTubeOAuthHealthStore:
    settings = Settings(
        mock_mode=True,
        youtube_oauth_health_path=tmp_path / "youtube_oauth_health.sqlite",
        youtube_oauth_health_success_ttl_seconds=3600,
        youtube_oauth_health_failure_ttl_seconds=300,
        _env_file=None,
    )
    return YouTubeOAuthHealthStore(settings, runs_dir=tmp_path)


def test_ready_health_is_private_cached_and_revision_bound(tmp_path: Path) -> None:
    store = _store(tmp_path)
    health = store.save(
        ready=True,
        reason_code="ready",
        expected_channel_id="channel-1",
        observed_channel_id="channel-1",
        token_revision="a" * 64,
        now=NOW,
    )

    assert store.current(now=NOW, token_revision="a" * 64) == health
    assert store.current(now=NOW, token_revision="b" * 64) is None
    assert store.current(
        now=NOW + timedelta(hours=1),
        token_revision="a" * 64,
    ) is None
    assert store.path.stat().st_mode & 0o777 == 0o600
    assert store.path.parent.stat().st_mode & 0o777 == 0o700


def test_failure_alert_is_consumed_once_per_reason_transition(tmp_path: Path) -> None:
    store = _store(tmp_path)
    first = store.save(
        ready=False,
        reason_code="oauth_refresh_rejected",
        expected_channel_id="channel-1",
        observed_channel_id=None,
        token_revision="a" * 64,
        now=NOW,
    )

    assert store.consume_notification_transition(first) is True
    assert store.consume_notification_transition(first) is False

    changed = store.save(
        ready=False,
        reason_code="upload_scope_missing",
        expected_channel_id="channel-1",
        observed_channel_id=None,
        token_revision="a" * 64,
        now=NOW + timedelta(minutes=6),
    )
    assert store.consume_notification_transition(changed) is True


def test_health_cache_contains_no_token_material(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save(
        ready=False,
        reason_code="refresh_token_missing",
        expected_channel_id="channel-1",
        observed_channel_id=None,
        token_revision="c" * 64,
        now=NOW,
    )

    payload = store.path.read_bytes()
    assert b"super-secret-refresh-value" not in payload
    assert b"Bearer " not in payload
