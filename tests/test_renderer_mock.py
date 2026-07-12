"""Mock-mode test for the self-hosted renderer producing a real placeholder file."""

from __future__ import annotations

import pytest

from config import Settings
from models import CreativeBrief, Platform, SourceVideoAsset, VideoEditClip
from services.publisher import validate_local_video_source
from services.renderer import VideoRenderService


def _brief() -> CreativeBrief:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_e",
        video_url="https://cdn.example.com/source.mp4",
        view_count=1,
        comment_count=1,
        save_count=1,
        audio_id="sound-1",
        raw_transcript="Alcaraz rips a return winner.",
    )
    return CreativeBrief(
        source=source,
        hook_text="Alcaraz return winner",
        clips=[VideoEditClip(start_time=0, end_time=30, overlay_text=None)],
        fact_checks=[],
    )


@pytest.mark.asyncio
async def test_mock_renderer_writes_validatable_file(tmp_path) -> None:
    settings = Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)

    async with VideoRenderService(settings=settings) as renderer:
        asset = await renderer.render_video(_brief())

    assert asset.error_message is None
    assert asset.output_path is not None
    assert asset.content_sha256 is not None
    # The mock output must survive the same validation live approval/publishing use.
    resolved = validate_local_video_source(asset.output_path, settings)
    assert resolved.exists()
    assert resolved.stat().st_size > 0


def test_render_props_do_not_include_watermark_handle(tmp_path) -> None:
    settings = Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)
    renderer = VideoRenderService(settings=settings)

    props = renderer._map_brief_to_props(_brief(), "source.mp4")

    assert props["sourceSrc"] == "source.mp4"
    assert props["hookText"] == ""
    assert "handle" not in props
