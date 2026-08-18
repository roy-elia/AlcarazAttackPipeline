"""A weekly report on what the channel did and what the niche rewarded.

Three sources, deliberately in one place: how much was published, how the
published videos actually held viewers, and which metadata patterns beat their
own channel's median elsewhere. Separately each is a number; together they are
the only way to tell a metadata problem from a supply problem.

The report proposes and never applies. At the sample sizes involved an
auto-tuner would be fitting noise, and the judgement it would be automating is
exactly the judgement worth keeping human. Anything it suggests is phrased as a
change the operator can accept or ignore.

It is also built to say when it does not know. A section with too little behind
it reports that it has too little behind it, rather than presenting a median of
three as a finding.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Sequence

from config import Settings, get_settings
from models import Platform
from services.competitor_intelligence import (
    CompetitorIntelligenceStore,
    PatternScore,
    rank_patterns,
)
from services.digest_analysis import (
    DIGEST_PERIOD_DAYS,
    MAX_REPORTED_PATTERNS,
    MIN_OWNED_POSTS_FOR_CONFIDENCE,
    Finding,
)
from services.digest_report import build_deep_report
from services.publish_ledger import PublishLedger
from services.telegram import TELEGRAM_MESSAGE_LIMIT
from services.telegram_review_registry import TelegramReviewRegistry
from services.weekly_report import build_weekly_summary
from services.youtube_performance import (
    YouTubePerformanceSnapshot,
    YouTubePerformanceStore,
)


#: Failure reasons worth naming. A long tail of one-offs is not a section
#: anybody reads to the end, so the remainder is counted rather than listed.
MAX_REPORTED_FAILURE_REASONS = 5
MAX_PROPOSALS = 3

#: Per-video lines the message carries. The rest are counted and named, because
#: a message that silently drops posts reads the same as one with fewer posts.
MAX_SUMMARY_VIDEOS = 5


@dataclass(frozen=True, slots=True)
class DigestSection:
    """One titled block of lines, ordered by how much it should survive."""

    title: str
    lines: tuple[str, ...]
    #: Lower drops first when the message will not fit.
    priority: int

    def render(self) -> str:
        return "\n".join((self.title, *(f"  {line}" for line in self.lines)))


@dataclass(frozen=True, slots=True)
class DigestReport:
    """A rendered weekly digest plus the parts it was assembled from."""

    generated_at: datetime
    sections: tuple[DigestSection, ...]
    proposals: tuple[str, ...] = field(default=())

    def as_message(self, limit: int = TELEGRAM_MESSAGE_LIMIT) -> str:
        """Render within the transport's budget, dropping the least useful first.

        Assembled to a budget rather than truncated at the end, because a plain
        cut would take the tail - and the tail is where the proposals are.
        """

        header = f"Weekly digest - {self.generated_at:%Y-%m-%d}"
        kept = sorted(self.sections, key=lambda section: -section.priority)
        while True:
            blocks = [header]
            blocks.extend(
                section.render()
                for section in sorted(kept, key=lambda item: -item.priority)
            )
            if self.proposals:
                blocks.append(
                    "\n".join(
                        ("Worth considering:", *(f"  - {item}" for item in self.proposals))
                    )
                )
            blocks.append("Full report attached.")
            message = "\n\n".join(blocks)
            if len(message) <= limit or len(kept) <= 1:
                return message[:limit]
            kept.pop()


def build_digest(
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    performance_store: YouTubePerformanceStore | None = None,
    competitor_store: CompetitorIntelligenceStore | None = None,
    publish_ledger: PublishLedger | None = None,
    review_registry: TelegramReviewRegistry | None = None,
) -> DigestReport:
    """Assemble the weekly digest from the ledgers, without touching a network."""

    settings = settings or get_settings()
    instant = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    performance = performance_store or YouTubePerformanceStore(settings=settings)
    competitors = competitor_store or CompetitorIntelligenceStore(settings=settings)
    ledger = publish_ledger or PublishLedger(settings=settings)
    registry = review_registry or TelegramReviewRegistry.from_settings(settings)

    snapshots = performance.snapshots(window_hours=24)
    patterns = rank_patterns(competitors.videos(), limit=MAX_REPORTED_PATTERNS)
    deep = build_deep_report(
        settings,
        now=instant,
        performance_store=performance,
        competitor_store=competitors,
    )
    sections = [
        _actions_section(deep.actions),
        _throughput_section(ledger, instant),
        _reliability_section(registry, ledger, instant),
        _owned_section(snapshots),
        _competitor_section(patterns, competitors.channel_counts()),
    ]
    return DigestReport(
        generated_at=instant,
        sections=tuple(sections),
        proposals=_proposals(snapshots, patterns),
    )


def _throughput_section(ledger: PublishLedger, now: datetime) -> DigestSection:
    """Report how much was published, which usually dominates everything else."""

    lines: list[str] = []
    cutoff = now - timedelta(days=DIGEST_PERIOD_DAYS)
    for platform in (Platform.YOUTUBE_SHORTS, Platform.TIKTOK):
        records = ledger.successful_publications(
            destination_platform=platform,
            limit=500,
        )
        recent = 0
        for record in records:
            published = _parse_timestamp(record.get("updated_at"))
            if published is not None and published >= cutoff:
                recent += 1
        target = DIGEST_PERIOD_DAYS  # the configured goal is one per day
        lines.append(
            f"{platform.value}: {recent} of {target} published in "
            f"{DIGEST_PERIOD_DAYS} days"
        )
        # A draft is finished work one tap from being a post, and it is counted
        # nowhere above: publications are what throughput measures. Without
        # this line the digest reports a zero and never says a video is sitting
        # in the app waiting for the only person who can publish it.
        waiting = ledger.drafted_count(
            destination_platform=platform,
            since=cutoff,
        )
        if waiting:
            lines.append(
                f"{waiting} waiting in your {_destination_label(platform)} drafts "
                f"- finish one in the app to publish it"
            )
    return DigestSection(title="Published", lines=tuple(lines), priority=100)


def _destination_label(platform: Platform) -> str:
    """The destination's name as the creator would say it."""

    return "TikTok" if platform is Platform.TIKTOK else "YouTube"


