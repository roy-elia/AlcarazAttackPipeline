"""Settings tests for global and per-service mock toggles."""

from __future__ import annotations

from datetime import datetime, time, timezone

import pytest

from config import Settings


def test_scheduler_audience_window_parses_local_time_and_timezone() -> None:
    settings = Settings(
        scheduler_posting_window_enabled=True,
        scheduler_timezone="Asia/Nicosia",
        scheduler_posting_window_start="17:00",
        scheduler_posting_window_end="20:00",
        _env_file=None,
    )

    assert settings.scheduler_posting_window_start == time(17, 0)
    assert settings.scheduler_posting_window_end == time(20, 0)


def test_scheduler_timezone_switches_at_configured_instant() -> None:
    settings = Settings(
        scheduler_timezone="Asia/Nicosia",
        scheduler_timezone_after_transition="America/Toronto",
        scheduler_timezone_transition_at="2026-08-25T04:00:00Z",
        _env_file=None,
    )

    assert settings.scheduler_timezone_at(
        datetime(2026, 8, 25, 3, 59, tzinfo=timezone.utc)
    ) == "Asia/Nicosia"
    assert settings.scheduler_timezone_at(
        datetime(2026, 8, 25, 4, 0, tzinfo=timezone.utc)
    ) == "America/Toronto"


def test_scheduler_audience_window_rejects_invalid_configuration() -> None:
    with pytest.raises(ValueError, match="valid IANA timezone"):
        Settings(scheduler_timezone="Mars/Olympus", _env_file=None)

    with pytest.raises(ValueError, match="must differ"):
        Settings(
            scheduler_posting_window_enabled=True,
            scheduler_posting_window_start="18:00",
            scheduler_posting_window_end="18:00",
            _env_file=None,
        )
    with pytest.raises(ValueError, match="configured together"):
        Settings(
            scheduler_timezone_after_transition="America/Toronto",
            _env_file=None,
        )


def test_high_edit_vision_salvage_ceiling_cannot_weaken_primary_gate() -> None:
    with pytest.raises(ValueError, match="cannot be below"):
        Settings(
            source_max_scene_change_count=10,
            source_vision_salvage_max_scene_change_count=9,
            _env_file=None,
        )


def test_high_edit_vision_scores_cannot_weaken_primary_quality_floor() -> None:
    with pytest.raises(ValueError, match="ACTION_SCORE cannot be below"):
        Settings(
            source_vision_min_action_score=8,
            source_vision_high_edit_min_action_score=7,
            _env_file=None,
        )
    with pytest.raises(ValueError, match="VIRAL_SCORE cannot be below"):
        Settings(
            source_vision_min_viral_moment_score=8,
            source_vision_high_edit_min_viral_score=7,
            _env_file=None,
        )


def test_global_mock_mode_defaults_every_service_to_mock() -> None:
    settings = Settings(mock_mode=True, _env_file=None)

    assert settings.use_mock_scraper is True
    assert settings.use_mock_strategist is True
    assert settings.use_mock_renderer is True
    assert settings.use_mock_telegram is True
    assert settings.use_mock_optimizer is True
    assert settings.use_mock_publisher is True


def test_service_override_can_enable_one_live_component() -> None:
    settings = Settings(mock_mode=True, mock_renderer=False, _env_file=None)

    assert settings.use_mock_scraper is True
    assert settings.use_mock_renderer is False
    assert settings.use_mock_publisher is True


def test_service_override_can_keep_publisher_mocked_when_global_live() -> None:
    settings = Settings(
        mock_mode=False,
        mock_publisher=True,
        telegram_allowed_user_ids={12345},
        _env_file=None,
    )

    assert settings.use_mock_scraper is False
    assert settings.use_mock_renderer is False
    assert settings.use_mock_publisher is True


def test_production_rejects_global_mock_mode() -> None:
    with pytest.raises(ValueError, match="ENVIRONMENT=production requires"):
        Settings(environment="production", mock_mode=True, _env_file=None)


def test_production_rejects_any_service_mock_override() -> None:
    with pytest.raises(ValueError, match="mocked services: publisher"):
        Settings(
            environment="production",
            mock_mode=False,
            mock_publisher=True,
            _env_file=None,
        )


def test_mock_telegram_cannot_feed_live_publisher() -> None:
    with pytest.raises(ValueError, match="MOCK_TELEGRAM=true"):
        Settings(
            mock_mode=True,
            mock_publisher=False,
            _env_file=None,
        )


def test_live_publisher_validates_without_host_allowlist() -> None:
    settings = Settings(
        mock_mode=False,
        source_rights_confirmed=True,
        approved_source_accounts={"example_creator_e"},
        telegram_allowed_user_ids={12345},
        _env_file=None,
    )

    assert settings.use_mock_publisher is False
    assert settings.use_mock_telegram is False


