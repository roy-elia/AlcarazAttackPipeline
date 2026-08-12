"""Compact, escape-safe rendering for Telegram operator messages.

HTML is the wire format rather than MarkdownV2. MarkdownV2 reserves eighteen
characters, and exception text, exit codes and file paths contain most of them;
one missed escape is a 400 from Telegram and a silently dropped alert. HTML
needs exactly three characters escaped, which is small enough to get right.

Every renderer here is pure. Callers localize timestamps before passing them in
so this module never depends on settings or a clock.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum


NOTIFICATION_TARGET_LENGTH = 200
TELEGRAM_MESSAGE_LIMIT = 4096
MAX_REPORTED_FAILURE_REASONS = 5
MISSING_REASON = "[MISSING: reason]"
_ELLIPSIS = "…"
_BULLET = " · "

_LABEL_VIDEO = "Video:"
_LABEL_REASON = "Reason:"
_SEPARATOR = " · "


class Severity(str, Enum):
    """How loud a notification should look on a phone."""

    SUCCESS = "success"
    FAILURE = "failure"
    WARNING = "warning"
    INFO = "info"


_SEVERITY_ICONS = {
    Severity.SUCCESS: "✅",
    Severity.FAILURE: "❌",
    Severity.WARNING: "⚠️",
    Severity.INFO: "ℹ️",
}


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    """One thing that happened, in fields rather than prose."""

    title: str
    severity: Severity
    reason: str | None = None
    video_id: str | None = None
    video_title: str | None = None
    occurred_at: datetime | None = None
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class RenderedMessage:
    """A message plus what it cost, so the caller can notice a blown budget.

    ``exceeds_target`` means longer than we wanted. ``truncated`` means content
    was actually lost to Telegram's hard ceiling; a caller that wants the whole
    reason in a log needs to tell those two apart.
    """

    text: str
    visible_length: int
    exceeds_target: bool
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class WeeklySummary:
    """One week of pipeline outcomes, already counted."""

    period_start: date
    period_end: date
    total: int
    successful: int
    failed: int
    failure_reasons: tuple[tuple[str, int], ...] = field(default=())
    # A rejection is a decision the reviewer made, not something that broke, so
    # it is counted apart from failures rather than folded into them.
    rejected: int = 0


def escape_html(text: str) -> str:
    """Neutralize the only three characters Telegram's HTML parser reacts to."""

    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def render_event(event: NotificationEvent) -> RenderedMessage:
    """Render an event, shedding optional context before it overruns the target.

    Required content is never cut: a failure keeps its whole reason even when
    that blows the length budget, because a halved stack trace is what makes an
    alert useless. The overrun is reported instead of hidden.
    """

    for drop_hint, drop_title, drop_time in (
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (True, True, True),
    ):
        rendered = _render(
            event,
            include_hint=not drop_hint,
            include_title=not drop_title,
            include_time=not drop_time,
        )
        if not rendered.exceeds_target:
            return rendered
    return rendered


def render_weekly_report(summary: WeeklySummary) -> RenderedMessage:
    """Render a week of outcomes, explaining the failures rather than counting them.

    Exempt from the single-notification length target: an alert has to be read at
    a glance, a report is something the operator sits down with.
    """

    lines = [
        f"📊 <b>Weekly report</b> {summary.period_start.isoformat()}"
        f" → {summary.period_end.isoformat()}"
    ]

    if summary.total <= 0:
        lines.append("Nothing processed")
    else:
        lines.append(f"Processed: {summary.total}")
        lines.append(f"✅ Published: {summary.successful}")
        if summary.rejected > 0:
            lines.append(f"🚫 Rejected: {summary.rejected}")
        lines.append(f"❌ Failed: {summary.failed}")
        lines.extend(_failure_breakdown(summary.failure_reasons))

    text = _safe_slice("\n".join(lines), TELEGRAM_MESSAGE_LIMIT)
    return RenderedMessage(
        text=text,
        visible_length=len(text),
        exceeds_target=False,
        truncated=False,
    )


def _failure_breakdown(reasons: tuple[tuple[str, int], ...]) -> list[str]:
    """List the worst offenders, capped, with the tail counted rather than dumped."""

    # Count descending, then name ascending: two runs over the same week must
    # produce the same message.
    ordered = sorted(reasons, key=lambda item: (-item[1], item[0]))
    lines = [
        f"{_BULLET}{escape_html(name)}: {count}"
        for name, count in ordered[:MAX_REPORTED_FAILURE_REASONS]
    ]
    remaining = len(ordered) - MAX_REPORTED_FAILURE_REASONS
    if remaining > 0:
        lines.append(f"+{remaining} more")
    return lines


