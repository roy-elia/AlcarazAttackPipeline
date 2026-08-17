"""Measured rules behind the weekly digest's advice."""

from __future__ import annotations

from services.competitor_intelligence import CompetitorVideo
from services.digest_analysis import within_channel_ratios


def _video(video_id: str, channel: str, views: int, **kwargs) -> CompetitorVideo:
    return CompetitorVideo(
        video_id=video_id,
        channel_id=channel,
        channel_title=channel,
        channel_followers=1000,
        title=kwargs.get("title", "a title"),
        description=kwargs.get("description", ""),
        tags=kwargs.get("tags", ()),
        duration_seconds=kwargs.get("duration_seconds", 20.0),
        view_count=views,
        like_count=10,
        comment_count=1,
        published_on=kwargs.get("published_on", "20260801"),
    )


def test_ratio_is_views_over_the_channels_own_median() -> None:
    videos = [_video(f"v{i}", "c1", views) for i, views in enumerate((10, 20, 30, 40, 50))]

    ratios = within_channel_ratios(videos)

    # Median of the five is 30: v2 sits exactly on it, and v4's 50 views run 1.67x.
    assert ratios["v2"] == 1.0
    assert ratios["v4"] == 50 / 30


def test_a_channel_too_small_to_have_a_median_is_excluded() -> None:
    """Four videos cannot establish what normal looks like for a channel."""

    videos = [_video(f"v{i}", "small", 100) for i in range(4)]

    assert within_channel_ratios(videos) == {}


def test_a_channel_with_no_views_is_excluded_rather_than_dividing_by_zero() -> None:
    videos = [_video(f"v{i}", "zero", 0) for i in range(5)]

    assert within_channel_ratios(videos) == {}
