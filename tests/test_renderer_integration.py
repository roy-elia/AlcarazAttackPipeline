"""Opt-in local Remotion render integration test with no external network."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from config import Settings
from models import CreativeBrief, Platform, SourceVideoAsset, VideoEditClip
from services.media_integrity import probe_media_file, sha256_file
from services.renderer import VideoRenderService


pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_RENDER_INTEGRATION") != "1",
    reason="set RUN_RENDER_INTEGRATION=1 to run the local 30-second Remotion render",
)


@pytest.mark.asyncio
async def test_real_remotion_render_is_valid_vertical_media(tmp_path) -> None:
    source_path = tmp_path / "fixture-source.mp4"
    _generate_source(source_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "cdn.example.com"
        return httpx.Response(
            200,
            headers={"Content-Type": "video/mp4"},
            content=source_path.read_bytes(),
        )

    project_dir = Path(__file__).resolve().parents[1] / "watermark"
    settings = Settings(
        mock_mode=True,
        mock_renderer=False,
        render_output_dir=tmp_path / "runs",
        remotion_project_dir=project_dir,
        remotion_bundle_cache_dir=project_dir / ".cache" / "remotion-bundle",
        remotion_render_lock_path=project_dir / ".cache" / "render.lock",
        source_cache_dir=tmp_path / "source-cache",
        source_url_dns_validation_enabled=False,
        youtube_source_host_suffixes={"example.com"},
        render_burn_hook_text=False,
        _env_file=None,
    )
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="authorized_fixture",
        video_url="https://cdn.example.com/source.mp4",
        source_id="fixture-source",
        duration_seconds=30,
        view_count=500_000,
        like_count=20_000,
        comment_count=2_000,
        save_count=3_000,
        audio_id="fixture-audio",
        raw_transcript="A complete tennis rally and return winner.",
    )
    brief = CreativeBrief(
        source=source,
        hook_text="Complete return winner",
        clips=[VideoEditClip(start_time=0, end_time=30, overlay_text=None)],
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with VideoRenderService(settings=settings, client=client) as renderer:
        asset = await renderer.render_video(brief)
    await client.aclose()

    assert asset.error_message is None
    assert asset.output_path is not None
    output_path = Path(asset.output_path)
    assert asset.content_sha256 == sha256_file(output_path)
    media = await probe_media_file(output_path, settings)
    assert 29.9 <= media.duration_seconds <= 30.1
    assert (media.width, media.height) == (1080, 1920)
    assert media.has_audio is True
    assert _mean_luma(output_path, "1080:500:0:0") < 1
    assert _mean_luma(output_path, "1080:500:0:710") > 10


def _generate_source(path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is unavailable")
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=44100:duration=30",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "32",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            "-y",
            str(path),
        ],
        check=True,
    )


def _mean_luma(path: Path, crop: str) -> float:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is unavailable")
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "info",
            "-ss",
            "5",
            "-i",
            str(path),
            "-vf",
            f"crop={crop},signalstats,metadata=print",
            "-frames:v",
            "1",
            "-an",
            "-f",
            "null",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    match = re.search(r"lavfi\.signalstats\.YAVG=(\d+(?:\.\d+)?)", result.stderr)
    if match is None:
        raise AssertionError("FFmpeg did not report crop luma")
    return float(match.group(1))
