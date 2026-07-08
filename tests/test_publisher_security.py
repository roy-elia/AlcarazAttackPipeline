"""Security tests for live publishing source URL validation."""

from __future__ import annotations

import pytest

from config import Settings
from services.publisher import validate_publish_source_url


def _live_publisher_settings() -> Settings:
    return Settings(
        mock_mode=False,
        mock_telegram=False,
        mock_publisher=False,
        telegram_allowed_user_ids={12345},
        publisher_allowed_video_hosts={"cdn.example.com", "*.trusted-cdn.com"},
        _env_file=None,
    )


def test_validate_publish_source_url_accepts_allowlisted_https_host() -> None:
    validate_publish_source_url(
        "https://cdn.example.com/render.mp4",
        _live_publisher_settings(),
    )
    validate_publish_source_url(
        "https://assets.trusted-cdn.com/render.mp4",
        _live_publisher_settings(),
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn.example.com/render.mp4",
        "https://127.0.0.1/render.mp4",
        "https://169.254.169.254/latest/meta-data",
        "https://evil.example.net/render.mp4",
        "https://user:pass@cdn.example.com/render.mp4",
    ],
)
def test_validate_publish_source_url_rejects_unsafe_urls(url: str) -> None:
    with pytest.raises(ValueError):
        validate_publish_source_url(url, _live_publisher_settings())
