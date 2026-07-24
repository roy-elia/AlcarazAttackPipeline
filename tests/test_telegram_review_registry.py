"""Tests for private Telegram-to-render review identity links."""

from __future__ import annotations

from config import Settings
from models import Platform
from services.telegram_review_registry import TelegramReviewLink, TelegramReviewRegistry


def _link() -> TelegramReviewLink:
    return TelegramReviewLink(
        message_id=152,
        thread_id="thread-1",
        render_id="render-1",
        content_sha256="a" * 64,
        approved=True,
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        origin_account="example_creator_a",
        source_id="source-1",
    )


def test_registry_round_trips_review_links_and_cursor(tmp_path) -> None:
    settings = Settings(
        telegram_review_registry_path=tmp_path / "telegram-reviews.sqlite",
        _env_file=None,
    )
    registry = TelegramReviewRegistry.from_settings(settings)

    registry.register(_link())
    stored = registry.get(152)

    expected = _link()
    assert stored is not None
    assert stored.model_copy(update={"created_at": expected.created_at}).model_dump() == expected.model_dump()
    assert registry.cursor() is None

    registry.advance_cursor(17)
    registry.update_status(152, "published")

    assert registry.cursor() == 17
    assert registry.get(152).status == "published"
    assert registry.get(999) is None
