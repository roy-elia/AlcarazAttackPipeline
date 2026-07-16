"""Mock-mode test for the self-hosted renderer producing a real placeholder file."""

from __future__ import annotations

from pathlib import Path

import pytest

import services.renderer as renderer_module
from config import Settings
from models import (
    CreativeBrief,
    Platform,
    SourceVideoAsset,
    VideoEditClip,
    VideoEditRole,
)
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

    props = renderer._map_brief_to_props(
        _brief(),
        "source.mp4",
        source_width=1440,
        source_height=1800,
    )

    assert props["sourceSrc"] == "source.mp4"
    assert props["sourceWidth"] == 1440
    assert props["sourceHeight"] == 1800
    assert props["hookText"] == ""
    assert props["contextText"] == ""
    assert props["clips"][0]["role"] == "primary"
    assert props["clips"][0]["playbackRate"] == 1.0
    assert "handle" not in props


def test_configured_source_account_gets_bounded_cleanup_interval(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_cleanup_accounts={"example_creator_b"},
        _env_file=None,
    )
    source = _brief().source.model_copy(update={"origin_account": "@example_creator_b"})
    brief = _brief().model_copy(update={"source": source})

    monkeypatch.setattr(
        renderer_module,
        "load_feedback_watermark_intervals",
        lambda _source, _settings: ((16.0, 21.0),),
    )

    intervals = VideoRenderService(settings=settings)._watermark_cleanup_intervals(
        brief
    )

    assert intervals == ((16.0, 21.0),)


def test_unconfigured_source_account_skips_watermark_cleanup(tmp_path) -> None:
    settings = Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)

    intervals = VideoRenderService(settings=settings)._watermark_cleanup_intervals(
        _brief()
    )

    assert intervals == ()


@pytest.mark.asyncio
async def test_watermark_cleanup_uses_timed_feathered_court_reconstruction(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_path = tmp_path / "render.mp4"
    output_path.write_bytes(b"original")
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_cleanup_accounts={"example_creator_b"},
        _env_file=None,
    )
    source = _brief().source.model_copy(
        update={"origin_account": "example_creator_b", "source_id": "video-1"}
    )
    brief = _brief().model_copy(update={"source": source})
    observed_command: list[str] = []

    class FakeProcess:
        returncode = 0

    async def fake_spawn(command: list[str]) -> FakeProcess:
        observed_command.extend(command)
        Path(command[-1]).write_bytes(b"cleaned")
        return FakeProcess()

    async def fake_communicate(*_args: object, **_kwargs: object) -> tuple[bytes, bytes]:
        return b"", b""

    async def fake_detect(
        _self: VideoRenderService,
        _output_path: Path,
        *,
        duration_seconds: float,
    ) -> tuple[renderer_module._WatermarkCleanupRegion, ...]:
        assert duration_seconds == 30
        return (
            renderer_module._WatermarkCleanupRegion(
                start=15.5,
                end=21.5,
                y_position=1490,
            ),
        )

    monkeypatch.setattr(
        renderer_module,
        "load_feedback_watermark_intervals",
        lambda _source, _settings: ((16.0, 21.0),),
    )
    monkeypatch.setattr(renderer_module, "spawn_process", fake_spawn)
    monkeypatch.setattr(
        renderer_module,
        "communicate_with_cleanup",
        fake_communicate,
    )
    monkeypatch.setattr(
        VideoRenderService,
        "_detect_watermark_cleanup_regions",
        fake_detect,
    )

    await VideoRenderService(settings=settings)._clean_configured_source_watermark(
        output_path,
        brief,
    )

    assert output_path.read_bytes() == b"cleaned"
    filter_graph = observed_command[observed_command.index("-filter_complex") + 1]
    assert "blend=all_expr='A*(1-X/W)+B*X/W'" in filter_graph
    assert "maskedmerge" in filter_graph
    assert "overlay=380:1490" in filter_graph
    assert "between(t,15.500,21.500)" in filter_graph
    assert "delogo" not in filter_graph