def test_tournament_override_requires_complete_lifecycle_metadata() -> None:
    with pytest.raises(ValueError, match="requires matching"):
        Settings(
            youtube_search_tournament_override="Wimbledon",
            _env_file=None,
        )

    settings = Settings(
        youtube_search_tournament_override="  Queen's   Club  ",
        youtube_search_tournament_override_year=2026,
        youtube_search_tournament_override_expires_at="2099-07-31T00:00:00Z",
        _env_file=None,
    )

    assert settings.youtube_search_tournament_override == "Queen's Club"
    assert settings.youtube_search_tournament_override_year == 2026


def test_tournament_override_rejects_unsafe_or_expired_values() -> None:
    with pytest.raises(ValueError, match="safe ASCII"):
        Settings(
            youtube_search_tournament_override="Wimbledon; whoami",
            youtube_search_tournament_override_year=2026,
            youtube_search_tournament_override_expires_at="2099-07-31T00:00:00Z",
            _env_file=None,
        )


def test_clean_source_substitution_requires_local_discovery_and_accounts() -> None:
    with pytest.raises(ValueError, match="requires YOUTUBE_DISCOVERY_PROVIDER=yt_dlp"):
        Settings(
            youtube_discovery_provider="configured",
            youtube_clean_source_substitution_enabled=True,
            _env_file=None,
        )
    with pytest.raises(ValueError, match="cannot be empty"):
        Settings(
            youtube_clean_source_substitution_enabled=True,
            youtube_clean_replacement_allowed_accounts="",
            _env_file=None,
        )


def test_primary_youtube_search_requires_bounded_search() -> None:
    with pytest.raises(ValueError, match="YOUTUBE_SEARCH_FALLBACK_ENABLED"):
        Settings(
            youtube_search_primary_enabled=True,
            youtube_search_fallback_enabled=False,
            _env_file=None,
        )

    settings = Settings(
        youtube_search_primary_enabled=True,
        youtube_search_fallback_enabled=True,
        _env_file=None,
    )
    assert settings.youtube_search_primary_enabled is True


def test_trend_external_search_is_opt_in_and_provider_bound() -> None:
    settings = Settings(_env_file=None)

    assert settings.trend_intelligence_enabled is True
    assert settings.trend_intelligence_external_search_enabled is False

    with pytest.raises(ValueError, match="requires YOUTUBE_DISCOVERY_PROVIDER=yt_dlp"):
        Settings(
            trend_intelligence_external_search_enabled=True,
            youtube_discovery_provider="configured",
            _env_file=None,
        )

    settings = Settings(
        youtube_discovery_provider="yt_dlp",
        trend_intelligence_external_search_enabled=True,
        trend_intelligence_queries="tennis match point|tennis hot shot",
        _env_file=None,
    )
    assert settings.trend_intelligence_queries == (
        "tennis match point",
        "tennis hot shot",
    )


def test_clean_replacement_accounts_are_normalized_from_csv() -> None:
    settings = Settings(
        youtube_clean_source_substitution_enabled=True,
        youtube_clean_replacement_allowed_accounts="@TennisTV, ATPTOUR",
        _env_file=None,
    )

    assert settings.youtube_clean_replacement_allowed_accounts == frozenset(
        {"tennistv", "atptour"}
    )
    with pytest.raises(ValueError, match="has expired"):
        Settings(
            youtube_search_tournament_override="Wimbledon",
            youtube_search_tournament_override_year=2026,
            youtube_search_tournament_override_expires_at="2020-07-31T00:00:00Z",
            _env_file=None,
        )


def test_source_watermark_cleanup_accounts_are_explicit_and_normalized() -> None:
    settings = Settings(
        source_watermark_cleanup_accounts="@example_creator_b, example_creator_e",
        _env_file=None,
    )

    assert settings.source_watermark_cleanup_accounts == frozenset(
        {"example_creator_b", "example_creator_e"}
    )


def test_same_moment_matching_requires_clean_substitution() -> None:
    with pytest.raises(
        ValueError,
        match="requires YOUTUBE_CLEAN_SOURCE_SUBSTITUTION_ENABLED",
    ):
        Settings(
            youtube_same_moment_match_enabled=True,
            _env_file=None,
        )


def test_official_alternative_requires_same_moment_matching() -> None:
    with pytest.raises(
        ValueError,
        match="requires YOUTUBE_SAME_MOMENT_MATCH_ENABLED",
    ):
        Settings(
            youtube_official_alternative_enabled=True,
            _env_file=None,
        )


