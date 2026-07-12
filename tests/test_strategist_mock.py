"""Strategist behavior tests for mock-mode safety."""

from __future__ import annotations

import pytest

import agents.strategist as strategist
from config import Settings
from models import CreativeBrief, PipelineState, Platform, SourceVideoAsset


@pytest.mark.asyncio
async def test_mock_strategist_does_not_generate_filler_overlays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_f",
        video_url="https://www.youtube.com/shorts/Hi4WBXTdzGg",
        duration_seconds=36,
        view_count=528_892,
        like_count=9_271,
        comment_count=98,
        save_count=0,
        audio_id="Hi4WBXTdzGg",
        raw_transcript="Average Djokovic vs Alcaraz Rally.",
    )
    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_f"],
        scouted_videos=[source],
    )
    monkeypatch.setattr(
        strategist,
        "get_settings",
        lambda: Settings(mock_mode=True, _env_file=None),
    )

    update = await strategist.run_strategist(state)

    brief = CreativeBrief.model_validate(update["active_brief"])
    assert brief.hook_text == "Average Djokovic vs Alcaraz Rally"
    assert all(clip.overlay_text is None for clip in brief.clips)
