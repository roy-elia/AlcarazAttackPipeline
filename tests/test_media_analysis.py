"""Local media and semantic tennis-action gate tests."""

from __future__ import annotations

import pytest

from config import Settings
from models import SourceMediaAnalysis, SourceVideoAsset, SourceVisualAssessment
from services.media_analysis import SourceMediaAnalysisService
from services.quality_benchmark import ReviewDecision
from services.quality_calibration import (
    BenchmarkCase,
    evaluate_source_gate,
    recommend_min_quality_score,
)


def _analysis(*, active_point: bool) -> SourceMediaAnalysis:
    return SourceMediaAnalysis(
        duration_seconds=36,
        width=1920,
        height=1080,
        fps=30,
        bitrate_bps=5_000_000,
        has_audio=True,
        mean_audio_db=-18,
        mean_motion_score=8,
        peak_motion_score=20,
        scene_change_count=2,
        black_frame_ratio=0,
        recommended_start_time=0,
        recommended_end_time=36,
        technical_quality_score=95,
        visual_assessment=SourceVisualAssessment(
            content_type="live_match" if active_point else "interview",
            tennis_court_visible=active_point,
            active_point_visible=active_point,
            multiple_players_visible=active_point,
            scoreboard_or_match_context_visible=active_point,
            large_obstructive_text=False,
            ranking_or_list_format=False,
            persistent_decorative_text=False,
            foreign_watermark_visible=False,
            video_quality_score=9,
            action_score=9 if active_point else 0,
            vertical_fit_score=8,
            viral_moment_score=8 if active_point else 1,
            summary="Visible competitive rally." if active_point else "Player interview.",
        ),
    )


def test_semantic_gate_rejects_high_quality_non_point_footage() -> None:
    service = object.__new__(SourceMediaAnalysisService)
    service.settings = Settings(
        mock_mode=True,
        source_analysis_min_score=0,
        _env_file=None,
    )
    assert service._rejection_reason(_analysis(active_point=False)) == (
        "local vision found no active competitive tennis point"
    )


def test_motion_window_selects_dense_action_cluster() -> None:
    samples = [
        *((float(second), 1.0) for second in range(0, 30)),
        *((float(second), 20.0) for second in range(30, 61)),
        *((float(second), 1.0) for second in range(61, 90)),
    ]
    start, end = SourceMediaAnalysisService._recommended_window(90, samples)

    assert 9 <= start <= 31
    assert end - start == 30


def test_visual_assessment_fails_closed_on_contradiction() -> None:
    assessment = _analysis(active_point=True).visual_assessment
    assert assessment is not None
    contradictory = assessment.model_copy(
        update={"content_type": "talking_head", "multiple_players_visible": False}
    )

    normalized = SourceMediaAnalysisService._normalize_visual_assessment(contradictory)

    assert normalized.content_type == "talking_head"
    assert normalized.active_point_visible is False


def test_semantic_gate_rejects_preedited_ranking_graphics() -> None:
    service = object.__new__(SourceMediaAnalysisService)
    service.settings = Settings(mock_mode=True, source_analysis_min_score=0, _env_file=None)
    analysis = _analysis(active_point=True)
    assert analysis.visual_assessment is not None
    analysis = analysis.model_copy(
        update={
            "visual_assessment": analysis.visual_assessment.model_copy(
                update={"ranking_or_list_format": True}
            )
        }
    )

    assert service._rejection_reason(analysis) == (
        "local vision found a pre-edited ranking or list format"
    )


def test_media_gate_rejects_ambiguous_three_by_four_social_crop() -> None:
    service = object.__new__(SourceMediaAnalysisService)
    service.settings = Settings(mock_mode=True, _env_file=None)

    with pytest.raises(ValueError, match="pre-cropped aspect ratio"):
        service._validate_hard_media_requirements(37, 2160, 2880, 30)


@pytest.mark.parametrize("width,height", [(1080, 1920), (1920, 1080)])
def test_media_gate_accepts_standard_vertical_and_landscape_framing(
    width: int,
    height: int,
) -> None:
    service = object.__new__(SourceMediaAnalysisService)
    service.settings = Settings(mock_mode=True, _env_file=None)

    service._validate_hard_media_requirements(37, width, height, 30)


def _benchmark_asset(index: int, active_point: bool) -> SourceVideoAsset:
    return SourceVideoAsset(
        platform="tiktok",
        origin_account="review_account",
        video_url=f"https://cdn.example/v{index}",
        source_id=f"vid-{index}",
        view_count=50_000,
        comment_count=10,
        save_count=5,
        audio_id="audio",
        raw_transcript="alcaraz match point winner",
        duration_seconds=36,
        source_width=1080,
        source_height=1920,
        media_analysis=_analysis(active_point=active_point),
        published_at=None,
    )


def _benchmark_case(index: int, active_point: bool, label: ReviewDecision) -> BenchmarkCase:
    asset = _benchmark_asset(index, active_point)
    return BenchmarkCase(label=label, asset=asset, case_id=f"case-{index}")


def test_vision_gate_and_calibration_agree_with_human_labels() -> None:
    settings = Settings(
        mock_mode=True,
        source_analysis_min_score=55,
        source_vision_enabled=True,
        source_vision_required=True,
        min_source_action_score=0,
        min_source_view_count=0,
        min_source_weighted_engagement_rate=0,
        reject_preedited_source_formats=False,
        _env_file=None,
    )
    cases = [
        *(
            _benchmark_case(index, True, ReviewDecision.APPROVED)
            for index in range(10)
        ),
        *(
            _benchmark_case(100 + index, False, ReviewDecision.REJECTED)
            for index in range(10)
        ),
    ]

    report = evaluate_source_gate(cases, settings=settings)
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert not report.false_accepts
    assert not report.false_rejects

    recommendation = recommend_min_quality_score(cases, min_samples=10)
    assert recommendation.meets_target is True
    assert recommendation.recommended_threshold is not None
