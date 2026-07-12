"""Tests for local source video download behavior."""

from __future__ import annotations

import httpx
import pytest

from config import Settings
from models import Platform, SourceVideoAsset
from services.downloader import SourceDownloadService


def _settings(tmp_path) -> Settings:
    return Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_cache_dir=tmp_path / "cache",
        source_url_dns_validation_enabled=False,
        tiktok_source_host_suffixes={"tiktok.com", "tiktokcdn.com", "example.com"},
        publisher_max_video_bytes=1_000_000,
        _env_file=None,
    )


def _source(url: str) -> SourceVideoAsset:
    return SourceVideoAsset(
        platform=Platform.TIKTOK,
        origin_account="example_creator_e",
        video_url=url,
        view_count=1,
        comment_count=1,
        save_count=1,
        audio_id="sound-1",
        raw_transcript="Alcaraz return winner.",
    )


@pytest.mark.asyncio
async def test_direct_mp4_download_streams_to_destination(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "video/mp4"},
            content=b"mp4-bytes",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = SourceDownloadService(settings=_settings(tmp_path), client=client)
    dest = tmp_path / "source.mp4"

    downloaded = await service.download_source_video(
        _source("https://cdn.example.com/video.mp4"),
        dest,
    )
    await service.aclose()

    assert downloaded == dest
    assert dest.read_bytes() == b"mp4-bytes"


@pytest.mark.asyncio
async def test_direct_non_video_response_falls_back_to_ytdlp(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            content=b"<html></html>",
        )

    async def fake_ytdlp(url: str, dest) -> object:
        dest.write_bytes(b"fallback-video")
        return dest

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = SourceDownloadService(settings=_settings(tmp_path), client=client)
    monkeypatch.setattr(service, "_download_with_ytdlp", fake_ytdlp)
    dest = tmp_path / "source.mp4"

    downloaded = await service.download_source_video(
        _source("https://cdn.example.com/video.mp4"),
        dest,
    )
    await service.aclose()

    assert downloaded == dest
    assert dest.read_bytes() == b"fallback-video"


@pytest.mark.asyncio
async def test_page_url_uses_ytdlp(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def fake_ytdlp(url: str, dest) -> object:
        calls.append(url)
        dest.write_bytes(b"page-video")
        return dest

    service = SourceDownloadService(settings=_settings(tmp_path))
    monkeypatch.setattr(service, "_download_with_ytdlp", fake_ytdlp)
    dest = tmp_path / "source.mp4"

    downloaded = await service.download_source_video(
        _source("https://www.tiktok.com/@example_creator_e/video/123"),
        dest,
    )
    await service.aclose()

    assert downloaded == dest
    assert calls == ["https://www.tiktok.com/@example_creator_e/video/123"]
    assert dest.read_bytes() == b"page-video"


def test_ytdlp_command_uses_python_module_and_no_shell(tmp_path) -> None:
    service = SourceDownloadService(settings=_settings(tmp_path))
    command = service._yt_dlp_command(
        url="https://www.youtube.com/shorts/abc123",
        dest=tmp_path / "source.mp4",
    )

    assert command[1:3] == ["-m", "yt_dlp"]
    assert "--no-playlist" in command
    assert "--merge-output-format" in command
    assert "--match-filter" in command
    assert "vcodec!=none" in command
    assert "https://www.youtube.com/shorts/abc123" in command
    assert isinstance(command, list)