def test_same_moment_matching_rejects_impossible_scan_window() -> None:
    with pytest.raises(ValueError, match="MAX_SCAN_SECONDS is too short"):
        Settings(
            youtube_clean_source_substitution_enabled=True,
            youtube_same_moment_match_enabled=True,
            youtube_same_moment_max_scan_seconds=30,
            youtube_same_moment_min_source_coverage=1.0,
            _env_file=None,
        )


def test_segment_mining_requires_analysis_and_bounded_settings() -> None:
    with pytest.raises(ValueError, match="requires SOURCE_ANALYSIS_ENABLED"):
        Settings(
            source_segment_mining_enabled=True,
            source_analysis_enabled=False,
            _env_file=None,
        )
    with pytest.raises(ValueError, match="greater than MAX_SOURCE_DURATION_SECONDS"):
        Settings(
            source_segment_max_duration_seconds=90,
            _env_file=None,
        )
    with pytest.raises(ValueError, match="cannot exceed"):
        Settings(
            source_segment_target_duration_seconds=30,
            source_segment_scan_stride_seconds=31,
            _env_file=None,
        )
    with pytest.raises(ValueError, match="CANDIDATE_LIMIT cannot exceed"):
        Settings(
            source_analysis_candidate_limit=1,
            source_segment_candidate_limit=2,
            _env_file=None,
        )
    with pytest.raises(ValueError, match="at least four frames"):
        Settings(
            source_segment_mining_enabled=True,
            source_vision_enabled=True,
            source_vision_frame_count=7,
            source_segment_visual_candidate_count=2,
            _env_file=None,
        )


def test_preview_gate_requires_mining_and_two_stage_vision_capacity(tmp_path) -> None:
    with pytest.raises(ValueError, match="requires SOURCE_SEGMENT_MINING_ENABLED"):
        Settings(source_preview_enabled=True, _env_file=None)

    with pytest.raises(ValueError, match="at least 2"):
        Settings(
            source_preview_enabled=True,
            source_segment_mining_enabled=True,
            source_vision_enabled=True,
            source_vision_candidate_limit=1,
            _env_file=None,
        )

    with pytest.raises(ValueError, match="must differ"):
        Settings(
            source_preview_enabled=True,
            source_segment_mining_enabled=True,
            source_preview_cache_dir=tmp_path,
            source_cache_dir=tmp_path,
            _env_file=None,
        )


def test_remote_inpainting_requires_signed_exact_https_endpoint() -> None:
    common = {
        "video_inpainting_backend": "propainter_remote",
        "source_rights_confirmed": True,
        "source_watermark_cleanup_accounts": {"licensed_source"},
        "propainter_noncommercial_use_confirmed": True,
        "propainter_remote_shared_secret": "s" * 32,
    }
    with pytest.raises(ValueError, match="REMOTE_URL is required"):
        Settings(**common, _env_file=None)
    with pytest.raises(ValueError, match="must use HTTPS"):
        Settings(
            **common,
            propainter_remote_url="http://gpu.example/v1/inpaint",
            _env_file=None,
        )
    with pytest.raises(ValueError, match="exact /v1/inpaint"):
        Settings(
            **common,
            propainter_remote_url="https://gpu.example/v1/inpaint?debug=true",
            _env_file=None,
        )

    settings = Settings(
        **common,
        propainter_remote_url="https://gpu.example/v1/inpaint",
        _env_file=None,
    )
    assert settings.video_inpainting_backend == "propainter_remote"


def test_remote_inpainting_allows_loopback_http_only_in_development() -> None:
    values = {
        "video_inpainting_backend": "propainter_remote",
        "source_rights_confirmed": True,
        "approved_source_accounts": {"licensed_source"},
        "source_watermark_cleanup_accounts": {"licensed_source"},
        "propainter_commercial_license_reference": "commercial-license",
        "propainter_remote_url": "http://127.0.0.1:8765/v1/inpaint",
        "propainter_remote_shared_secret": "s" * 32,
        "telegram_allowed_user_ids": {12345},
        "mock_mode": False,
    }
    assert Settings(**values, _env_file=None).environment == "development"
    with pytest.raises(ValueError, match="must use HTTPS"):
        Settings(**values, environment="production", _env_file=None)


def test_blank_optional_gpu_worker_values_remain_disabled() -> None:
    settings = Settings(
        propainter_remote_url="",
        propainter_remote_shared_secret="",
        gpu_worker_shared_secret="",
        _env_file=None,
    )
    assert settings.propainter_remote_url is None
    assert settings.propainter_remote_shared_secret is None
    assert settings.gpu_worker_shared_secret is None
