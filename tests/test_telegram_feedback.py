"""Hermetic Telegram conversation tests for the phone feedback loop."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from config import Settings
from services.reviewer_feedback import FeedbackCategory
from services.telegram import REJECT_REASONS, HumanApprovalService


def _settings(tmp_path) -> Settings:
    return Settings(
        mock_mode=False,
        mock_telegram=False,
        mock_publisher=True,
        telegram_bot_token="123:secret",
        telegram_chat_id="555000111",
        telegram_allowed_user_ids={555000111},
        telegram_approval_timeout_seconds=5,
        telegram_poll_lock_path=tmp_path / "poll.lock",
        _env_file=None,
    )


def _callback(action: str, *, user_id: int = 555000111) -> dict[str, Any]:
    return {
        "callback_query": {
            "id": f"callback-{action}",
            "data": f"{action}:approval-1",
            "from": {"id": user_id},
            "message": {
                "message_id": 10,
                "chat": {"id": 555000111},
            },
        }
    }


def _reply(
    text: str,
    *,
    reply_to: int = 11,
    user_id: int = 555000111,
) -> dict[str, Any]:
    return {
        "message": {
            "message_id": 20,
            "chat": {"id": 555000111},
            "from": {"id": user_id},
            "text": text,
            "reply_to_message": {"message_id": reply_to},
        }
    }


async def _service_with_updates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    updates: list[dict[str, Any]],
) -> tuple[HumanApprovalService, list[str]]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: None))
    service = HumanApprovalService(settings=_settings(tmp_path), client=client)
    queue = list(updates)
    answers: list[str] = []

    async def get_updates(*, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        del offset, timeout
        update = queue.pop(0)
        update["update_id"] = len(updates) - len(queue)
        return [update]

    async def answer(*, callback_query_id: str, text: str) -> None:
        del callback_query_id
        answers.append(text)

    async def prompt(_details_message_id: int | None) -> int:
        return 11

    async def noop(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(service, "_get_updates", get_updates)
    monkeypatch.setattr(service, "_answer_callback_query", answer)
    monkeypatch.setattr(service, "_send_feedback_prompt", prompt)
    monkeypatch.setattr(service, "_send_feedback_acknowledgement", noop)
    monkeypatch.setattr(service, "_clear_inline_keyboard", noop)
    return service, answers


@pytest.mark.asyncio
async def test_feedback_reply_then_reject_returns_typed_review(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, answers = await _service_with_updates(
        tmp_path,
        monkeypatch,
        [
            _callback("feedback"),
            _reply("The video is squished and text covers the shots."),
            _callback("reject"),
            _callback("reason:other"),
        ],
    )

    async def noop(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(service, "_replace_inline_keyboard", noop)
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
        )
    finally:
        await service.aclose()

    assert outcome.approved is False
    assert outcome.feedback_text == "The video is squished and text covers the shots."
    assert outcome.categories == [
        FeedbackCategory.SQUISHED_VIDEO,
        FeedbackCategory.TEXT_OBSTRUCTS_ACTION,
    ]
    # Reject now asks why before it commits, so the reviewer is prompted twice.
    assert answers == ["Reply with your feedback", "Why?", "Rejected"]


@pytest.mark.asyncio
async def test_reject_without_feedback_still_ends_the_review(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Silence is a complete rejection; the reason list does not demand prose."""

    service, answers = await _service_with_updates(
        tmp_path,
        monkeypatch,
        [
            _callback("reject"),
            _callback("reason:other"),
        ],
    )

    async def noop(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(service, "_replace_inline_keyboard", noop)
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
        )
    finally:
        await service.aclose()

    assert outcome.approved is False
    assert outcome.feedback_text is None
    assert outcome.categories == []
    assert outcome.reason is FeedbackCategory.OTHER
    assert answers == ["Why?", "Rejected"]


