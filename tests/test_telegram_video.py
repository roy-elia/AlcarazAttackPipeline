"""Hermetic tests for the Telegram sendVideo approval flow.

These verify the SHAPE of the requests we build (multipart video upload, inline
keyboard, caption limit, oversize fallback) using a mock transport. They do NOT
verify real Telegram delivery, which needs a live bot token + chat and cannot be
exercised here.
"""

from __future__ import annotations

import json

import httpx
import pytest

from config import Settings
from services.telegram import HumanApprovalService, TELEGRAM_CAPTION_LIMIT


def _settings(tmp_path, **overrides) -> Settings:
    base = dict(
        mock_mode=False,
        mock_telegram=False,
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


@pytest.mark.asyncio
async def test_mock_mode_auto_approves_without_network(tmp_path) -> None:
    service = HumanApprovalService(settings=Settings(mock_mode=True, _env_file=None))
    assert await service.send_for_approval(str(_mp4(tmp_path)), "summary") is True
    await service.aclose()


@pytest.mark.asyncio
async def test_send_video_builds_multipart_with_keyboard(tmp_path) -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = HumanApprovalService(settings=_settings(tmp_path), client=client)

    await service._send_approval_video(
        video_path=str(_mp4(tmp_path)),
        brief_summary="Hook: test",
        approval_id="abc123",
    )
    await service.aclose()

    assert len(captured) == 1
    request = captured[0]
    assert request.url.path.endswith("/sendVideo")
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content
    assert b'name="video"' in body
    assert b'name="reply_markup"' in body
    assert b'name="caption"' in body
    assert b"approve:abc123" in body
    assert b"reject:abc123" in body


@pytest.mark.asyncio
async def test_oversize_render_falls_back_to_text(tmp_path) -> None:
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

    await service._send_approval_video(
        video_path=str(_mp4(tmp_path, size=4096)),
        brief_summary="Hook: test",
        approval_id="abc123",
    )
    await service.aclose()

    assert len(captured) == 1
    request = captured[0]
    assert request.url.path.endswith("/sendMessage")
    payload = json.loads(request.content)
    keyboard = payload["reply_markup"]["inline_keyboard"][0]
    assert keyboard[0]["callback_data"] == "approve:abc123"
    assert keyboard[1]["callback_data"] == "reject:abc123"
