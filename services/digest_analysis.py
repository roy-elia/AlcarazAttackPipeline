"""Measured rules that turn the digest's data into advice.

Pure by construction: every function here takes already-loaded records and
returns findings. Nothing opens a store, and nothing reaches the network, so
each rule is testable on a handful of synthetic rows.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

from services.competitor_intelligence import (
    MIN_CHANNEL_VIDEOS,
    MIN_PATTERN_SAMPLES,
    CompetitorVideo,
    PatternScore,
    rank_patterns,
    title_features,
)
from services.youtube_performance import YouTubePerformanceSnapshot


#: How recent a competitor upload must be to count as the current cohort.
TREND_RECENT_DAYS = 30
#: A duration band needs this many videos before its median means anything.
MIN_BUCKET_VIDEOS = 5
#: How far a duration band must beat its channels' median before it is worth
#: restructuring an edit around. Matches the bar _proposals already applies in
#: services/weekly_digest.py: below this the "winning" band is the field.
MIN_BAND_OUTPERFORMANCE = 1.15
#: An origin account needs this many of our posts before it is ranked.
MIN_ACCOUNT_POSTS = 2
#: Below this many mature owned posts, every owned-page number is labelled
#: provisional. Four videos cannot separate a title effect from luck.
MIN_OWNED_POSTS_FOR_CONFIDENCE = 8
#: Two accounts a point apart are the same account as far as this report is
#: concerned. Below this gap the ranking is noise, and a directive built on
#: noise costs more than saying nothing.
MIN_RETENTION_GAP_POINTS = 10.0
#: How much a pattern's multiplier must move between cohorts before the change
#: is called a direction. Below this it is the same performance measured twice,
#: and "losing ground" is a claim the data does not make.
MIN_TREND_CHANGE = 0.20
#: A candidate pool, not a display cap. Both cohorts are ranked before they are
#: intersected, so a pattern cut from one side's ranking disappears from the
#: comparison entirely. Set high enough that only rank_patterns' own sample and
#: coverage filters decide what survives; trimming for display happens later.
TREND_CANDIDATE_LIMIT = 500
MAX_TIPS_PER_VIDEO = 3
MAX_SUMMARY_ACTIONS = 3
DIGEST_PERIOD_DAYS = 7
#: Competitor patterns worth showing. More than this and the reader stops
#: reading, which costs more than the omitted rows are worth.
MAX_REPORTED_PATTERNS = 6
DURATION_BUCKETS: tuple[tuple[int, int | None], ...] = (
    (0, 15),
    (15, 25),
    (25, 35),
    (35, 60),
    (60, None),
)
#: Length is not a feature a title can add, it is what the title already is, so
#: it needs its own phrasing. The bands mirror title_features' own thresholds.
_LENGTH_PHRASES = {
    "length_short": ("short, 4 words or fewer", "4 words or fewer"),
    "length_medium": ("medium, 5 to 8 words", "5 to 8 words"),
    "length_long": ("long, 9 words or more", "9 words or more"),
}


@dataclass(frozen=True, slots=True)
class Finding:
    """One measured observation and the change it argues for.

    `evidence` carries the numbers with units so a reader can check the claim,
    and `samples` carries what it rests on. `thin` marks a finding kept for
    visibility even though its sample cannot support a verdict.
    """

    lever: str
    headline: str
    evidence: str
    action: str
    samples: int
    thin: bool = False
    #: The video a finding is about, when it concerns one specific post rather
    #: than a pattern across many. Lets a report attach a tip to its own video
    #: without matching on rendered text.
    subject: str | None = None


def within_channel_ratios(
    videos: Sequence[CompetitorVideo],
) -> dict[str, float]:
    """Map each video id to its views over its own channel's median views.

    Dividing by the channel's own median is the whole idea: it removes how big
    the channel is and leaves the part plausibly attributable to the video's own
    choices. Ranking raw views instead just rediscovers which channels are large.
    """

    by_channel: dict[str, list[CompetitorVideo]] = defaultdict(list)
    for video in videos:
        by_channel[video.channel_id].append(video)

    ratios: dict[str, float] = {}
    for channel_videos in by_channel.values():
        if len(channel_videos) < MIN_CHANNEL_VIDEOS:
            continue
        median_views = statistics.median(
            video.view_count for video in channel_videos
        )
        if median_views <= 0:
            continue
        for video in channel_videos:
            ratios[video.video_id] = video.view_count / median_views
    return ratios


def _bucket_for(duration: float) -> tuple[int, int | None] | None:
    for low, high in DURATION_BUCKETS:
        if duration >= low and (high is None or duration < high):
            return (low, high)
    return None


def _band_label(bucket: tuple[int, int | None]) -> str:
    low, high = bucket
    return f"{low}s+" if high is None else f"{low}-{high}s"


def duration_finding(
    videos: Sequence[CompetitorVideo],
    *,
    our_median_duration: float | None,
) -> Finding | None:
    """Name the duration band that wins in the niche, when ours is not it."""

    if our_median_duration is None:
        return None
    ratios = within_channel_ratios(videos)
    buckets: dict[tuple[int, int | None], list[float]] = defaultdict(list)
    for video in videos:
        ratio = ratios.get(video.video_id)
        if ratio is None or video.duration_seconds is None:
            continue
        bucket = _bucket_for(video.duration_seconds)
        if bucket is not None:
            buckets[bucket].append(ratio)

    eligible = {
        bucket: statistics.median(values)
        for bucket, values in buckets.items()
        if len(values) >= MIN_BUCKET_VIDEOS
    }
    if not eligible:
        return None

    best = max(eligible, key=lambda bucket: eligible[bucket])
    if eligible[best] < MIN_BAND_OUTPERFORMANCE:
        return None
    if _bucket_for(our_median_duration) == best:
        return None

    return Finding(
        lever="duration",
        headline=f"The {_band_label(best)} band wins in your niche",
        evidence=(
            f"{_band_label(best)} videos run {eligible[best]:.2f}x their own "
            f"channel median across {len(buckets[best])} videos; your posts "
            f"median {our_median_duration:.0f}s"
        ),
        action=f"Cut the next edit into the {_band_label(best)} band",
        samples=len(buckets[best]),
    )


def title_pattern_findings(
    patterns: Sequence[PatternScore],
    *,
    our_titles: Sequence[str],
) -> tuple[Finding, ...]:
    """Name ranked title features our own titles do not use.

    Only `kind == "title"` is considered. Hashtag patterns are reported to the
    reader elsewhere as recommendations, because neither the publish ledger nor
    the performance store keeps the hashtags we actually posted - so a coverage
    claim about them would be invented rather than measured. Findings preserve
    the order `patterns` arrives in, so callers must pass patterns already
    ranked strongest first - `rank_patterns` does this today.
    """

    if not our_titles:
        # "Never use X" is vacuously true with nothing published; it would read
        # as a list of habits to break when there are no habits.
        return ()

    ours: set[str] = set()
    for title in our_titles:
        ours.update(title_features(title))

    findings: list[Finding] = []
    for pattern in patterns:
        if pattern.kind != "title" or pattern.pattern in ours:
            continue
        phrase = _LENGTH_PHRASES.get(pattern.pattern)
        if phrase is None:
            headline = f"Your titles never use '{pattern.pattern}'"
            action = f"Write the next title with '{pattern.pattern}'"
        else:
            headline = f"The titles that win in your niche are {phrase[0]}"
            action = f"Aim for {phrase[1]} in the next title"
        findings.append(
            Finding(
                lever="titles",
                headline=headline,
                evidence=(
                    f"titles with '{pattern.pattern}' run "
                    f"{pattern.median_outperformance:.2f}x their own channel "
                    f"median across {pattern.samples} videos in "
                    f"{pattern.channels} channels"
                ),
                action=action,
                samples=pattern.samples,
            )
        )
    return tuple(findings)


def hook_findings(
    snapshots: Sequence[YouTubePerformanceSnapshot],
) -> tuple[Finding, ...]:
    """Raise hooks on posts that retained below our own median.

    Association only. The store holds `average_view_percentage` for the whole
    video and no per-second curve, so nothing here can show that the hook is
    where a viewer left.
    """

    measured = [
        snapshot
        for snapshot in snapshots
        if snapshot.average_view_percentage is not None and snapshot.hook_text
    ]
    if not measured:
        return ()
    median = statistics.median(
        snapshot.average_view_percentage for snapshot in measured
    )
    thin = len(measured) < MIN_OWNED_POSTS_FOR_CONFIDENCE
    scored: list[tuple[float, Finding]] = []
    for snapshot in measured:
        gap = median - snapshot.average_view_percentage
        if gap < MIN_RETENTION_GAP_POINTS:
            continue
        scored.append(
            (
                gap,
                Finding(
                    lever="hook",
                    headline="This hook sits with below-median retention",
                    evidence=(
                        f'"{snapshot.hook_text}" held '
                        f"{snapshot.average_view_percentage:.0f}% against your "
                        f"median {median:.0f}%"
                    ),
                    action=(
                        "Try a sharper opening line on the next edit from this "
                        "angle"
                    ),
                    # Each finding is a claim about this one post's hook, not
                    # about the population the median was drawn from.
                    samples=1,
                    thin=thin,
                    subject=snapshot.video_id,
                ),
            )
        )
    # Worst gap first: a caller that truncates keeps the strongest signal
    # instead of whichever snapshot happened to come first.
    scored.sort(key=lambda item: -item[0])
    return tuple(finding for _gap, finding in scored)


def source_findings(
    snapshots: Sequence[YouTubePerformanceSnapshot],
) -> tuple[Finding, ...]:
    """Rank origin accounts by the median retention of what they produced."""

    by_account: dict[str, list[float]] = defaultdict(list)
    for snapshot in snapshots:
        if snapshot.origin_account and snapshot.average_view_percentage is not None:
            by_account[snapshot.origin_account].append(
                snapshot.average_view_percentage
            )

    ranked = {
        account: statistics.median(values)
        for account, values in by_account.items()
        if len(values) >= MIN_ACCOUNT_POSTS
    }
    if len(ranked) < 2:
        return ()

    best = max(ranked, key=lambda account: ranked[account])
    worst = min(ranked, key=lambda account: ranked[account])
    if ranked[best] - ranked[worst] < MIN_RETENTION_GAP_POINTS:
        # A gap this small is noise, not a signal - and at a gap of zero
        # `best` and `worst` can be the same account, which would read as a
        # self-contradictory finding.
        return ()
    total = sum(len(by_account[account]) for account in ranked)
    return (
        Finding(
            lever="sources",
            headline=f"Sources from {best} retain best",
            evidence=(
                f"{best} median {ranked[best]:.0f}% over "
                f"{len(by_account[best])} posts; {worst} median "
                f"{ranked[worst]:.0f}% over {len(by_account[worst])} posts"
            ),
            action=f"Favour {best} in the scout's account list",
            samples=total,
            thin=total < MIN_OWNED_POSTS_FOR_CONFIDENCE,
        ),
    )


def _published_date(video: CompetitorVideo) -> datetime | None:
    """Parse the store's YYYYMMDD string, skipping anything unreadable.

    A malformed date is one bad row from a third-party scrape, and losing the
    whole weekly digest to it would be a poor trade.
    """

    raw = (video.published_on or "").strip()
    if len(raw) != 8 or not raw.isdigit():
        return None
    try:
        return datetime.strptime(raw, "%Y%m%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def trend_findings(
    videos: Sequence[CompetitorVideo],
    *,
    now: datetime,
) -> tuple[tuple[Finding, ...], tuple[Finding, ...]]:
    """Compare pattern strength in recent uploads against older ones.

    Recency cohorts, not velocity. The store keeps one row per video and
    overwrites `view_count` each capture, so no view history exists to measure
    growth from. A verdict needs MIN_PATTERN_SAMPLES videos in *both* cohorts,
    because a direction cannot be read off a single side.
    """

    cutoff = now - timedelta(days=TREND_RECENT_DAYS)
    recent: list[CompetitorVideo] = []
    older: list[CompetitorVideo] = []
    for video in videos:
        published = _published_date(video)
        if published is None:
            continue
        (recent if published >= cutoff else older).append(video)

    recent_scores = {
        (score.kind, score.pattern): score
        for score in rank_patterns(recent, limit=TREND_CANDIDATE_LIMIT)
    }
    older_scores = {
        (score.kind, score.pattern): score
        for score in rank_patterns(older, limit=TREND_CANDIDATE_LIMIT)
    }

    rising: list[Finding] = []
    fading: list[Finding] = []
    for key, new_score in recent_scores.items():
        old_score = older_scores.get(key)
        if old_score is None:
            continue
        if new_score.samples < MIN_PATTERN_SAMPLES or old_score.samples < MIN_PATTERN_SAMPLES:
            continue
        delta = new_score.median_outperformance - old_score.median_outperformance
        if abs(delta) < MIN_TREND_CHANGE:
            # Same performance measured twice - a tie or near-tie is not a
            # direction, and reporting one invents movement the data lacks.
            continue
        is_rising = delta > 0

        kind, pattern = key
        phrase = _LENGTH_PHRASES.get(pattern) if kind == "title" else None
        if phrase is None:
            headline = f"'{pattern}' is {'gaining' if is_rising else 'losing'} ground in recent uploads"
            action = f"Lean into '{pattern}'" if is_rising else f"Stop relying on '{pattern}'"
        else:
            verb = "gaining" if is_rising else "losing"
            headline = f"Titles that are {phrase[0]} are {verb} ground"
            action = (
                f"Aim for {phrase[1]} in the next title" if is_rising
                else f"Move away from {phrase[1]}"
            )

        finding = Finding(
            lever="trend",
            headline=headline,
            evidence=(
                f"{new_score.median_outperformance:.2f}x across "
                f"{new_score.samples} uploads in the last "
                f"{TREND_RECENT_DAYS} days, against "
                f"{old_score.median_outperformance:.2f}x across "
                f"{old_score.samples} older ones"
            ),
            action=action,
            samples=new_score.samples + old_score.samples,
        )
        (rising if is_rising else fading).append(finding)
    return tuple(rising), tuple(fading)
