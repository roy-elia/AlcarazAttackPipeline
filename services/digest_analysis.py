"""Measured rules that turn the digest's data into advice.

Pure by construction: every function here takes already-loaded records and
returns findings. Nothing opens a store, and nothing reaches the network, so
each rule is testable on a handful of synthetic rows.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass
from typing import Sequence

from services.competitor_intelligence import (
    MIN_CHANNEL_VIDEOS,
    CompetitorVideo,
)


#: How recent a competitor upload must be to count as the current cohort.
TREND_RECENT_DAYS = 30
#: A duration band needs this many videos before its median means anything.
MIN_BUCKET_VIDEOS = 5
#: An origin account needs this many of our posts before it is ranked.
MIN_ACCOUNT_POSTS = 2
MAX_TIPS_PER_VIDEO = 3
MAX_SUMMARY_ACTIONS = 3
DURATION_BUCKETS: tuple[tuple[int, int | None], ...] = (
    (0, 15),
    (15, 25),
    (25, 35),
    (35, 60),
    (60, None),
)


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
