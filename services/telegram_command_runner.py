"""Turn a parsed Telegram command into a reply and, where needed, a record.

The split this module keeps: commands that only read state are answered here and
now; commands that would publish, discard, or spend money are written to the
request store and answered with what the operator still has to do. Nothing here
publishes, and nothing here starts a paid cycle.
"""

from __future__ import annotations

from datetime import datetime

from config import Settings
from models import Platform
from services.publish_ledger import PublishLedger
from services.telegram_commands import (
    HELP_TEXT,
    ActionInstruction,
    AmbiguousCommand,
    CommandAction,
    RecognizedCommand,
    parse_command,
)
from services.telegram_format import (
    RenderedMessage,
    render_text,
    short_render_id,
)
from services.telegram_review_registry import TelegramReviewLink, TelegramReviewRegistry
from services.weekly_digest import build_digest


#: Outstanding requests worth naming before the list stops being readable.
MAX_LISTED_REQUESTS = 5
_BULLET = " · "

_READ_ONLY = {
    CommandAction.HELP,
    CommandAction.WEEKLY_REPORT,
    CommandAction.PIPELINE_STATUS,
}


def respond_to_command(
    text: str,
    *,
    registry: TelegramReviewRegistry,
    ledger: PublishLedger,
    destination_platform: Platform,
    reply_to_message_id: int | None = None,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> RenderedMessage | None:
    """Answer a command, or return None when the text is not one.

    Returning None is what keeps ordinary review prose flowing to the existing
    feedback store untouched.
    """

    parsed = parse_command(
        text,
        reply_video_id=_video_from_reply(registry, reply_to_message_id),
    )
    if parsed is None:
        return None
    if isinstance(parsed, AmbiguousCommand):
        return render_text(parsed.reason)

    assert isinstance(parsed, RecognizedCommand)
    instruction = parsed.instruction

    if instruction.action is CommandAction.HELP:
        return render_text(HELP_TEXT)
    if instruction.action is CommandAction.WEEKLY_REPORT:
        # One weekly message, not two. The digest already carries throughput,
        # retention and niche patterns; reliability joins it as a section rather
        # than arriving as a second report the reader has to reconcile.
        return render_text(
            build_digest(
                settings,
                now=now,
                review_registry=registry,
                publish_ledger=ledger,
            ).as_message()
        )
    if instruction.action is CommandAction.PIPELINE_STATUS:
        return _status(registry, instruction)
    return _record(registry, instruction)


def _video_from_reply(
    registry: TelegramReviewRegistry,
    reply_to_message_id: int | None,
) -> str | None:
    """Let replying to a review stand in for typing its id."""

    if reply_to_message_id is None:
        return None
    link = registry.get(reply_to_message_id)
    return None if link is None else short_render_id(link.render_id)


def _status(
    registry: TelegramReviewRegistry,
    instruction: ActionInstruction,
) -> RenderedMessage:
    if instruction.video_id is None:
        return _queue_status(registry)
    resolved = _resolve(registry, instruction.video_id)
    if isinstance(resolved, RenderedMessage):
        return resolved
    return render_text(f"ℹ️ {instruction.video_id} — {resolved.status}")


def _queue_status(registry: TelegramReviewRegistry) -> RenderedMessage:
    counts = {
        status: count
        for status, count in sorted(registry.status_counts().items())
        if count
    }
    lines = []
    if counts:
        body = " · ".join(f"{status}: {count}" for status, count in counts.items())
        lines.append(f"ℹ️ Reviews — {body}")
    else:
        lines.append("ℹ️ No reviews on record yet.")
    lines.extend(_waiting_lines(registry))
    return render_text("\n".join(lines))


def _waiting_lines(registry: TelegramReviewRegistry) -> list[str]:
    """Name the requests still waiting on a button.

    A recorded /retry that nothing ever surfaces is a black hole rather than a
    queue: the operator typed it, got told to confirm, and then had no way to
    see what was outstanding.
    """

    pending = [
        row
        for row in registry.pending_requests()
        if str(row.get("action") or "") != "search_videos"
    ]
    if not pending:
        return []
    lines = ["Waiting on you:"]
    lines.extend(
        f"{_BULLET}{str(row['action']).split('_', 1)[0]} {row['video_id'] or ''}".rstrip()
        for row in pending[:MAX_LISTED_REQUESTS]
    )
    remaining = len(pending) - MAX_LISTED_REQUESTS
    if remaining > 0:
        lines.append(f"+{remaining} more")
    return lines


def _record(
    registry: TelegramReviewRegistry,
    instruction: ActionInstruction,
) -> RenderedMessage:
    """Write down what was asked for, and say what still has to happen."""

    if instruction.action is CommandAction.SEARCH_VIDEOS:
        registry.record_request(instruction.as_dict())
        scope = f" for “{instruction.query}”" if instruction.query else ""
        return render_text(
            f"🔍 Search{scope} queued. It starts on the next scheduled cycle, "
            "inside the usual budget limits."
        )

    resolved = _resolve(registry, instruction.video_id or "")
    if isinstance(resolved, RenderedMessage):
        return resolved
    registry.record_request(instruction.as_dict())
    verb = instruction.action.value.split("_", 1)[0]
    return render_text(
        f"📝 Noted: {verb} {instruction.video_id}. "
        "Confirm with the button on that video — typing it is not enough to publish."
    )


def _resolve(
    registry: TelegramReviewRegistry,
    reference: str,
) -> TelegramReviewLink | RenderedMessage:
    """Resolve a short handle, or explain why it could not be resolved.

    Two matches is a question, never a coin flip: acting on the wrong video is
    worse than asking which one was meant.
    """

    matches = registry.links_by_render_reference(reference)
    if not matches:
        return render_text(f"❓ No video matches {reference}.")
    if len(matches) > 1:
        return render_text(
            f"❓ {len(matches)} videos match {reference}. Use more characters."
        )
    return matches[0]
