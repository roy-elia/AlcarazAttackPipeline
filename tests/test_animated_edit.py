"""Alternate-day animated edit: the voiced look rendered without a voice-over.

Off by default. When on, odd-numbered local days render VoicedEdit with no
voice and no captions, so it can be compared with the plain edit; a voice note
on the review still re-renders it voiced.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import graph as pipeline_graph
from config import Settings
from models import PipelineState, Platform
from services.renderer import VideoRenderService, VoicedRenderRequest
from tests.test_voiceover_integration import SCRIPT, _state, _take


def _flags(
    *, animated: bool, voice: bool = True, storage_root: Path | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        voiceover_enabled=voice,
        animated_edit_alternate_days=animated,
        scheduler_timezone_at=lambda _instant: "America/Toronto",
        voiceover_storage_root=storage_root or Path("/nonexistent"),
    )


# 2026-12-17 is ordinal 739967 (odd); 2026-12-18 is even. 03:00 UTC on the
# 18th is still the 17th in Toronto, which is the day that counts.
ODD_LOCAL_DAY = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
EVEN_LOCAL_DAY = datetime(2026, 12, 18, 17, 0, tzinfo=timezone.utc)


def test_alternate_days_follow_the_local_date() -> None:
    flags = _flags(animated=True)
    assert pipeline_graph._is_animated_edit_day(flags, ODD_LOCAL_DAY) is True
    assert pipeline_graph._is_animated_edit_day(flags, EVEN_LOCAL_DAY) is False


def test_off_means_never_animated() -> None:
    flags = _flags(animated=False)
    assert pipeline_graph._is_animated_edit_day(flags, ODD_LOCAL_DAY) is False
    assert pipeline_graph._is_animated_edit_day(flags, EVEN_LOCAL_DAY) is False


def test_setting_is_off_by_default() -> None:
    assert Settings(_env_file=None).animated_edit_alternate_days is False


def test_animated_run_asks_for_the_voiced_composition_without_a_voice() -> None:
    kwargs = pipeline_graph._voiced_render_kwargs(
        _state(animated_edit=True), _flags(animated=True)
    )
    request = kwargs["voiced"]
    assert isinstance(request, VoicedRenderRequest)
    assert request.take is None and request.voice_mix_path is None


def test_plain_run_is_unchanged() -> None:
    for state in (_state(), _state(animated_edit=False)):
        assert pipeline_graph._voiced_render_kwargs(state, _flags(animated=True)) == {}


def test_a_voice_take_still_wins_on_an_animated_run(tmp_path: Path) -> None:
    kwargs = pipeline_graph._voiced_render_kwargs(
        _state(animated_edit=True, voiceover_script=SCRIPT, voice_take=_take()),
        _flags(animated=True, storage_root=tmp_path),
    )
    assert kwargs["voiced"].take is not None


def test_state_without_the_field_still_loads() -> None:
    """Checkpoints written before the field existed must resume as plain runs."""

    dumped = _state().model_dump(mode="json", exclude_computed_fields=True)
    dumped.pop("animated_edit", None)
    assert PipelineState.model_validate(dumped).animated_edit is None


@pytest.mark.asyncio
async def test_unvoiced_props_have_no_voice_and_no_captions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import services.follow_crop as follow_crop

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("tracker should not run without music or a reframing grant")

    monkeypatch.setattr(follow_crop, "track_file", boom)
    settings = Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)
    service = VideoRenderService(settings=settings)
    work = tmp_path / "work"
    work.mkdir()
    brief = _state().active_brief
    props, music_sha, _notes = await service._voiced_props(
        brief,
        VoicedRenderRequest(script=None, take=None, voice_mix_path=None),
        tmp_path / "source.mp4",
        work,
        source_width=1080,
        source_height=1440,
        clips=tuple(brief.clips),
        destination_platform=Platform.YOUTUBE_SHORTS,
    )
    assert props["voiceSrc"] is None
    assert props["captionWords"] == []
    assert props["beats"], "the animated look needs its beat grid"
    assert music_sha is None
    assert not (work / "voice.wav").exists()


@pytest.mark.asyncio
async def test_take_without_its_voice_track_is_refused(tmp_path: Path) -> None:
    settings = Settings(mock_mode=True, render_output_dir=tmp_path, _env_file=None)
    service = VideoRenderService(settings=settings)
    brief = _state().active_brief
    with pytest.raises(ValueError, match="both the take and its voice track"):
        await service._voiced_props(
            brief,
            VoicedRenderRequest(script=SCRIPT, take=_take(), voice_mix_path=None),
            tmp_path / "source.mp4",
            tmp_path,
            source_width=1080,
            source_height=1440,
            clips=tuple(brief.clips),
            destination_platform=Platform.YOUTUBE_SHORTS,
        )

