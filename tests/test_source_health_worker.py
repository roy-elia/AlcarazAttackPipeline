"""Tests for free, rights-gated source health refreshes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import source_health_worker
from config import Settings
from models import Platform, SourceVideoAsset
from services.scraper import TikTokProfileEmptyError
from services.source_registry import SourceRegistry


def _asset(account: str, source_id: str, transcript: str) -> SourceVideoAsset:
    return SourceVideoAsset(
        platform=Platform.TIKTOK,
        origin_account=account,
        video_url=f"https://www.tiktok.com/@{account}/video/{source_id}",
        source_id=source_id,
        duration_seconds=36,
        view_count=100_000,
        like_count=10_000,
        comment_count=100,
        save_count=0,
        audio_id=source_id,
        raw_transcript=transcript,
    )


@pytest.mark.asyncio
async def test_worker_records_healthy_irrelevant_and_unavailable_profiles(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    settings = Settings(
        mock_mode=True,
        source_registry_enabled=True,
        source_registry_path=runs_dir / "source_registry.sqlite",
        tiktok_discovery_provider="yt_dlp",
        approved_source_accounts="healthy,irrelevant,missing",
        _env_file=None,
    )

    class FakeRights:
        def __init__(self, path: Path) -> None:
            pass

        def active_grant_for(self, **kwargs: object) -> object:
            return object()

    class FakeScraper:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "FakeScraper":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def fetch_recent_videos(
            self,
            account: str,
            platform: Platform,
        ) -> list[SourceVideoAsset]:
            if account == "missing":
                raise TikTokProfileEmptyError(
                    "provider detail must not be persisted"
                )
            transcript = (
                "Alcaraz wins an impossible rally"
                if account == "healthy"
                else "Dexter television edit"
            )
            return [_asset(account, f"{account}-1", transcript)]

    monkeypatch.setattr(source_health_worker, "get_settings", lambda: settings)
    monkeypatch.setattr(source_health_worker, "RightsLedger", FakeRights)
    monkeypatch.setattr(source_health_worker, "ScraperService", FakeScraper)

    result = await source_health_worker.main(
        (
            "--source",
            "tiktok",
            "--destination",
            "youtube_shorts",
            "--runs-dir",
            str(runs_dir),
            "--accounts",
            "healthy",
            "irrelevant",
            "missing",
        )
    )

    assert result == 0
    records = SourceRegistry(settings, runs_dir=runs_dir).list_health()
    assert {record.account: record.health_state for record in records} == {
        "healthy": "healthy",
        "irrelevant": "irrelevant",
        "missing": "unavailable",
    }
    missing = next(record for record in records if record.account == "missing")
    assert missing.last_error_type == "profile_empty"
    assert missing.reason_code == "profile_empty"


def test_source_health_uses_bounded_fallback_reason_for_unknown_errors() -> None:
    assert (
        source_health_worker._failure_reason_code(
            RuntimeError("provider detail must not be persisted")
        )
        == "provider_unavailable"
    )


@pytest.mark.asyncio
async def test_worker_reprobes_one_cooled_profile_when_queue_is_starved(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    settings = Settings(
        mock_mode=True,
        source_registry_enabled=True,
        source_registry_path=runs_dir / "source_registry.sqlite",
        source_registry_unavailable_retry_seconds=6 * 60 * 60,
        source_registry_starvation_probe_interval_seconds=60 * 60,
        source_registry_starvation_probe_limit=1,
        candidate_queue_target_depth=2,
        tiktok_discovery_provider="yt_dlp",
        approved_source_accounts="older,newer",
        _env_file=None,
    )
    registry = SourceRegistry(settings, runs_dir=runs_dir)
    now = datetime.now(timezone.utc)
    registry.register_many(
        ["older", "newer"],
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        now=now - timedelta(hours=3),
    )
    registry.record_failure(
        "older",
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        error_type="RuntimeError",
        now=now - timedelta(hours=2),
    )
    registry.record_failure(
        "newer",
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        error_type="RuntimeError",
        now=now - timedelta(minutes=90),
    )
    probed: list[str] = []

    class FakeRights:
        def __init__(self, path: Path) -> None:
            pass

        def active_grant_for(self, **kwargs: object) -> object:
            return object()

    class FakeScraper:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "FakeScraper":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def fetch_recent_videos(
            self,
            account: str,
            platform: Platform,
        ) -> list[SourceVideoAsset]:
            probed.append(account)
            return [_asset(account, f"{account}-1", "Alcaraz wins a full rally")]

    monkeypatch.setattr(source_health_worker, "get_settings", lambda: settings)
    monkeypatch.setattr(source_health_worker, "RightsLedger", FakeRights)
    monkeypatch.setattr(source_health_worker, "ScraperService", FakeScraper)

    result = await source_health_worker.main(
        (
            "--source",
            "tiktok",
            "--destination",
            "youtube_shorts",
            "--runs-dir",
            str(runs_dir),
            "--accounts",
            "older",
            "newer",
        )
    )

    assert result == 0
    assert probed == ["older"]
    older = SourceRegistry(settings, runs_dir=runs_dir).get(
        "older",
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
    )
    assert older is not None
    assert older.health_state == "healthy"
