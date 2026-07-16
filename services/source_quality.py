"""Source candidate quality filters and ranking helpers."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Sequence
from urllib.parse import urlsplit, urlunsplit

from models import (
    MAX_TARGET_RENDER_SECONDS,
    MIN_ACCEPTABLE_SOURCE_SECONDS,
    MIN_TARGET_RENDER_SECONDS,
    SOURCE_END_TOLERANCE_SECONDS,
    SourceVideoAsset,
)


PLAYER_TERMS = (
    "alcaraz",
    "sinner",
    "djokovic",
    "nadal",
    "federer",
    "medvedev",
    "zverev",
    "tsitsipas",
    "rune",
    "fritz",
    "shelton",
)

ACTION_TERMS = (
    "rally",
    "rallies",
    "point",
    "points",
    "match point",
    "set point",
    "break point",
    "championship point",
    "tiebreak",
    "winner",
    "winners",
    "return winner",
    "forehand",
    "backhand",
    "serve",
    "serves",
    "return",
    "returns",
    "passing shot",
    "pass",
    "drop shot",
    "lob",
    "volley",
    "volleys",
    "tweener",
    "tweeners",
    "hot shot",
    "gets there",
    "chase",
    "defense",
    "defence",
    "around the net",
    "around-the-net",
    "dive",
    "diving",
    "sliding",
    "smash",
    "overhead",
    "rally of the match",
    "point of the match",
)

HIGH_STAKES_TERMS = (
    "match point",
    "championship point",
    "set point",
    "break point",
    "saved match point",
    "saved championship point",
    "comeback",
    "upset",
    "final",
    "tiebreak",
)

HUMAN_PAYOFF_TERMS = (
    "celebration",
    "reaction",
    "crowd",
    "sportsmanship",
    "handshake",
    "emotional",
    "tears",
    "disbelief",
    "ball kid",
    "fan",
)

VIRAL_MOMENT_TERMS = (
    "insane",
    "crazy",
    "ridiculous",
    "impossible",
    "unreal",
    "clutch",
    "epic",
    "brutal",
    "average",
    "cold",
    "hot shot",
    "trick shot",
    "tweener",
)

WEAK_CONTENT_TERMS = (
    "edit",
    "aep",
    "velocity",
    "cc",
    "shake",
    "amv",
    "capcut",
    "slideshow",
    "status",
    "wallpaper",
)

LOW_ACTION_TERMS = (
    "press conference",
    "interview",
    "ranking update",
    "training montage",
    "warm up",
    "warm-up",
)

PREEDITED_FORMAT_TERMS = (
    "ranking",
    "ranked",
    "countdown",
    "top 3",
    "top three",
    "top 5",
    "top five",
    "top 10",
    "top ten",
    "compilation",
)


def filter_source_quality(
    videos: Sequence[SourceVideoAsset],
    *,
    settings: Any,
    allow_mineable_long_sources: bool = False,
    allow_stale_sources: bool = False,
) -> tuple[list[SourceVideoAsset], list[str]]:
    """Drop source candidates that are known to be too weak for auto-posting."""

    filtered, duplicate_count = deduplicate_sources(videos)
    logs: list[str] = []
    if duplicate_count:
        logs.append(f"Filtered {duplicate_count} duplicate source candidates.")

    min_views = int(settings.min_source_view_count)
    if min_views > 0:
        before_count = len(filtered)
        filtered = [video for video in filtered if video.view_count >= min_views]
        if before_count != len(filtered):
            logs.append(
                f"Filtered {before_count - len(filtered)} candidates below "
                f"{min_views:,} views."
            )

    # Sparse social titles are weak evidence. When frame-level vision is required,
    # let that hard gate decide instead of discarding valid points by title alone.
    min_action_score = (
        0
        if settings.source_vision_required
        else int(settings.min_source_action_score)
    )
    if min_action_score > 0:
        before_action_count = len(filtered)
        filtered = [
            video
            for video in filtered
            if source_content_score(video) >= min_action_score
        ]
        if before_action_count != len(filtered):
            logs.append(
                f"Filtered {before_action_count - len(filtered)} candidates without "
                "strong tennis action signals."
            )

    if settings.reject_preedited_source_formats:
        before_preedited_count = len(filtered)
        filtered = [
            video for video in filtered if not source_looks_preedited(video)
        ]
        if before_preedited_count != len(filtered):
            logs.append(
                f"Filtered {before_preedited_count - len(filtered)} pre-edited "
                "ranking, countdown, or compilation sources."
            )

    min_engagement_rate = float(settings.min_source_weighted_engagement_rate)
    if min_engagement_rate > 0:
        before_engagement_count = len(filtered)
        filtered = [
            video
            for video in filtered
            if not _engagement_metrics_are_reported(video)
            or video.weighted_engagement_rate >= min_engagement_rate
        ]
        if before_engagement_count != len(filtered):
            logs.append(
                f"Filtered {before_engagement_count - len(filtered)} candidates below "
                f"the {min_engagement_rate:.1%} weighted engagement threshold."
            )

    before_duration_count = len(filtered)
    maximum_duration = (
        float(settings.source_segment_max_duration_seconds)
        if allow_mineable_long_sources
        else float(settings.max_source_duration_seconds)
    )
    filtered = [
        video
        for video in filtered
        if _duration_is_allowed(
            video.duration_seconds,
            min_seconds=float(settings.min_source_duration_seconds),
            max_seconds=maximum_duration,
        )
    ]
    if before_duration_count != len(filtered):
        logs.append(
            f"Filtered {before_duration_count - len(filtered)} candidates outside "
            f"{settings.min_source_duration_seconds:g}-"
            f"{maximum_duration:g}s "
            f"{'mineable' if allow_mineable_long_sources else 'source'} duration."
        )

    if not allow_stale_sources:
        before_age_count = len(filtered)
        filtered = [
            video
            for video in filtered
            if _publication_age_is_allowed(
                video.published_at,
                max_age_days=int(settings.max_source_age_days),
            )
        ]
        if before_age_count != len(filtered):
            logs.append(
                f"Filtered {before_age_count - len(filtered)} candidates older than "
                f"{settings.max_source_age_days} days or future-dated."
            )

    analyzed_count = len(filtered)
    filtered = [
        video
        for video in filtered
        if video.media_analysis is None
        or video.media_analysis.quality_score >= settings.source_analysis_min_score
    ]
    if analyzed_count != len(filtered):
        logs.append(
            f"Filtered {analyzed_count - len(filtered)} candidates below the local "
            "media quality threshold."
        )

    if settings.source_vision_required:
        before_vision_count = len(filtered)
        filtered = [
            video
            for video in filtered
            if video.media_analysis is None
            or (
                video.media_analysis.visual_assessment is not None
                and video.media_analysis.visual_assessment.active_point_visible
            )
        ]
        if before_vision_count != len(filtered):
            logs.append(
                f"Filtered {before_vision_count - len(filtered)} candidates without "
                "vision-confirmed active tennis points."
            )

    return filtered, logs


def source_quality_sort_key(
    video: SourceVideoAsset,
    *,
    settings: Any,
) -> tuple[float, ...]:
    """Return a ranking tuple that favors viral-caliber, edit-friendly sources."""

    preferred_views = float(video.view_count >= settings.preferred_source_view_count)
    analysis_present = float(video.media_analysis is not None)
    media_quality = (
        float(video.media_analysis.quality_score)
        if video.media_analysis is not None
        else 0.0
    )
    known_renderable_duration = float(
        video.duration_seconds is not None
        and video.duration_seconds
        >= MIN_TARGET_RENDER_SECONDS - SOURCE_END_TOLERANCE_SECONDS
    )
    return (
        analysis_present,
        known_renderable_duration,
        source_viral_potential_score(video, settings=settings),
        float(_duration_fit_rank(video.duration_seconds)),
        media_quality,
        min(video.weighted_engagement_rate, 1.0),
        _view_velocity_rank(video),
        preferred_views,
        float(video.engagement_score + (video.like_count * 3)),
        float(video.view_count),
    )


def source_viral_potential_score(
    video: SourceVideoAsset,
    *,
    settings: Any,
) -> float:
    """Score observable short-form signals without claiming to predict virality."""

    text = _normal_text(
        " ".join((video.origin_account, video.audio_id, video.raw_transcript))
    )
    preferred_views = max(1, int(settings.preferred_source_view_count))
    momentum = min(20.0, (video.view_count / preferred_views) * 15.0)
    if video.published_at is not None:
        momentum += min(5.0, _view_velocity_rank(video) / 50_000.0)

    stakes = min(
        20.0,
        8.0 * sum(_contains_term(text, term) for term in HIGH_STAKES_TERMS),
    )
    unusual_terms = (
        "tweener",
        "around the net",
        "dive",
        "diving",
        "impossible",
        "unreal",
        "hot shot",
        "trick shot",
        "saved match point",
    )
    unusual_action = min(
        15.0,
        5.0 * sum(_contains_term(text, term) for term in unusual_terms),
    )
    human_payoff = min(
        15.0,
        4.0 * sum(_contains_term(text, term) for term in HUMAN_PAYOFF_TERMS),
    )
    content_score = source_content_score(video)
    hook_and_completeness = 10.0 if content_score >= 7 else 6.0 if content_score >= 3 else 0.0
    vertical_fit = 5.0
    if video.source_width and video.source_height:
        vertical_fit = 10.0 if video.source_height >= video.source_width else 7.0
    novelty = min(
        5.0,
        2.0 * sum(_contains_term(text, term) for term in VIRAL_MOMENT_TERMS),
    )

    assessment = (
        video.media_analysis.visual_assessment if video.media_analysis is not None else None
    )
    if assessment is not None:
        unusual_action = max(unusual_action, assessment.action_score * 1.5)
        hook_and_completeness = max(
            hook_and_completeness,
            assessment.viral_moment_score,
        )
        vertical_fit = float(assessment.vertical_fit_score)
        if not assessment.active_point_visible:
            hook_and_completeness = 0.0

    return round(
        min(
            100.0,
            momentum
            + stakes
            + unusual_action
            + human_payoff
            + hook_and_completeness
            + vertical_fit
            + novelty,
        ),
        2,
    )


def source_content_score(video: SourceVideoAsset) -> int:
    """Score whether metadata suggests an actual point/rally/match moment."""

    text = _normal_text(
        " ".join(
            [
                video.origin_account,
                video.audio_id,
                video.raw_transcript,
            ]
        )
    )
    score = 0
    score += sum(1 for term in PLAYER_TERMS if _contains_term(text, term))
    score += 3 * sum(1 for term in ACTION_TERMS if _contains_term(text, term))
    score += 4 * sum(1 for term in HIGH_STAKES_TERMS if _contains_term(text, term))
    score += 2 * sum(1 for term in HUMAN_PAYOFF_TERMS if _contains_term(text, term))
    score += sum(1 for term in VIRAL_MOMENT_TERMS if _contains_term(text, term))
    score -= 2 * sum(1 for term in LOW_ACTION_TERMS if _contains_term(text, term))

    weak_only = (
        score == 0
        and any(_contains_term(text, term) for term in WEAK_CONTENT_TERMS)
    )
    if weak_only:
        return -1
    return score


def source_looks_preedited(video: SourceVideoAsset) -> bool:
    """Detect source titles that imply persistent baked ranking/list graphics."""

    text = _normal_text(video.raw_transcript)
    return any(_contains_term(text, term) for term in PREEDITED_FORMAT_TERMS)


def deduplicate_sources(
    videos: Sequence[SourceVideoAsset],
) -> tuple[list[SourceVideoAsset], int]:
    """Keep the strongest record for each stable platform source identity."""

    best_by_key: dict[str, SourceVideoAsset] = {}
    for video in videos:
        key = canonical_source_key(video)
        current = best_by_key.get(key)
        if current is None or _raw_popularity(video) > _raw_popularity(current):
            best_by_key[key] = video
    unique = list(best_by_key.values())
    return unique, len(videos) - len(unique)


def canonical_source_key(video: SourceVideoAsset) -> str:
    """Return a query-insensitive source key for caching and deduplication."""

    if video.source_id:
        return f"{video.platform.value}:{video.source_id.casefold()}"
    parsed = urlsplit(str(video.video_url))
    canonical_url = urlunsplit(
        (parsed.scheme.casefold(), parsed.netloc.casefold(), parsed.path.rstrip("/"), "", "")
    )
    return f"{video.platform.value}:{canonical_url}"


def _raw_popularity(video: SourceVideoAsset) -> tuple[int, int]:
    return video.engagement_score + (video.like_count * 3), video.view_count


def _engagement_metrics_are_reported(video: SourceVideoAsset) -> bool:
    return any(
        (
            video.like_count,
            video.comment_count,
            video.share_count,
            video.save_count,
        )
    )


def _view_velocity_rank(video: SourceVideoAsset) -> float:
    if video.published_at is None:
        return 0.0
    published_at = video.published_at
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=timezone.utc)
    age_hours = max(
        1.0,
        (datetime.now(timezone.utc) - published_at.astimezone(timezone.utc)).total_seconds()
        / 3600.0,
    )
    return min(video.view_count / age_hours, 1_000_000.0)


def _duration_is_allowed(
    duration_seconds: float | None,
    *,
    min_seconds: float,
    max_seconds: float,
) -> bool:
    """Accept unknown durations, but reject known clips outside the target band."""

    if duration_seconds is None:
        return True
    return (
        min_seconds - SOURCE_END_TOLERANCE_SECONDS
        <= duration_seconds
        <= max_seconds + SOURCE_END_TOLERANCE_SECONDS
    )


def _publication_age_is_allowed(
    published_at: datetime | None,
    *,
    max_age_days: int,
) -> bool:
    if published_at is None:
        return True
    normalized = (
        published_at
        if published_at.tzinfo is not None
        else published_at.replace(tzinfo=timezone.utc)
    ).astimezone(timezone.utc)
    now = datetime.now(timezone.utc)
    age_seconds = (now - normalized).total_seconds()
    return -86_400 <= age_seconds <= max_age_days * 86_400


def _duration_fit_rank(duration_seconds: float | None) -> int:
    """Rank source durations by how naturally they fit a 30-45s output."""

    if duration_seconds is None:
        return 0
    if MIN_TARGET_RENDER_SECONDS <= duration_seconds <= MAX_TARGET_RENDER_SECONDS:
        return 3
    if duration_seconds >= MIN_TARGET_RENDER_SECONDS:
        return 2
    if duration_seconds >= MIN_ACCEPTABLE_SOURCE_SECONDS:
        return 1
    return 0


def _normal_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _contains_term(text: str, term: str) -> bool:
    pattern = r"(?<![a-z0-9])" + re.escape(term.casefold()) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None
