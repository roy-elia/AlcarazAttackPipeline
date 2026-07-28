"""Mock-mode test for the self-hosted renderer producing a real placeholder file."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import services.renderer as renderer_module
from config import Settings
from models import (
    CreativeBrief,
    Platform,
    SourceMediaAnalysis,
    SourceVideoAsset,
    SourceVisualAssessment,
    VideoEditClip,
    VideoEditRole,
)
from services.publisher import validate_local_video_source
from services.renderer import VideoRenderService
from services.rights_ledger import RightsGrant, RightsLedger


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
        reviewer_feedback_path=tmp_path / "reviewer_feedback.sqlite",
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


def test_clean_vision_assessment_blocks_destructive_watermark_cleanup(tmp_path) -> None:
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_cleanup_accounts={"example_creator_a"},
        _env_file=None,
    )
    visual_assessment = SourceVisualAssessment(
        content_type="live_match",
        tennis_court_visible=True,
        active_point_visible=True,
        multiple_players_visible=True,
        scoreboard_or_match_context_visible=True,
        large_obstructive_text=False,
        ranking_or_list_format=False,
        persistent_decorative_text=False,
        foreign_watermark_visible=False,
        video_quality_score=9,
        action_score=9,
        vertical_fit_score=8,
        viral_moment_score=9,
        summary="A clean tennis point with no foreign creator mark.",
    )
    analysis = SourceMediaAnalysis(
        duration_seconds=36,
        width=1080,
        height=1350,
        fps=60,
        has_audio=True,
        mean_motion_score=10,
        peak_motion_score=30,
        recommended_start_time=0,
        recommended_end_time=36,
        technical_quality_score=90,
        visual_assessment=visual_assessment,
    )
    source = _brief().source.model_copy(update={"media_analysis": analysis})
    brief = _brief().model_copy(update={"source": source})

    assert VideoRenderService(settings=settings)._should_clean_source_watermark(brief) is False


def test_watermark_feedback_disables_inpainting_cleanup(tmp_path, monkeypatch) -> None:
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_cleanup_accounts={"example_creator_a"},
        _env_file=None,
    )
    monkeypatch.setattr(
        renderer_module,
        "feedback_requires_clean_source_substitution",
        lambda _settings: True,
    )

    assert VideoRenderService(settings=settings)._should_clean_source_watermark(
        _brief()
    ) is False


@pytest.mark.asyncio
async def test_watermark_cleanup_excises_detected_windows_from_video_and_audio(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_path = tmp_path / "render.mp4"
    output_path.write_bytes(b"original")
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_cleanup_accounts={"example_creator_b"},
        reviewer_feedback_path=tmp_path / "reviewer_feedback.sqlite",
        _env_file=None,
    )
    source = _brief().source.model_copy(
        update={"origin_account": "example_creator_b", "source_id": "video-1"}
    )
    brief = _brief().model_copy(
        update={
            "source": source,
            "clips": [VideoEditClip(start_time=0, end_time=36)],
        }
    )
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
        assert duration_seconds == 36
        return (
            renderer_module._WatermarkCleanupRegion(
                start=15.5,
                end=18.0,
                y_position=1490,
            ),
        )

    monkeypatch.setattr(
        renderer_module,
        "load_feedback_watermark_intervals",
        lambda _source, _settings: (),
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
    assert "trim=start=0.000:end=15.500" in filter_graph
    assert "trim=start=18.000:end=36.000" in filter_graph
    assert "atrim=start=0.000:end=15.500" in filter_graph
    assert "concat=n=2:v=1:a=1[outv][outa]" in filter_graph
    assert "maskedmerge" not in filter_graph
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
            start=0.0,
            end=5.75,
            y_position=1435,
        ),
    )


def test_watermark_free_clip_plan_fills_duration_from_clean_source_windows() -> None:
    source = _brief().source.model_copy(update={"duration_seconds": 62.5})
    brief = _brief().model_copy(
        update={
            "source": source,
            "clips": [VideoEditClip(start_time=12.0, end_time=48.0)],
        }
    )
    regions = (
        renderer_module._WatermarkCleanupRegion(
            start=17.75,
            end=23.5,
            y_position=1435,
        ),
        renderer_module._WatermarkCleanupRegion(
            start=39.0,
            end=44.75,
            y_position=1435,
        ),
    )

    clips = VideoRenderService._watermark_free_clip_plan(
        brief,
        regions,
        source_duration_seconds=62.5,
    )

    assert [(clip.start_time, clip.end_time) for clip in clips] == [
        (12.0, 17.75),
        (23.5, 39.0),
        (44.75, 59.5),
    ]
    assert sum(clip.duration_seconds for clip in clips) == 36.0
    assert all(clip.overlay_text is None for clip in clips)


def test_watermark_free_clip_plan_stays_inside_vision_approved_window() -> None:
    analysis = SourceMediaAnalysis(
        duration_seconds=70,
        width=1920,
        height=1080,
        fps=30,
        has_audio=True,
        mean_motion_score=12,
        peak_motion_score=30,
        recommended_start_time=10,
        recommended_end_time=50,
        technical_quality_score=90,
    )
    source = _brief().source.model_copy(
        update={"duration_seconds": 70, "media_analysis": analysis}
    )
    brief = CreativeBrief(
        source=source,
        hook_text="Alcaraz return winner",
        clips=[VideoEditClip(start_time=10, end_time=46)],
        fact_checks=[],
    )

    clips = VideoRenderService._watermark_free_clip_plan(
        brief,
        (
            renderer_module._WatermarkCleanupRegion(
                start=17,
                end=22,
                y_position=1435,
            ),
        ),
        source_duration_seconds=70,
    )

    assert sum(clip.duration_seconds for clip in clips) == 35
    assert min(clip.start_time for clip in clips) >= 10
    assert max(clip.end_time for clip in clips) <= 50


def test_source_inpainting_region_mapping_preserves_vertical_source_coordinates() -> None:
    regions = (
        renderer_module._WatermarkCleanupRegion(
            start=17.75,
            end=23.5,
            y_position=1435,
        ),
    )

    mapped = VideoRenderService._source_inpainting_regions(
        regions,
        source_width=1080,
        source_height=1920,
    )

    assert len(mapped) == 1
    assert mapped[0].start_time == 17.75
    assert mapped[0].end_time == 23.5
    assert (mapped[0].x, mapped[0].y) == (380, 1435)
    assert (mapped[0].width, mapped[0].height) == (330, 160)


def test_source_inpainting_requires_exact_active_rights_grant(tmp_path: Path) -> None:
    settings = Settings(
        mock_mode=True,
        video_inpainting_backend="propainter_local",
        source_rights_confirmed=True,
        approved_source_accounts={"licensed_source"},
        source_watermark_cleanup_accounts={"licensed_source"},
        propainter_noncommercial_use_confirmed=True,
        rights_ledger_path=tmp_path / "rights.sqlite",
        destination_territory="cyprus",
        _env_file=None,
    )
    source = _brief().source.model_copy(
        update={"origin_account": "licensed_source"}
    )
    brief = _brief().model_copy(update={"source": source})
    renderer = VideoRenderService(settings=settings)

    assert renderer._source_inpainting_grant(
        brief,
        destination_platform=Platform.TIKTOK,
    ) is None

    now = datetime.now(timezone.utc)
    RightsLedger(settings.rights_ledger_path).add(
        RightsGrant(
            source_account="licensed_source",
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platforms={Platform.TIKTOK},
            licensor="Rights owner",
            evidence_reference="contract-2026-07",
            valid_from=now - timedelta(minutes=1),
            valid_until=now + timedelta(days=30),
            territories={"cyprus"},
            derivative_edits_allowed=True,
            commercial_use_allowed=True,
            audio_cleared=True,
            graphics_cleared=True,
        )
    )

    grant = renderer._source_inpainting_grant(
        brief,
        destination_platform=Platform.TIKTOK,
    )
    assert grant is not None
    assert grant.evidence_reference == "contract-2026-07"


def test_watermark_excision_fails_closed_when_clean_result_is_too_short() -> None:
    with pytest.raises(RuntimeError, match="too short"):
        VideoRenderService._watermark_excision_filter_graph(
            (
                renderer_module._WatermarkCleanupRegion(
                    start=10.0,
                    end=16.0,
                    y_position=1435,
                ),
            ),
            duration_seconds=35.0,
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
