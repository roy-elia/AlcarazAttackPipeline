"""Strategist behavior tests for mock-mode safety."""

from __future__ import annotations

import pytest

import agents.strategist as strategist
from config import Settings
from models import (
    CreativeBrief,
    PipelineState,
    Platform,
    SourceMediaAnalysis,
    SourceVideoAsset,
    SourceVisualAssessment,
    VideoEditClip,
    VideoEditRole,
)
from services.reviewer_feedback import FeedbackCategory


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


def test_clip_planner_normalizes_subframe_source_shortfall() -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_a",
        video_url="https://www.youtube.com/shorts/rounded",
        duration_seconds=29.91,
        view_count=100_000,
        comment_count=10,
        save_count=1,
        audio_id="rounded",
        raw_transcript="Alcaraz and Sinner rally",
    )

    clips = strategist._planned_clips(source, feedback_counts={})

    assert clips[0].start_time == 0
    assert clips[0].end_time == 30
    assert clips[0].duration_seconds == 30


def test_creative_brief_rejects_clip_outside_analyzed_window() -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_a",
        video_url="https://www.youtube.com/watch?v=approved-window",
        duration_seconds=54,
        view_count=500_000,
        comment_count=100,
        save_count=20,
        audio_id="approved-window",
        raw_transcript="Alcaraz and Sinner exchange shots in a live rally",
        media_analysis=SourceMediaAnalysis(
            duration_seconds=54,
            width=1920,
            height=1080,
            fps=30,
            has_audio=True,
            mean_motion_score=12,
            peak_motion_score=30,
            recommended_start_time=0,
            recommended_end_time=36,
            technical_quality_score=90,
        ),
    )

    with pytest.raises(ValueError, match="approved media-analysis window"):
        CreativeBrief(
            source=source,
            hook_text="Alcaraz redirects the rally",
            clips=[VideoEditClip(start_time=0, end_time=45)],
        )


def test_editorial_feedback_appends_bounded_payoff_replay() -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_a",
        video_url="https://www.youtube.com/watch?v=editorial",
        duration_seconds=54,
        view_count=500_000,
        comment_count=100,
        save_count=20,
        audio_id="editorial",
        raw_transcript="Alcaraz and Sinner exchange shots in a live rally",
        media_analysis=SourceMediaAnalysis(
            duration_seconds=54,
            width=1920,
            height=1080,
            fps=30,
            has_audio=True,
            mean_motion_score=12,
            peak_motion_score=30,
            recommended_start_time=0,
            recommended_end_time=36,
            technical_quality_score=90,
        ),
    )

    clips = strategist._planned_clips(
        source,
        feedback_counts={FeedbackCategory.NEEDS_MEANINGFUL_EDIT: 1},
    )

    assert [clip.role for clip in clips] == [
        VideoEditRole.PRIMARY,
        VideoEditRole.REPLAY,
    ]
    assert [(clip.start_time, clip.end_time) for clip in clips] == [
        (0, 36),
        (34, 36),
    ]
    assert sum(clip.duration_seconds for clip in clips) == 38.5
    assert clips[1].playback_rate == 0.8


def test_aep_style_feedback_activates_editorial_timeline() -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_g",
        video_url="https://www.youtube.com/watch?v=aep-style",
        duration_seconds=36,
        view_count=500_000,
        comment_count=100,
        save_count=20,
        audio_id="aep-style",
        raw_transcript="Sinner and Alcaraz complete a long rally",
    )

    clips = strategist._planned_clips(
        source,
        feedback_counts={FeedbackCategory.AEP_STYLE_MISMATCH: 1},
    )

    assert [clip.role for clip in clips] == [
        VideoEditRole.PRIMARY,
        VideoEditRole.REPLAY,
    ]
    assert clips[1].duration_seconds == 2.5


def test_grounded_hook_replaces_hype_and_unsupported_outcome() -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="account",
        video_url="https://www.youtube.com/watch?v=grounded",
        duration_seconds=36,
        view_count=500_000,
        comment_count=100,
        save_count=20,
        audio_id="grounded",
        raw_transcript="Alcaraz and Sinner play a competitive point",
    )

    assert (
        strategist._grounded_hook_text("Alcaraz hits epic winner", source)
        == "Alcaraz vs Sinner point"
    )


def test_grounded_hook_uses_exact_visible_names_and_rejects_fake_score() -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_b",
        video_url="https://www.youtube.com/watch?v=visible-context",
        duration_seconds=39,
        view_count=3_000_000,
        comment_count=100,
        save_count=0,
        audio_id="The Funniest Duo in Tennis",
        raw_transcript="The Funniest Duo in Tennis",
        media_analysis=SourceMediaAnalysis(
            duration_seconds=39,
            width=1080,
            height=1440,
            fps=60,
            has_audio=True,
            mean_motion_score=10,
            peak_motion_score=50,
            recommended_start_time=0,
            recommended_end_time=36,
            technical_quality_score=95,
            visual_assessment=SourceVisualAssessment(
                content_type="live_match",
                tennis_court_visible=True,
                active_point_visible=True,
                multiple_players_visible=True,
                shot_exchange_visible=True,
                point_payoff_visible=True,
                scoreboard_or_match_context_visible=True,
                large_obstructive_text=False,
                ranking_or_list_format=False,
                persistent_decorative_text=False,
                foreign_watermark_visible=False,
                video_quality_score=8,
                action_score=8,
                vertical_fit_score=9,
                viral_moment_score=9,
                summary="Kyrgios and Djokovic complete a rally.",
            ),
            visible_player_names=["Kyrgios", "Djokovic"],
            visible_event_text="Brisbane",
        ),
    )

    assert strategist._grounded_hook_text("Brisbane leads by one!", source) == (
        "Djokovic vs Kyrgios rally"
    )
    assert strategist._grounded_hook_text("De Minaur and Kyrgios", source) == (
        "Djokovic vs Kyrgios rally"
    )
    assert strategist._grounded_hook_text("Djokovic wins the game", source) == (
        "Djokovic vs Kyrgios rally"
    )
    assert strategist._grounded_hook_text("Djokovic battle for net", source) == (
        "Djokovic vs Kyrgios rally"
    )


def test_grounded_hook_rejects_vague_or_overlong_wording() -> None:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="account",
        video_url="https://www.youtube.com/watch?v=grounded-action",
        duration_seconds=36,
        view_count=10_000,
        comment_count=50,
        save_count=0,
        audio_id="grounded-action",
        raw_transcript="Alcaraz and Sinner trade forehands in a long rally",
    )

    assert strategist._grounded_hook_text("Look at this", source) == (
        "Alcaraz vs Sinner rally"
    )
    assert strategist._grounded_hook_text(
        "Alcaraz shows a very long and dramatic rally here",
        source,
    ) == "Alcaraz vs Sinner rally"