def test_mask_detector_finds_short_mark_animation_and_ignores_single_frame() -> None:
    frame_size = 330 * 260
    frames = [bytearray(frame_size) for _ in range(40)]
    for frame_index in range(8, 11):
        frame = frames[frame_index]
        for y_position in range(80, 150):
            for x_position in range(60, 100):
                frame[y_position * 330 + x_position] = 255
        for y_position in range(70, 160):
            for x_position in range(270, 277):
                frame[y_position * 330 + x_position] = 255

    # A single lookalike frame must not create a destructive cleanup interval.
    for y_position in range(80, 150):
        for x_position in range(60, 100):
            frames[30][y_position * 330 + x_position] = 255
    for y_position in range(70, 160):
        for x_position in range(270, 277):
            frames[30][y_position * 330 + x_position] = 255

    regions = VideoRenderService._watermark_regions_from_mask_bytes(
        b"".join(frames),
        duration_seconds=10,
    )

    assert regions == (
        renderer_module._WatermarkCleanupRegion(
            start=1.0,
            end=5.5,
            y_position=1419,
        ),
    )


def test_mask_detector_rejects_long_bottom_overlay() -> None:
    frame_size = 330 * 260
    frames = [bytearray(frame_size) for _ in range(40)]
    for frame_index in range(4, 33):
        frame = frames[frame_index]
        for y_position in range(80, 150):
            for x_position in range(60, 100):
                frame[y_position * 330 + x_position] = 255
        for y_position in range(70, 160):
            for x_position in range(270, 277):
                frame[y_position * 330 + x_position] = 255

    regions = VideoRenderService._watermark_regions_from_mask_bytes(
        b"".join(frames),
        duration_seconds=10,
    )

    assert regions == ()


def test_learned_text_complaints_suppress_all_overlays(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        render_burn_hook_text=True,
        _env_file=None,
    )
    monkeypatch.setattr(
        renderer_module,
        "feedback_prefers_clean_footage",
        lambda _settings: True,
    )
    brief = _brief().model_copy(
        update={
            "clips": [
                VideoEditClip(
                    start_time=0,
                    end_time=30,
                    overlay_text="Ranking text",
                )
            ]
        }
    )

    props = VideoRenderService(settings=settings)._map_brief_to_props(
        brief,
        "source.mp4",
    )

    assert props["hookText"] == ""
    assert props["clips"][0]["overlayText"] is None


def test_replay_role_enables_grounded_letterbox_context(tmp_path) -> None:
    settings = Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)
    brief = _brief().model_copy(
        update={
            "clips": [
                VideoEditClip(start_time=0, end_time=30),
                VideoEditClip(
                    start_time=27.5,
                    end_time=30,
                    role=VideoEditRole.REPLAY,
                    playback_rate=0.8,
                ),
            ]
        }
    )

    props = VideoRenderService(settings=settings)._map_brief_to_props(
        brief,
        "source.mp4",
    )

    assert props["contextText"] == "Alcaraz return winner"
    assert [clip["role"] for clip in props["clips"]] == ["primary", "replay"]
    assert props["clips"][1]["playbackRate"] == 0.8


@pytest.mark.asyncio
async def test_delivery_transcode_runs_only_above_telegram_limit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_path = tmp_path / "render.mp4"
    output_path.write_bytes(b"x" * 101)
    settings = Settings(
        mock_mode=True,
        telegram_max_video_bytes=100,
        render_output_dir=tmp_path,
        _env_file=None,
    )
    observed_command: list[str] = []

    class FakeProcess:
        returncode = 0

    async def fake_spawn(command: list[str]) -> FakeProcess:
        observed_command.extend(command)
        Path(command[-1]).write_bytes(b"small")
        return FakeProcess()

    async def fake_communicate(*_args: object, **_kwargs: object) -> tuple[bytes, bytes]:
        return b"", b""

    monkeypatch.setattr(renderer_module, "spawn_process", fake_spawn)
    monkeypatch.setattr(
        renderer_module,
        "communicate_with_cleanup",
        fake_communicate,
    )

    renderer = VideoRenderService(settings=settings)
    await renderer._fit_for_approval_delivery(output_path, duration_seconds=30)

    assert output_path.read_bytes() == b"small"
    assert "libx264" in observed_command
    assert output_path.stat().st_size <= settings.telegram_max_video_bytes
