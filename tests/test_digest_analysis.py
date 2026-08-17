"""Measured rules behind the weekly digest's advice."""

from __future__ import annotations

from services.competitor_intelligence import CompetitorVideo, PatternScore
from services.digest_analysis import (
    duration_finding,
    title_pattern_findings,
    within_channel_ratios,
)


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


def _band_videos() -> list[CompetitorVideo]:
    """Five short videos that beat their channel, five long ones that lose."""

    videos: list[CompetitorVideo] = []
    for index in range(5):
        videos.append(
            _video(f"short{index}", "c1", 300, duration_seconds=12.0)
        )
        videos.append(
            _video(f"long{index}", "c1", 50, duration_seconds=45.0)
        )
    return videos


def test_the_winning_duration_band_is_the_one_with_the_best_median_ratio() -> None:
    finding = duration_finding(_band_videos(), our_median_duration=45.0)

    assert finding is not None
    assert "0-15s" in finding.headline
    assert "45" in finding.evidence
    assert finding.samples == 5
    assert finding.thin is False


def test_no_duration_band_is_claimed_without_enough_videos() -> None:
    """Four videos in a bucket is noise; naming it invites acting on noise."""

    videos = [_video(f"v{i}", "c1", 300, duration_seconds=12.0) for i in range(4)]
    videos.extend(_video(f"w{i}", "c1", 50, duration_seconds=45.0) for i in range(4))

    assert duration_finding(videos, our_median_duration=45.0) is None


def test_no_finding_when_we_already_sit_in_the_winning_band() -> None:
    """Advice to keep doing what you do is noise dressed as advice."""

    assert duration_finding(_band_videos(), our_median_duration=12.0) is None


def test_no_duration_advice_when_we_have_no_median_of_our_own() -> None:
    """With no measured posts there is nothing to compare the niche against."""

    assert duration_finding(_band_videos(), our_median_duration=None) is None


def _pattern(name: str, multiplier: float, samples: int = 6) -> PatternScore:
    return PatternScore(
        kind="title",
        pattern=name,
        samples=samples,
        channels=2,
        median_outperformance=multiplier,
    )


def test_it_names_the_winning_title_features_our_titles_lack() -> None:
    patterns = [_pattern("question", 2.4), _pattern("emoji", 1.8)]

    findings = title_pattern_findings(
        patterns,
        our_titles=["Alcaraz breaks serve 6-5 \U0001f92f"],
    )

    assert len(findings) == 1
    assert "question" in findings[0].headline
    assert "2.40x" in findings[0].evidence
    assert findings[0].samples == 6


def test_a_feature_our_titles_already_use_is_not_advice() -> None:
    findings = title_pattern_findings(
        [_pattern("question", 2.4)],
        our_titles=["Was this the best point ever?"],
    )

    assert findings == ()


def test_hashtag_patterns_are_not_treated_as_title_coverage() -> None:
    """We do not store our own hashtags, so we cannot claim to know them."""

    hashtag = PatternScore(
        kind="hashtag",
        pattern="tennis",
        samples=9,
        channels=3,
        median_outperformance=3.0,
    )

    assert title_pattern_findings([hashtag], our_titles=["a title"]) == ()


def test_a_winning_length_feature_reads_as_a_length_not_a_missing_feature() -> None:
    """You rewrite a title shorter; you do not add 'length_short' to it."""

    findings = title_pattern_findings(
        [_pattern("length_short", 2.1)],
        our_titles=["A medium length title of about seven words"],
    )

    assert len(findings) == 1
    assert "length_short" not in findings[0].headline
    assert "length_short" not in findings[0].action
    assert "4 words or fewer" in findings[0].headline
    assert "Aim for 4 words or fewer" in findings[0].action


def test_no_title_advice_when_we_have_published_no_titles() -> None:
    """With nothing published there is no habit to report, only missing data."""

    assert title_pattern_findings([_pattern("question", 2.4)], our_titles=[]) == ()
