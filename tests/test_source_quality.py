"""Source quality filter tests."""

from __future__ import annotations

from config import Settings
from models import Platform, SourceVideoAsset
from services.source_quality import (
    filter_source_quality,
    source_content_score,
    source_looks_preedited,
    source_quality_sort_key,
    source_viral_potential_score,
)


def _settings() -> Settings:
    return Settings(
        mock_mode=True,
        min_source_view_count=100_000,
        preferred_source_view_count=500_000,
        min_source_action_score=3,
        min_source_duration_seconds=30,
        max_source_duration_seconds=90,
        _env_file=None,
    )


def _source(
    *,
    url_id: str,
    views: int,
    likes: int = 20_000,
    duration: float | None = 36,
    transcript: str = "Average Djokovic vs Alcaraz Rally.",
) -> SourceVideoAsset:
    return SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_f",
        video_url=f"https://www.youtube.com/shorts/{url_id}",
        duration_seconds=duration,
        view_count=views,
        like_count=likes,
        comment_count=100,
        save_count=250,
        audio_id=url_id,
        raw_transcript=transcript,
    )


def test_filter_source_quality_rejects_low_view_and_short_known_sources() -> None:
    settings = _settings()
    videos = [
        _source(url_id="low-views", views=50_000, duration=36),
        _source(url_id="too-short", views=900_000, duration=17),
        _source(url_id="benchmark", views=528_892, likes=9_271, duration=36),
    ]

    filtered, logs = filter_source_quality(videos, settings=settings)

    assert [video.audio_id for video in filtered] == ["benchmark"]
    assert logs == [
        "Filtered 1 candidates below 100,000 views.",
        "Filtered 1 candidates outside 30-90s source duration.",
    ]


def test_source_quality_sort_key_prefers_edit_friendly_duration() -> None:
    settings = _settings()
    unknown_duration = _source(
        url_id="unknown-duration",
        views=900_000,
        likes=20_000,
        duration=None,
    )
    benchmark_shape = _source(
        url_id="benchmark-shape",
        views=528_892,
        likes=9_271,
        duration=36,
    )

    ranked = sorted(
        [unknown_duration, benchmark_shape],
        key=lambda video: source_quality_sort_key(video, settings=settings),
        reverse=True,
    )

    assert ranked[0].audio_id == "benchmark-shape"


def test_filter_source_quality_rejects_generic_edit_without_tennis_action() -> None:
    settings = _settings()
    generic_edit = _source(
        url_id="generic-edit",
        views=800_000,
        likes=20_000,
        duration=36,
        transcript="Alcaraz AEP velocity edit.",
    )
    rally = _source(
        url_id="rally",
        views=528_892,
        likes=9_271,
        duration=36,
        transcript="Average Djokovic vs Alcaraz Rally.",
    )

    filtered, logs = filter_source_quality([generic_edit, rally], settings=settings)

    assert [video.audio_id for video in filtered] == ["rally"]
    assert logs == ["Filtered 1 candidates without strong tennis action signals."]


def test_source_content_score_rewards_actual_point_language() -> None:
    rally = _source(
        url_id="rally",
        views=528_892,
        transcript="Average Djokovic vs Alcaraz Rally.",
    )
    plain_edit = _source(
        url_id="plain-edit",
        views=900_000,
        transcript="Alcaraz AEP edit.",
    )

    assert source_content_score(rally) >= 3
    assert source_content_score(plain_edit) < 3


def test_source_content_score_recognizes_plural_action_titles() -> None:
    points = _source(
        url_id="points",
        views=500_000,
        transcript="Top 5 craziest Sincaraz points.",
    )

    assert source_content_score(points) >= 3


def test_required_vision_does_not_reject_before_local_analysis() -> None:
    settings = _settings().model_copy(
        update={"source_vision_enabled": True, "source_vision_required": True}
    )
    candidate = _source(
        url_id="pending-vision",
        views=500_000,
        transcript="Sinner wins a long rally with a passing shot.",
    )

    filtered, logs = filter_source_quality([candidate], settings=settings)

    assert filtered == [candidate]
    assert not any("vision-confirmed" in log for log in logs)


def test_preedited_ranking_source_is_rejected_before_download() -> None:
    ranking = _source(
        url_id="ranking",
        views=500_000,
        transcript="Ranking the top 5 craziest Sincaraz points.",
    )

    filtered, logs = filter_source_quality([ranking], settings=_settings())

    assert source_looks_preedited(ranking) is True
    assert filtered == []
    assert logs == [
        "Filtered 1 pre-edited ranking, countdown, or compilation sources."
    ]


def test_viral_score_rewards_stakes_and_unusual_visible_action_signals() -> None:
    routine = _source(
        url_id="routine",
        views=600_000,
        transcript="Alcaraz forehand during a rally.",
    )
    complete_moment = _source(
        url_id="complete",
        views=600_000,
        transcript=(
            "Championship point: Alcaraz saves match point with an impossible "
            "diving volley and the crowd erupts in celebration."
        ),
    )

    assert source_viral_potential_score(
        complete_moment,
        settings=_settings(),
    ) > source_viral_potential_score(routine, settings=_settings())
