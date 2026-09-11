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


def test_an_unresolved_failure_realerts_instead_of_going_quiet(tmp_path: Path) -> None:
    """A revoked credential has to keep nagging until someone re-authorises.

    De-duplicating purely on the reason transition meant one alert and then
    silence. That is exactly what happened: a refresh token was revoked, the
    single alert went unnoticed, and the route published nothing for five days
    while every subsequent check reported the same reason and stayed quiet.
    """

    store = _store(tmp_path)

    def check(offset: timedelta) -> bool:
        health = store.save(
            ready=False,
            reason_code="oauth_refresh_rejected",
            expected_channel_id="channel-1",
            observed_channel_id=None,
            token_revision="a" * 64,
            now=NOW + offset,
        )
        return store.consume_notification_transition(health)

    assert check(timedelta()) is True
    # Same day: still one alert, so a 15-minute supervisor cycle cannot spam.
    assert check(timedelta(minutes=15)) is False
    assert check(timedelta(hours=6)) is False
    # A day later the operator still has not acted, so say so again.
    assert check(timedelta(hours=25)) is True
    assert check(timedelta(hours=26)) is False
    assert check(timedelta(hours=50)) is True


def test_a_healthy_state_still_alerts_only_once(tmp_path: Path) -> None:
    """Re-alerting is for unresolved failures only; recovery is not an incident."""

    store = _store(tmp_path)
    healthy = store.save(
        ready=True,
        reason_code="ready",
        expected_channel_id="channel-1",
        observed_channel_id="channel-1",
        token_revision="a" * 64,
        now=NOW,
    )
    assert store.consume_notification_transition(healthy) is True

    later = store.save(
        ready=True,
        reason_code="ready",
        expected_channel_id="channel-1",
        observed_channel_id="channel-1",
        token_revision="a" * 64,
        now=NOW + timedelta(days=3),
    )
    assert store.consume_notification_transition(later) is False


def test_operator_failure_can_be_latched_longer_than_transient_failure(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    health = store.save(
        ready=False,
        reason_code="oauth_invalid_grant",
        expected_channel_id="channel-1",
        observed_channel_id=None,
        token_revision="a" * 64,
        now=NOW,
        ttl_seconds=3600,
    )

    assert health.valid_until == NOW + timedelta(hours=1)
    assert store.current(
        now=NOW + timedelta(minutes=59), token_revision="a" * 64
    ) == health
