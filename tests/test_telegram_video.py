"""Hermetic tests for the Telegram sendVideo approval flow.

These verify the SHAPE of the requests we build (multipart video upload, inline
keyboard, caption limit, and oversize fail-closed behavior) using a mock transport. They do NOT
verify real Telegram delivery, which needs a live bot token + chat and cannot be
exercised here.
"""

from __future__ import annotations

import json

import httpx
import pytest

import services.telegram as telegram_module
from config import Settings
from models import Platform
from services.media_integrity import MediaFileInfo, sha256_file
from services.telegram import HumanApprovalService, TELEGRAM_CAPTION_LIMIT


def _settings(tmp_path, **overrides) -> Settings:
    base = dict(
        mock_mode=False,
        mock_telegram=False,
        mock_publisher=True,
        telegram_bot_token="123:secret",
        telegram_chat_id="-100999",
        telegram_allowed_user_ids={42},
        render_output_dir=tmp_path,
        _env_file=None,
    )
    base.update(overrides)
    return Settings(**base)


def _mp4(tmp_path, size: int = 2048):
    path = tmp_path / "render.mp4"
    path.write_bytes(b"\x00" * size)
    return path


def test_caption_stays_within_limit_and_has_no_url() -> None:
    caption = HumanApprovalService._build_approval_caption("x" * 5000)
    assert len(caption) <= TELEGRAM_CAPTION_LIMIT
    assert "http" not in caption


def test_approval_details_fail_closed_instead_of_truncating() -> None:
    with pytest.raises(ValueError, match="message limit"):
        HumanApprovalService._build_approval_text("x" * 5000)


def test_tiktok_publish_keyboard_uses_opaque_callback_id() -> None:
    markup = HumanApprovalService._reply_markup("opaque-review-id", Platform.TIKTOK)
    approve, reject = markup["inline_keyboard"][0]

    assert approve == {
        "text": "Approve & Publish to TikTok",
        "callback_data": "approve:opaque-review-id",
    }
    assert reject == {
        "text": "Reject",
        "callback_data": "reject:opaque-review-id",
    }
    assert ".mp4" not in json.dumps(markup)
    assert "/" not in approve["callback_data"]


@pytest.mark.asyncio
async def test_mock_mode_auto_approves_without_network(tmp_path) -> None:
    service = HumanApprovalService(
        settings=Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)
    )
    assert await service.send_for_approval(str(_mp4(tmp_path)), "summary") is True
    await service.aclose()


@pytest.mark.asyncio
async def test_send_video_builds_multipart_with_keyboard(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = HumanApprovalService(settings=_settings(tmp_path), client=client)

    async def fake_probe(*_args: object, **_kwargs: object) -> MediaFileInfo:
        return MediaFileInfo(
            duration_seconds=30.01,
            width=1080,
            height=1920,
            fps=30,
            video_codec="h264",
            has_audio=True,
        )

    monkeypatch.setattr(telegram_module, "probe_media_file", fake_probe)

    video = _mp4(tmp_path)
    await service._send_approval_video(
        video_path=str(video),
        brief_summary="Hook: test",
        approval_id="abc123",
        expected_sha256=sha256_file(video),
        publish_target=Platform.TIKTOK,
    )
    await service.aclose()

    assert len(captured) == 1
    video_request = captured[0]
    assert video_request.url.path.endswith("/sendVideo")
    assert video_request.headers["content-type"].startswith("multipart/form-data")
    body = video_request.content
    assert b'name="video"' in body
    assert b'name="caption"' in body
    assert b'name="width"' in body and b"1080" in body
    assert b'name="height"' in body and b"1920" in body
    assert b'name="duration"' in body and b"31" in body
    assert b'name="reply_markup"' in body
    assert b"approve:abc123" in body
    assert b"Approve & Publish to TikTok" in body
    assert b"reject:abc123" in body
    assert b"feedback:abc123" in body


@pytest.mark.asyncio
async def test_review_status_edits_video_caption_and_removes_controls(tmp_path) -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = HumanApprovalService(settings=_settings(tmp_path), client=client)
        await service.edit_review_status(77, "Publishing...")

    assert len(captured) == 1
    request = captured[0]
    assert request.url.path.endswith("/editMessageCaption")
    payload = json.loads(request.content)
    assert payload == {
        "chat_id": "-100999",
        "message_id": 77,
        "caption": "Publishing...",
        "reply_markup": {"inline_keyboard": []},
    }


@pytest.mark.asyncio
async def test_review_caption_contains_summary_and_stays_bounded() -> None:
    caption = HumanApprovalService._build_approval_caption("Hook: test")
    assert "Hook: test" in caption
    assert "Approve" in caption
    assert len(caption) <= TELEGRAM_CAPTION_LIMIT


def test_tiktok_publish_keyboard_is_attached_to_video_request() -> None:
    markup = HumanApprovalService._reply_markup("abc123", Platform.TIKTOK)
    keyboard = markup["inline_keyboard"][0]
    assert keyboard[0]["callback_data"] == "approve:abc123"
    assert keyboard[1]["callback_data"] == "reject:abc123"
    feedback_button = markup["inline_keyboard"][1][0]
    assert feedback_button["callback_data"] == "feedback:abc123"


@pytest.mark.asyncio
async def test_oversize_render_fails_closed(tmp_path) -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = HumanApprovalService(
        settings=_settings(tmp_path, telegram_max_video_bytes=1024),
        client=client,
    )

    video = _mp4(tmp_path, size=4096)
    with pytest.raises(ValueError, match="too large"):
        await service._send_approval_video(
            video_path=str(video),
            brief_summary="Hook: test",
            approval_id="abc123",
            expected_sha256=sha256_file(video),
        )
    await service.aclose()

    assert captured == []
