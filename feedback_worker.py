"""Persist Telegram replies to completed render reviews."""

from __future__ import annotations

import argparse
import asyncio
from typing import Any, Sequence

from config import get_settings
from services.reviewer_feedback import (
    FeedbackStore,
    ReviewerFeedback,
    classify_feedback,
    sanitize_feedback_text,
)
from services.telegram import HumanApprovalService
from services.telegram_review_registry import TelegramReviewLink, TelegramReviewRegistry


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Persist authorized Telegram replies to completed video reviews."
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Poll once and exit instead of running continuously.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Seconds between polls when no update is available.",
    )
    args = parser.parse_args(argv)
    if args.interval <= 0:
        parser.error("--interval must be positive")
    return args


def feedback_from_update(
    update: dict[str, Any],
    *,
    service: HumanApprovalService,
    registry: TelegramReviewRegistry,
) -> tuple[TelegramReviewLink, ReviewerFeedback] | None:
    """Convert one authorized reply to a scoped, typed feedback record."""

    message = update.get("message")
    if not isinstance(message, dict) or not service._message_is_authorized(message):
        return None
    replied = message.get("reply_to_message")
    reply_id = replied.get("message_id") if isinstance(replied, dict) else None
    if not isinstance(reply_id, int):
        return None
    link = registry.get(reply_id)
    if link is None or link.status == "pending":
        return None
    submitted = sanitize_feedback_text(str(message.get("text") or ""))
    if not submitted:
        return None
    return link, ReviewerFeedback(
        thread_id=link.thread_id,
        render_id=link.render_id,
        content_sha256=link.content_sha256,
        approved=link.approved,
        feedback_text=submitted,
        categories=classify_feedback(submitted),
        source_platform=link.source_platform,
        destination_platform=link.destination_platform,
        origin_account=link.origin_account,
        source_id=link.source_id,
    )


async def poll_once(
    *,
    settings: Any,
    service: HumanApprovalService,
    registry: TelegramReviewRegistry,
) -> int:
    """Consume one bounded batch of Telegram updates and persist replies."""

    recorded = 0
    async with service._poller_lock():
        updates = await service._get_updates(
            offset=registry.cursor(),
            timeout=settings.telegram_poll_timeout_seconds,
        )
        feedback_store = FeedbackStore.from_settings(settings)
        for update in updates:
            if not isinstance(update, dict):
                continue
            candidate = feedback_from_update(
                update,
                service=service,
                registry=registry,
            )
            if candidate is not None:
                _link, review = candidate
                feedback_store.record(review)
                await service._send_feedback_acknowledgement(review.categories)
                recorded += 1
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                registry.advance_cursor(update_id + 1)
    return recorded


async def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    registry = TelegramReviewRegistry.from_settings(settings)
    async with HumanApprovalService(settings=settings) as service:
        while True:
            await poll_once(settings=settings, service=service, registry=registry)
            if args.once:
                return 0
            await asyncio.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
