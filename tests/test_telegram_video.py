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
    )
    await service.aclose()

    assert len(captured) == 2
    video_request, details_request = captured
    assert video_request.url.path.endswith("/sendVideo")
    assert video_request.headers["content-type"].startswith("multipart/form-data")
    body = video_request.content
    assert b'name="video"' in body
    assert b'name="caption"' in body
    assert b'name="width"' in body and b"1080" in body
    assert b'name="height"' in body and b"1920" in body
    assert b'name="duration"' in body and b"31" in body
    assert b"approve:abc123" not in body
    assert details_request.url.path.endswith("/sendMessage")
    details = json.loads(details_request.content)
    keyboard = details["reply_markup"]["inline_keyboard"][0]
    assert keyboard[0]["callback_data"] == "approve:abc123"
    assert keyboard[1]["callback_data"] == "reject:abc123"
    feedback_button = details["reply_markup"]["inline_keyboard"][1][0]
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
