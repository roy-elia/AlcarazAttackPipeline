"""Settings tests for global and per-service mock toggles."""

from __future__ import annotations

import pytest

from config import Settings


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