def _reliability_section(
    registry: TelegramReviewRegistry,
    ledger: PublishLedger,
    now: datetime,
) -> DigestSection:
    """Report what the pipeline dropped this week, and why it dropped it.

    Sits just under throughput: when work is disappearing, the cause outranks
    per-video retention. Rejections are counted apart from failures because a
    reviewer saying no is a decision, not a fault.
    """

    summary = build_weekly_summary(
        registry=registry,
        ledger=ledger,
        destination_platform=(Platform.YOUTUBE_SHORTS, Platform.TIKTOK),
        now=now,
    )
    if not summary.failed and not summary.failure_reasons:
        detail = f", {summary.rejected} rejected" if summary.rejected else ""
        return DigestSection(
            title="What failed",
            lines=(f"nothing failed{detail}",),
            priority=95,
        )

    drafted = f"{summary.drafted} drafted, " if summary.drafted else ""
    lines = [
        f"{summary.failed} failed, {summary.rejected} rejected, "
        f"{drafted}{summary.successful} published"
    ]
    # Already ordered worst-first by the summary builder.
    lines.extend(
        f"{count}x  {reason}"
        for reason, count in summary.failure_reasons[:MAX_REPORTED_FAILURE_REASONS]
    )
    remaining = len(summary.failure_reasons) - MAX_REPORTED_FAILURE_REASONS
    if remaining > 0:
        lines.append(f"+{remaining} more")
    return DigestSection(title="What failed", lines=tuple(lines), priority=95)


