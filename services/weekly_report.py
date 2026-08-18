"""Aggregate one week of pipeline outcomes into a reportable summary.

Reads the two stores that already hold the answer rather than introducing a
third: the Telegram review registry knows what happened to each reviewed render,
and the publish ledger knows why the failures failed.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Sequence

from models import Platform
from services.publish_ledger import PublishLedger
from services.reviewer_feedback import sanitize_feedback_text
from services.telegram_format import WeeklySummary
from services.telegram_review_registry import TelegramReviewRegistry


MAX_REASON_LENGTH = 120


def weekly_window(now: datetime) -> tuple[date, date]:
    """Return the seven whole days ending yesterday, as inclusive UTC dates.

    Today is excluded because a partial day makes two runs of the same report
    disagree. Run on a Monday this is exactly the Monday-to-Sunday week that
    just ended; run on demand midweek it is still the last seven full days,
    which is what somebody typing /report wants to know.
    """

    if now.tzinfo is None:
        raise ValueError("the weekly window requires a timezone-aware instant")
    end = now.astimezone(timezone.utc).date() - timedelta(days=1)
    return end - timedelta(days=6), end


def build_weekly_summary(
    *,
    registry: TelegramReviewRegistry,
    ledger: PublishLedger,
    destination_platform: Platform | Sequence[Platform],
    now: datetime | None = None,
) -> WeeklySummary:
    """Count the week's review outcomes and explain its failures.

    Takes one destination or several. Asking about one at a time is how a TikTok
    refusal that stopped that whole route stayed invisible in a report that only
    ever asked about YouTube.
    """

    instant = now or datetime.now(timezone.utc)
    start, end = weekly_window(instant)
    since = datetime.combine(start, time.min, tzinfo=timezone.utc)
    until = datetime.combine(end + timedelta(days=1), time.min, tzinfo=timezone.utc)

    destinations = (
        (destination_platform,)
        if isinstance(destination_platform, Platform)
        else tuple(destination_platform)
    )
    counts = registry.status_counts(since=since, until=until)
    reasons = tuple(
        pair
        for destination in destinations
        for pair in ledger.failure_reasons(
            destination_platform=destination,
            since=since,
            until=until,
        )
    )

    return WeeklySummary(
        period_start=start,
        period_end=end,
        total=sum(counts.values()),
        successful=counts.get("published", 0),
        drafted=counts.get("drafted", 0),
        rejected=counts.get("rejected", 0),
        failed=counts.get("failed", 0),
        failure_reasons=_readable_reasons(reasons),
    )


def _readable_reasons(
    reasons: tuple[tuple[str, int], ...],
) -> tuple[tuple[str, int], ...]:
    """Redact and normalize provider text, then regroup what collapses together.

    Regrouping has to happen after redaction: two errors differing only by the
    token they quoted are the same failure to a reader, and the ledger grouped
    them apart.
    """

    collapsed: Counter[str] = Counter()
    for message, count in reasons:
        readable = sanitize_feedback_text(message, max_length=MAX_REASON_LENGTH)
        if readable:
            collapsed[readable] += count
    return tuple(
        sorted(collapsed.items(), key=lambda item: (-item[1], item[0]))
    )
