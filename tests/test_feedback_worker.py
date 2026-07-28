"""Hermetic tests for post-publication Telegram feedback capture."""

from __future__ import annotations

import argparse

import httpx
import pytest

from config import Settings
from feedback_worker import (
    EXIT_ALREADY_RUNNING,
    EXIT_RETRYABLE_TELEGRAM,
    feedback_from_update,
    main,
    run_feedback_loop,
)
from models import Platform
from services.telegram import HumanApprovalService, RetryableTelegramError
from services.telegram_review_registry import TelegramReviewLink, TelegramReviewRegistry
from scheduler import single_instance_lock


def test_feedback_worker_scopes_replies_to_completed_review(tmp_path) -> None:
    settings = Settings(
        mock_mode=False,
        mock_telegram=False,
        mock_publisher=True,
        telegram_bot_token="123:secret",
        telegram_chat_id="555000111",
        telegram_allowed_user_ids={555000111},
        telegram_review_registry_path=tmp_path / "telegram-reviews.sqlite",
        _env_file=None,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: None))
    service = HumanApprovalService(settings=settings, client=client)
    registry = TelegramReviewRegistry.from_settings(settings)
    registry.register(
        TelegramReviewLink(
            message_id=152,
            thread_id="thread-1",
            render_id="render-1",
            content_sha256="a" * 64,
            approved=True,
            status="published",
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            origin_account="example_creator_a",
            source_id="source-1",
        )
    )

    update = {
        "message": {
            "message_id": 153,
            "chat": {"id": 555000111},
            "from": {"id": 555000111},
            "text": "The video is squished and the text covers the shots.",
            "reply_to_message": {"message_id": 152},
        }
    }
    link, feedback = feedback_from_update(
        update,
        service=service,
        registry=registry,
    )

    assert link.message_id == 152
    assert feedback.approved is True
    assert {category.value for category in feedback.categories} == {
        "squished_video",
        "text_obstructs_action",
    }


@pytest.mark.asyncio
async def test_once_worker_reports_retryable_telegram_timeout_without_traceback() -> None:
    async def failing_poller(**_kwargs) -> int:
        raise RetryableTelegramError(None, "temporary Telegram timeout")

    result = await run_feedback_loop(
        args=argparse.Namespace(once=True, interval=0.01),
        settings=object(),
        service=object(),
        registry=object(),
        poller=failing_poller,
    )

    assert result == EXIT_RETRYABLE_TELEGRAM


@pytest.mark.asyncio
async def test_feedback_worker_exits_when_another_listener_owns_lock(
    tmp_path,
) -> None:
    lock_path = tmp_path / "feedback.lock"

    with single_instance_lock(lock_path):
        result = await main(("--once", "--lock-path", str(lock_path)))

    assert result == EXIT_ALREADY_RUNNING


@pytest.mark.asyncio
async def test_continuous_worker_recovers_after_retryable_telegram_timeout() -> None:
    calls = 0
    delays: list[float] = []

    class StopWorker(Exception):
        pass

    async def poller(**_kwargs) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RetryableTelegramError(None, "temporary Telegram timeout")
        raise StopWorker

    async def sleeper(delay: float) -> None:
        delays.append(delay)

    with pytest.raises(StopWorker):
        await run_feedback_loop(
            args=argparse.Namespace(once=False, interval=0.01),
            settings=object(),
            service=object(),
            registry=object(),
            poller=poller,
            sleeper=sleeper,
        )

    assert calls == 2
    assert delays == [2.0]