@pytest.mark.asyncio
async def test_unscoped_and_unauthorized_text_cannot_be_learned_or_decide(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _answers = await _service_with_updates(
        tmp_path,
        monkeypatch,
        [
            _reply("bad crop", reply_to=999),
            _reply("squished", user_id=99),
            _callback("approve"),
        ],
    )
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
        )
    finally:
        await service.aclose()

    assert outcome.approved is True
    assert outcome.feedback_text is None
    assert outcome.categories == []


@pytest.mark.asyncio
async def test_feedback_text_alone_never_approves_publication(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, answers = await _service_with_updates(
        tmp_path,
        monkeypatch,
        [
            _reply("The title is bad", reply_to=10),
            _callback("approve"),
        ],
    )
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
        )
    finally:
        await service.aclose()

    assert outcome.approved is True
    assert outcome.categories == [FeedbackCategory.BAD_METADATA]
    assert answers == ["Approved"]


@pytest.mark.asyncio
async def test_expired_callback_acknowledgement_does_not_discard_decision(
    tmp_path,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = HumanApprovalService(settings=_settings(tmp_path), client=client)
        await service._answer_callback_query("expired-query", "Approved")
        await service._clear_inline_keyboard(
            {"message_id": 10, "chat": {"id": 555000111}}
        )


def test_reject_reasons_cover_only_what_phase_one_can_repair() -> None:
    """A button that files a reason nothing repairs reads as a promise."""

    assert REJECT_REASONS == (
        (FeedbackCategory.BAD_METADATA, "Bad title/caption"),
        (FeedbackCategory.TOO_LONG, "Too long"),
        (FeedbackCategory.SOURCE_WATERMARK, "Watermark visible"),
        (FeedbackCategory.OTHER, "Other"),
    )


def test_the_reason_keyboard_is_keyed_by_the_same_approval_id() -> None:
    markup = HumanApprovalService._reason_markup("approval-1")

    buttons = [button for row in markup["inline_keyboard"] for button in row]
    assert [button["callback_data"] for button in buttons] == [
        "reason:bad_metadata:approval-1",
        "reason:too_long:approval-1",
        "reason:source_watermark:approval-1",
        "reason:other:approval-1",
    ]


def test_the_reason_keyboard_is_withheld_when_no_rounds_remain() -> None:
    """Asking why, when nothing can be done about the answer, is a false promise."""

    assert HumanApprovalService._reason_markup("approval-1", rounds_remaining=0) is None


@pytest.mark.asyncio
async def test_reject_asks_for_a_reason_before_it_terminates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject alone is no longer a decision; the reason completes it."""

    service, _answers = await _service_with_updates(
        tmp_path,
        monkeypatch,
        [_callback("reject"), _callback("reason:too_long")],
    )

    async def noop(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(service, "_replace_inline_keyboard", noop)
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
        )
    finally:
        await service.aclose()

    assert outcome.approved is False
    assert outcome.reason is FeedbackCategory.TOO_LONG


@pytest.mark.asyncio
async def test_the_reason_button_outranks_the_classifier(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reviewer knows why they rejected; their prose is only a hint.

    The text here classifies as a watermark complaint. The button says the edit
    ran long. A repair driven by the text would inpaint a mark nobody minded and
    leave the length alone.
    """

    service, _answers = await _service_with_updates(
        tmp_path,
        monkeypatch,
        [
            _callback("feedback"),
            _reply("the watermark is all over this"),
            _callback("reject"),
            _callback("reason:too_long"),
        ],
    )

    async def noop(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(service, "_replace_inline_keyboard", noop)
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
        )
    finally:
        await service.aclose()

    assert outcome.reason is FeedbackCategory.TOO_LONG
    assert outcome.feedback_text == "the watermark is all over this"
    assert FeedbackCategory.SOURCE_WATERMARK in outcome.categories


@pytest.mark.asyncio
async def test_reject_stays_terminal_when_no_rounds_remain(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With nothing left to spend, Reject is the single press it always was."""

    service, _answers = await _service_with_updates(
        tmp_path,
        monkeypatch,
        [_callback("reject")],
    )
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
            rounds_remaining=0,
        )
    finally:
        await service.aclose()

    assert outcome.approved is False
    assert outcome.reason is None