def _render(
    event: NotificationEvent,
    *,
    include_hint: bool,
    include_title: bool,
    include_time: bool,
) -> RenderedMessage:
    """Build one candidate message and measure what the operator actually reads."""

    html_lines: list[str] = []
    plain_lines: list[str] = []

    icon = _SEVERITY_ICONS[event.severity]
    title = _clean(event.title)
    html_lines.append(f"{icon} <b>{escape_html(title)}</b>")
    plain_lines.append(f"{icon} {title}")

    video_line = _video_line(event, include_title=include_title)
    if video_line is not None:
        html, plain = video_line
        html_lines.append(html)
        plain_lines.append(plain)

    footer = _footer(event, include_hint=include_hint, include_time=include_time)
    footer_html = escape_html(footer) if footer else ""

    truncated = False
    reason = _reason_text(event)
    if reason is not None:
        # Budget the reason against what everything else already costs, so the
        # cut lands on a whole character instead of halfway through an escaped
        # entity like "&am".
        prefix = f"<b>{_LABEL_REASON}</b> "
        spent = sum(len(line) + 1 for line in html_lines) + len(prefix)
        if footer_html:
            spent += len(footer_html) + 1
        escaped, kept, truncated = _escape_within(
            reason,
            max(TELEGRAM_MESSAGE_LIMIT - spent - len(_ELLIPSIS), 0),
        )
        suffix = _ELLIPSIS if truncated else ""
        html_lines.append(f"{prefix}{escaped}{suffix}")
        plain_lines.append(f"{_LABEL_REASON} {kept}{suffix}")

    if footer_html:
        html_lines.append(footer_html)
        plain_lines.append(footer)

    plain = "\n".join(plain_lines)
    return RenderedMessage(
        text=_safe_slice("\n".join(html_lines), TELEGRAM_MESSAGE_LIMIT),
        visible_length=len(plain),
        exceeds_target=len(plain) > NOTIFICATION_TARGET_LENGTH,
        truncated=truncated,
    )


def _video_line(
    event: NotificationEvent,
    *,
    include_title: bool,
) -> tuple[str, str] | None:
    video_id = _clean(event.video_id)
    if not video_id:
        return None
    plain = video_id
    video_title = _clean(event.video_title)
    if include_title and video_title:
        plain = f"{video_id}{_SEPARATOR}{video_title}"
    return (
        f"<b>{_LABEL_VIDEO}</b> {escape_html(plain)}",
        f"{_LABEL_VIDEO} {plain}",
    )


def _reason_text(event: NotificationEvent) -> str | None:
    reason = _clean(event.reason)
    if reason:
        return reason
    if event.severity is not Severity.FAILURE:
        return None
    # A failure that arrived without a cause must read as missing. Omitting the
    # line makes it indistinguishable from one nobody explained.
    return MISSING_REASON


def _escape_within(text: str, budget: int) -> tuple[str, str, bool]:
    """Escape as much of ``text`` as fits, never splitting an escaped entity.

    Returns the escaped form, the source characters it covers, and whether
    anything was left behind.
    """

    escaped: list[str] = []
    spent = 0
    for index, character in enumerate(text):
        piece = escape_html(character)
        if spent + len(piece) > budget:
            return "".join(escaped), text[:index], True
        escaped.append(piece)
        spent += len(piece)
    return "".join(escaped), text, False


def _safe_slice(text: str, limit: int) -> str:
    """Backstop the platform ceiling without leaving a half-written entity."""

    if len(text) <= limit:
        return text
    cut = text[:limit]
    opened = cut.rfind("&")
    if opened != -1 and ";" not in cut[opened:]:
        cut = cut[:opened]
    return cut


def _footer(
    event: NotificationEvent,
    *,
    include_hint: bool,
    include_time: bool,
) -> str:
    parts: list[str] = []
    if include_time and event.occurred_at is not None:
        parts.append(event.occurred_at.strftime("%H:%M"))
    hint = _clean(event.hint)
    if include_hint and hint:
        parts.append(hint)
    return _SEPARATOR.join(parts)


def _clean(value: str | None) -> str:
    """Collapse whitespace so a multi-line exception cannot reshape the layout."""

    if value is None:
        return ""
    return " ".join(value.split())
