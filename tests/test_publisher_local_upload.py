"""Hermetic tests for local-file publishing request shapes.

These drive the YouTube resumable upload and the TikTok FILE_UPLOAD init/PUT
against a mock transport to verify the requests we build. They do NOT verify
real provider acceptance or that a post goes live — that needs real OAuth tokens
and would publish publicly, so it can only be checked by the operator.
"""

from __future__ import annotations

import json

import httpx
import pytest

from config import Settings
from models import OptimizedMetadata, Platform
from services.publisher import TikTokPublisher, YouTubeShortsPublisher


def _live_settings(tmp_path, **overrides) -> Settings:
    base = dict(
        mock_mode=False,
        mock_telegram=False,
        telegram_allowed_user_ids={1},
        render_output_dir=tmp_path,
        _env_file=None,
    )
    base.update(overrides)
    return Settings(**base)


@pytest.mark.asyncio
async def test_youtube_uploads_local_file_in_chunks(tmp_path) -> None:
    video = tmp_path / "render.mp4"
    video.write_bytes(b"A" * 600_000)
    settings = _live_settings(
        tmp_path,
        youtube_access_token="tok",
        youtube_chunk_size_bytes=256 * 1024,
    )

    puts: list[tuple[str, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/videos"):
            assert request.headers["X-Upload-Content-Length"] == "600000"
            return httpx.Response(
                200,
                headers={"Location": "https://upload.example/session"},
                json={},
            )
        if request.method == "PUT":
            content_range = request.headers["Content-Range"]
            puts.append((content_range, len(request.content)))
            total = int(content_range.split("/")[1])
            end = int(content_range.split(" ")[1].split("-")[1].split("/")[0])
            if end + 1 >= total:
                return httpx.Response(200, json={"id": "vid-xyz"})
            return httpx.Response(308)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    metadata = OptimizedMetadata(
        platform=Platform.YOUTUBE_SHORTS,
        title="Alcaraz",
        caption="clean return",
        hashtags=["#tennis"],
    )
    publisher = YouTubeShortsPublisher(settings=settings, client=client)

    url = await publisher.publish_short(str(video), metadata)
    await publisher.aclose()

    assert url == "https://youtube.com/shorts/vid-xyz"
    assert len(puts) == 3
    assert sum(size for _, size in puts) == 600_000
    assert puts[0][0] == "bytes 0-262143/600000"
    assert puts[-1][0].endswith("/600000")


@pytest.mark.asyncio
async def test_tiktok_file_upload_init_and_put(tmp_path) -> None:
    video = tmp_path / "render.mp4"
    video.write_bytes(b"B" * 10_000)
    settings = _live_settings(
        tmp_path,
        tiktok_access_token="tok",
        tiktok_publish_enabled=True,
    )

    init_bodies: list[dict] = []
    put_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and "publish/video/init" in request.url.path:
            init_bodies.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "data": {
                        "publish_id": "pub-1",
                        "upload_url": "https://tiktok-upload.example/put",
                    }
                },
            )
        if request.method == "PUT":
            put_requests.append(request)
            return httpx.Response(201)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    metadata = OptimizedMetadata(
        platform=Platform.TIKTOK,
        title="Alcaraz",
        caption="Great point — timing or movement?",
        hashtags=["#tennis"],
    )
    publisher = TikTokPublisher(settings=settings, client=client)

    url = await publisher.publish_video(str(video), metadata)
    await publisher.aclose()

    assert url == "https://www.tiktok.com/uploaded/pub-1"
    source_info = init_bodies[0]["source_info"]
    assert source_info["source"] == "FILE_UPLOAD"
    assert source_info["video_size"] == 10_000
    assert source_info["total_chunk_count"] == 1
    put = put_requests[0]
    assert put.headers["Content-Range"] == "bytes 0-9999/10000"
    assert "authorization" not in put.headers


@pytest.mark.asyncio
async def test_tiktok_publish_disabled_fails_fast(tmp_path) -> None:
    video = tmp_path / "render.mp4"
    video.write_bytes(b"B" * 10_000)
    settings = _live_settings(tmp_path, tiktok_access_token="tok")  # enabled defaults False

    metadata = OptimizedMetadata(
        platform=Platform.TIKTOK,
        title="Alcaraz",
        caption="Great point",
        hashtags=["#tennis"],
    )
    publisher = TikTokPublisher(settings=settings)

    with pytest.raises(ValueError, match="TikTok publishing is disabled"):
        await publisher.publish_video(str(video), metadata)

    await publisher.aclose()
