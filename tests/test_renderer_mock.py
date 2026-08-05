"""Mock-mode test for the self-hosted renderer producing a real placeholder file."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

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


def _install_watermark_template(root: Path, handle: str = "example_creator_e") -> Path:
    """Install a synthesised mark so the detector has something to scan for.

    Shape-specific detection is exercised in tests/test_renderer_watermark.py; the
    tests here only need a template to exist, because without one the detector
    short-circuits before it ever builds an ffmpeg command.
    """

    mask = bytearray(renderer_module._WATERMARK_FRAME_PIXELS)
    for index in range(8):
        for row in range(100, 131):
            offset = row * renderer_module._WATERMARK_SCAN_WIDTH + 100 + index * 11
            mask[offset : offset + 4] = b"\x01\x01\x01\x01"
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{handle}{renderer_module._WATERMARK_TEMPLATE_SUFFIX}"
    path.write_bytes(renderer_module.encode_watermark_template_pgm(bytes(mask)))
    return path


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


def _clean_vision_brief():
    """A brief whose vision pass reports no foreign creator mark."""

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
    return _brief().model_copy(update={"source": source})


def test_clean_vision_assessment_blocks_cleanup_when_no_template_is_installed(
    tmp_path,
) -> None:
    """The historical rule still governs accounts with no stored mark.

    The allowlist alone is not evidence, and without a template there is no
    shape to match, so a clean vision verdict is all there is to go on.
    """

    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        # Must match the brief's own account, or this never reaches the vision
        # branch it is named for.
        source_watermark_cleanup_accounts={"example_creator_e"},
        source_watermark_template_dir=tmp_path / "templates",
        _env_file=None,
    )

    assert VideoRenderService(settings=settings)._should_clean_source_watermark(
        _clean_vision_brief()
    ) is False


def test_an_installed_template_is_evidence_on_its_own(tmp_path) -> None:
    """A stored mark outranks the vision verdict.

    Vision cannot tell a reposting creator's wordmark from a sponsor board or a
    tournament scoreboard, so a clean verdict is not evidence that a creator mark
    is absent. The stored shape is: it only matches that one creator's mark, and
    it matches nothing at all when no template is installed.
    """

    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    mask = bytearray(renderer_module._WATERMARK_FRAME_PIXELS)
    for row in range(100, 141):
        offset = row * renderer_module._WATERMARK_SCAN_WIDTH + 100
        for column in range(0, 84, 6):
            mask[offset + column : offset + column + 3] = b"\x01\x01\x01"
    (
        template_dir / f"example_creator_e{renderer_module._WATERMARK_TEMPLATE_SUFFIX}"
    ).write_bytes(renderer_module.encode_watermark_template_pgm(bytes(mask)))

    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_cleanup_accounts={"example_creator_e"},
        source_watermark_template_dir=template_dir,
        # Production shape: without these, clean-source substitution takes
        # priority and the template check below is never reached.
        source_rights_confirmed=True,
        video_inpainting_backend="vsr_local",
        vsr_noncommercial_use_confirmed=True,
        _env_file=None,
    )

    assert VideoRenderService(settings=settings)._should_clean_source_watermark(
        _clean_vision_brief()
    ) is True


def test_a_template_for_another_account_is_not_evidence(tmp_path) -> None:
    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    (
        template_dir / f"someone_else{renderer_module._WATERMARK_TEMPLATE_SUFFIX}"
    ).write_bytes(
        renderer_module.encode_watermark_template_pgm(
            bytes(renderer_module._WATERMARK_FRAME_PIXELS)
        )
    )

    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_cleanup_accounts={"example_creator_e"},
        source_watermark_template_dir=template_dir,
        # Production shape: without these, clean-source substitution takes
        # priority and the template check below is never reached.
        source_rights_confirmed=True,
        video_inpainting_backend="vsr_local",
        vsr_noncommercial_use_confirmed=True,
        _env_file=None,
    )

    assert VideoRenderService(settings=settings)._should_clean_source_watermark(
        _clean_vision_brief()
    ) is False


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


def _add_excision_grant(settings: Settings) -> RightsGrant:
    """Record the exact-source grant the destructive mark edits require."""

    now = datetime.now(timezone.utc)
    grant = RightsGrant(
        source_account="example_creator_b",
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
    RightsLedger(settings.rights_ledger_path).add(grant)
    return grant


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
        source_rights_confirmed=True,
        approved_source_accounts={"example_creator_b"},
        source_watermark_cleanup_accounts={"example_creator_b"},
        rights_ledger_path=tmp_path / "rights.sqlite",
        destination_territory="cyprus",
        reviewer_feedback_path=tmp_path / "reviewer_feedback.sqlite",
        _env_file=None,
    )
    grant = _add_excision_grant(settings)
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
        source_account: str,
        duration_seconds: float,
    ) -> tuple[renderer_module._WatermarkCleanupRegion, ...]:
        assert source_account == "example_creator_b"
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

    notes = await VideoRenderService(
        settings=settings
    )._clean_configured_source_watermark(
        output_path,
        brief,
        destination_platform=Platform.TIKTOK,
    )

    assert output_path.read_bytes() == b"cleaned"
    filter_graph = observed_command[observed_command.index("-filter_complex") + 1]
    assert "trim=start=0.000:end=15.500" in filter_graph
    assert "trim=start=18.000:end=36.000" in filter_graph
    assert "atrim=start=0.000:end=15.500" in filter_graph
    assert "concat=n=2:v=1:a=1[outv][outa]" in filter_graph
    assert "maskedmerge" not in filter_graph
    assert "delogo" not in filter_graph
    # The renderer, not the graph, is authoritative about what it altered.
    assert len(notes) == 1
    assert "Excised the configured center-bottom source mark for @example_creator_b" in notes[0]
    assert grant.grant_id in notes[0]
    # A capped encode keeps the separate delivery transcode from ever running.
    maxrate = int(observed_command[observed_command.index("-maxrate") + 1])
    bufsize = int(observed_command[observed_command.index("-bufsize") + 1])
    assert maxrate * 36 / 8 < settings.telegram_max_video_bytes
    assert bufsize == maxrate * 2


@pytest.mark.asyncio
async def test_watermark_excision_fails_closed_without_a_rights_grant(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_path = tmp_path / "render.mp4"
    output_path.write_bytes(b"original")
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_rights_confirmed=True,
        approved_source_accounts={"example_creator_b"},
        source_watermark_cleanup_accounts={"example_creator_b"},
        rights_ledger_path=tmp_path / "rights.sqlite",
        destination_territory="cyprus",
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

    async def unexpected_spawn(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("an unlicensed source mark must never be excised")

    monkeypatch.setattr(renderer_module, "spawn_process", unexpected_spawn)

    notes = await VideoRenderService(
        settings=settings
    )._clean_configured_source_watermark(
        output_path,
        brief,
        destination_platform=Platform.TIKTOK,
    )

    assert output_path.read_bytes() == b"original"
    assert notes == (
        "Source-mark excision skipped because no active exact-source rights "
        "grant covered this route for @example_creator_b.",
    )

    # The same gate rejects a rendered route with no known destination.
    _add_excision_grant(settings)
    assert await VideoRenderService(
        settings=settings
    )._clean_configured_source_watermark(
        output_path,
        brief,
        destination_platform=None,
    ) == (
        "Source-mark excision skipped because no active exact-source rights "
        "grant covered this route for @example_creator_b.",
    )


@pytest.mark.asyncio
async def test_source_watermark_scan_decimates_first_and_bounds_its_output(
    tmp_path,
    monkeypatch,
) -> None:
    _install_watermark_template(tmp_path / "templates")
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_template_dir=tmp_path / "templates",
        _env_file=None,
    )
    observed: dict[str, list[str]] = {}

    class _Process:
        returncode = 0

    async def fake_spawn(command, **_kwargs):
        observed["command"] = list(command)
        return _Process()

    async def fake_communicate(_process, *, timeout_seconds, timeout_message):
        return bytes(330 * 260), b""

    monkeypatch.setattr(renderer_module, "spawn_process", fake_spawn)
    monkeypatch.setattr(renderer_module, "communicate_with_cleanup", fake_communicate)

    regions = await VideoRenderService(
        settings=settings
    )._detect_source_watermark_regions(
        tmp_path / "source.mp4",
        source_account="example_creator_e",
        duration_seconds=900.0,
    )

    assert regions == ()
    command = observed["command"]
    filter_graph = command[command.index("-vf") + 1]
    # Scaling every decoded frame before decimating burns the analysis budget.
    assert filter_graph.startswith("fps=4,")
    assert filter_graph.index("fps=") < filter_graph.index("scale=")
    assert command[command.index("-frames:v") + 1] == "3601"


@pytest.mark.asyncio
async def test_source_watermark_scan_is_bounded_to_the_usable_window(
    tmp_path,
    monkeypatch,
) -> None:
    _install_watermark_template(tmp_path / "templates")
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_template_dir=tmp_path / "templates",
        _env_file=None,
    )
    analysis = SourceMediaAnalysis(
        duration_seconds=900,
        width=1920,
        height=1080,
        fps=30,
        has_audio=True,
        mean_motion_score=12,
        peak_motion_score=30,
        recommended_start_time=600,
        recommended_end_time=660,
        technical_quality_score=90,
    )
    source = _brief().source.model_copy(
        update={"duration_seconds": 900, "media_analysis": analysis}
    )
    brief = _brief().model_copy(
        update={
            "source": source,
            "clips": [VideoEditClip(start_time=610, end_time=646)],
        }
    )
    observed: dict[str, list[str]] = {}

    class _Process:
        returncode = 0

    async def fake_spawn(command, **_kwargs):
        observed["command"] = list(command)
        return _Process()

    async def fake_communicate(_process, *, timeout_seconds, timeout_message):
        return bytes(330 * 260), b""

    monkeypatch.setattr(renderer_module, "spawn_process", fake_spawn)
    monkeypatch.setattr(renderer_module, "communicate_with_cleanup", fake_communicate)

    renderer = VideoRenderService(settings=settings)
    scan_start, scan_end = renderer._source_scan_window(
        brief,
        duration_seconds=900.0,
    )

    # The clip plan can only use [610, 660]; pad by the detector lead/tail.
    assert (scan_start, scan_end) == (606.75, 662.0)

    regions = await renderer._detect_source_watermark_regions(
        tmp_path / "source.mp4",
        source_account="example_creator_e",
        duration_seconds=900.0,
        scan_start=scan_start,
        scan_end=scan_end,
    )

    assert regions == ()
    command = observed["command"]
    assert command[command.index("-ss") + 1] == "606.750"
    # 55.25s of scan instead of 900s: 222 frames buffered rather than 3601.
    assert command[command.index("-frames:v") + 1] == "222"


@pytest.mark.asyncio
async def test_bounded_source_scan_reports_absolute_source_times(
    tmp_path,
    monkeypatch,
) -> None:
    _install_watermark_template(tmp_path / "templates")
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_watermark_template_dir=tmp_path / "templates",
        _env_file=None,
    )

    class _Process:
        returncode = 0

    async def fake_spawn(_command, **_kwargs):
        return _Process()

    async def fake_communicate(_process, *, timeout_seconds, timeout_message):
        return b"", b""

    def fake_regions(_payload, *, template, duration_seconds):
        assert template.account == "example_creator_e"
        return (
            renderer_module._WatermarkCleanupRegion(
                start=3.0,
                end=8.75,
                y_position=1435,
            ),
        )

    monkeypatch.setattr(renderer_module, "spawn_process", fake_spawn)
    monkeypatch.setattr(renderer_module, "communicate_with_cleanup", fake_communicate)
    monkeypatch.setattr(
        VideoRenderService,
        "_watermark_regions_from_mask_bytes",
        staticmethod(fake_regions),
    )

    regions = await VideoRenderService(
        settings=settings
    )._detect_source_watermark_regions(
        tmp_path / "source.mp4",
        source_account="example_creator_e",
        duration_seconds=900.0,
        scan_start=600.0,
        scan_end=660.0,
    )

    assert [(region.start, region.end) for region in regions] == [(603.0, 608.75)]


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


@pytest.mark.asyncio
async def test_a_non_h264_source_is_re_encoded_before_rendering(tmp_path) -> None:
    """Chromium fails at HEVC by freezing, not by erroring.

    Remotion draws frames through Chromium, whose HEVC support depends on the
    host's decoders. When it cannot keep up it repeats the last decoded frame,
    so the render is a valid file that silently stops moving. A real 32s HEVC
    source produced a published-quality render frozen for 12 seconds in the
    middle, while ffmpeg read the same file cleanly end to end - nothing
    downstream could have caught it.
    """

    settings = Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)
    renderer = VideoRenderService(settings=settings)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"\x00" * 32)
    destination = tmp_path / "source.h264.mp4"

    commands: list[list[str]] = []

    class _Process:
        returncode = 0

    async def _spawn(command):
        commands.append(list(command))
        destination.write_bytes(b"\x00" * 64)
        return _Process()

    async def _communicate(_process, **_kwargs):
        return b"", b""

    with (
        mock.patch.object(renderer_module, "spawn_process", _spawn),
        mock.patch.object(renderer_module, "communicate_with_cleanup", _communicate),
    ):
        await renderer._transcode_source_for_renderer(
            source, destination, source_codec="hevc"
        )

    assert commands, "no ffmpeg command was issued"
    command = commands[0]
    assert "libx264" in command
    # The clip plan was built against the source's own timestamps, so the
    # transcode must not re-time the video or every cut moves.
    assert "cfr" in command
    assert str(destination) == command[-1]
    assert destination.stat().st_mode & 0o777 == 0o600


def test_only_h264_is_treated_as_directly_renderable() -> None:
    assert renderer_module._RENDERABLE_SOURCE_CODEC == "h264"