def _owned_section(
    snapshots: Sequence[YouTubePerformanceSnapshot],
) -> DigestSection:
    """Report each recent video against the channel's own median retention."""

    if not snapshots:
        return DigestSection(
            title="Your posts",
            lines=("no measured posts yet",),
            priority=90,
        )

    retentions = [
        snapshot.average_view_percentage
        for snapshot in snapshots
        if snapshot.average_view_percentage is not None
    ]
    lines: list[str] = []
    if retentions:
        median = statistics.median(retentions)
        lines.append(f"median day-1 retention: {median:.0f}%")
    recent = sorted(snapshots, key=lambda item: item.published_at, reverse=True)[
        :MAX_SUMMARY_VIDEOS
    ]
    for snapshot in recent:
        title = (snapshot.metadata_title or snapshot.video_id)[:44]
        retention = (
            f"{snapshot.average_view_percentage:.0f}%"
            if snapshot.average_view_percentage is not None
            else "no retention"
        )
        lines.append(f"{snapshot.views:>6} views  {retention:>5}  {title}")
    remainder = len(snapshots) - MAX_SUMMARY_VIDEOS
    if remainder > 0:
        lines.append(f"+{remainder} more in the attached report")
    if len(snapshots) < MIN_OWNED_POSTS_FOR_CONFIDENCE:
        # Said plainly rather than implied, because the shape of this section
        # looks identical whether it rests on four posts or forty.
        lines.append(
            f"provisional: {len(snapshots)} measured posts, "
            f"{MIN_OWNED_POSTS_FOR_CONFIDENCE} before these compare meaningfully"
        )
    return DigestSection(title="Your posts", lines=tuple(lines), priority=90)


def _actions_section(actions: Sequence[Finding]) -> DigestSection:
    """The only section that says what to change, so nothing outranks it."""

    lines = [
        f"{finding.action} - {finding.evidence}"
        + (" [thin evidence]" if finding.thin else "")
        for finding in actions
    ]
    return DigestSection(
        title="Do this week",
        lines=tuple(lines) or ("nothing cleared the evidence bar this week",),
        priority=110,
    )


def _competitor_section(
    patterns: Sequence[PatternScore],
    channel_counts: dict[str, int],
) -> DigestSection:
    """Report the patterns that beat their own channel's median elsewhere."""

    if not channel_counts:
        return DigestSection(
            title="In the niche",
            lines=("no competitor channels captured yet",),
            priority=80,
        )
    captured = (
        f"captured {sum(channel_counts.values())} videos from "
        f"{_plural(len(channel_counts), 'channel')}"
    )
    if not patterns:
        return DigestSection(
            title="In the niche",
            lines=(captured, "no pattern has enough samples yet"),
            priority=80,
        )
    # The multiplier is against each pattern's own channel median, so entries
    # below 1.00x are things that underperformed. Naming that stops the whole
    # list reading as a set of recommendations.
    lines = [captured, "multiplier vs each pattern's own channel median:"]
    lines.extend(pattern.as_line() for pattern in patterns)
    return DigestSection(title="In the niche", lines=tuple(lines), priority=80)


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _proposals(
    snapshots: Sequence[YouTubePerformanceSnapshot],
    patterns: Sequence[PatternScore],
) -> tuple[str, ...]:
    """Turn the strongest contrasts into changes an operator can accept.

    Only contrasts: a pattern that outperforms elsewhere AND differs from what
    this channel already does. A suggestion to keep doing what you do is noise
    dressed as advice.
    """

    proposals: list[str] = []
    own_titles = [
        snapshot.metadata_title
        for snapshot in snapshots
        if snapshot.metadata_title
    ]

    for pattern in patterns:
        if len(proposals) >= MAX_PROPOSALS:
            break
        if pattern.median_outperformance < 1.15:
            continue
        if pattern.kind == "title" and pattern.pattern.startswith("length_") and own_titles:
            own_median_words = statistics.median(
                len(title.split()) for title in own_titles
            )
            band = _length_band(own_median_words)
            if band != pattern.pattern:
                proposals.append(
                    f"competitors' {pattern.pattern.removeprefix('length_')} titles run "
                    f"{pattern.median_outperformance:.2f}x their channel median; "
                    f"yours average {own_median_words:.0f} words ({band.removeprefix('length_')})"
                )
            continue
        if pattern.kind == "tag":
            proposals.append(
                f"tag '{pattern.pattern}' runs {pattern.median_outperformance:.2f}x "
                f"elsewhere across {pattern.channels} channel(s); consider it where grounded"
            )
    if not proposals:
        proposals.append(
            "nothing clears the bar this week; more captured channels would help "
            "more than more of our own posts"
        )
    return tuple(proposals[:MAX_PROPOSALS])


def _length_band(words: float) -> str:
    if words <= 4:
        return "length_short"
    return "length_medium" if words <= 8 else "length_long"


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


__all__ = [
    "DIGEST_PERIOD_DAYS",
    "DigestReport",
    "DigestSection",
    "build_digest",
]
