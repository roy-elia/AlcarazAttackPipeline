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
    #: The same message with no markup, for resending if Telegram rejects the
    #: entities. Built alongside the HTML rather than parsed back out of it.
    plain: str = ""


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


def short_render_id(render_id: str) -> str:
    """The six-character handle an operator reads off a message and types back.

    Render ids look like ``remotion-a1b2c3d4e5f6``; the discriminating part is
    the suffix, so a leading slice of the whole id would name every render.
    """

    tail = render_id.rsplit("-", 1)[-1] or render_id
    return tail[:6].casefold()


def render_text(text: str) -> RenderedMessage:
    """Wrap ready-made prose as a message, escaped rather than trusted."""

    plain = _clean(text) if "\n" not in text else text.strip()
    return RenderedMessage(
        text=_safe_slice(escape_html(plain), TELEGRAM_MESSAGE_LIMIT),
        visible_length=len(plain),
        exceeds_target=len(plain) > NOTIFICATION_TARGET_LENGTH,
        plain=plain[:TELEGRAM_MESSAGE_LIMIT],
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


#: The kinds the existing notify(kind, message) producers already emit. Anything
#: absent here still alerts; it just gets the neutral treatment, so a new
#: producer never has to register before it can page the operator.
_KIND_EVENTS: dict[str, tuple[Severity, str]] = {
    "error": (Severity.FAILURE, "Pipeline error"),
    "budget_exhausted": (Severity.WARNING, "Budget reached"),
    "frequency_capped": (Severity.INFO, "Frequency cap"),
    "posting_window_closed": (Severity.INFO, "Outside posting window"),
    "cadence_met": (Severity.INFO, "Cadence met"),
    "no_suitable_video": (Severity.INFO, "No candidate"),
    "info": (Severity.INFO, "Pipeline"),
}


def event_from_kind(kind: str, message: str) -> NotificationEvent:
    """Adapt the legacy ``notify(kind, message)`` contract onto a typed event.

    Producers that only have prose keep working and still read better; the ones
    that actually hold a video id are upgraded to build events directly.
    """

    severity, title = _KIND_EVENTS.get(
        kind.casefold(),
        (Severity.INFO, kind.replace("_", " ").strip().capitalize() or "Pipeline"),
    )
    return NotificationEvent(title=title, severity=severity, reason=message)


def render_weekly_report(summary: WeeklySummary) -> RenderedMessage:
    """Render a week of outcomes, explaining the failures rather than counting them.

    Exempt from the single-notification length target: an alert has to be read at
    a glance, a report is something the operator sits down with.
    """

    period = f"{summary.period_start.isoformat()} → {summary.period_end.isoformat()}"
    html_lines = [f"📊 <b>Weekly report</b> {period}"]
    plain_lines = [f"📊 Weekly report {period}"]

    if summary.total <= 0:
        body = ["Nothing processed"]
    else:
        body = [
            f"Processed: {summary.total}",
            f"✅ Published: {summary.successful}",
        ]
        if summary.rejected > 0:
            body.append(f"🚫 Rejected: {summary.rejected}")
        body.append(f"❌ Failed: {summary.failed}")

    html_lines.extend(body)
    plain_lines.extend(body)
    for name, count in _ordered_reasons(summary.failure_reasons):
        html_lines.append(f"{_BULLET}{escape_html(name)}: {count}")
        plain_lines.append(f"{_BULLET}{name}: {count}")
    remaining = len(summary.failure_reasons) - MAX_REPORTED_FAILURE_REASONS
    if summary.total > 0 and remaining > 0:
        html_lines.append(f"+{remaining} more")
        plain_lines.append(f"+{remaining} more")

    plain = "\n".join(plain_lines)
    return RenderedMessage(
        text=_safe_slice("\n".join(html_lines), TELEGRAM_MESSAGE_LIMIT),
        visible_length=len(plain),
        exceeds_target=False,
        truncated=False,
        plain=plain,
    )


def _ordered_reasons(
    reasons: tuple[tuple[str, int], ...],
) -> list[tuple[str, int]]:
    """The worst offenders first, capped so the report stays readable.

    Count descending, then name ascending: two runs over the same week must
    produce the same message.
    """

    ordered = sorted(reasons, key=lambda item: (-item[1], item[0]))
    return ordered[:MAX_REPORTED_FAILURE_REASONS]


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
        # "Reason:" only earns its place where the text really is a cause. On a
        # success it would read as if the published link were an excuse.
        labeled = event.severity in (Severity.FAILURE, Severity.WARNING)
        prefix = f"<b>{_LABEL_REASON}</b> " if labeled else ""
        plain_prefix = f"{_LABEL_REASON} " if labeled else ""
        spent = sum(len(line) + 1 for line in html_lines) + len(prefix)
        if footer_html:
            spent += len(footer_html) + 1
        escaped, kept, truncated = _escape_within(
            reason,
            max(TELEGRAM_MESSAGE_LIMIT - spent - len(_ELLIPSIS), 0),
        )
        suffix = _ELLIPSIS if truncated else ""
        html_lines.append(f"{prefix}{escaped}{suffix}")
        plain_lines.append(f"{plain_prefix}{kept}{suffix}")

    if footer_html:
        html_lines.append(footer_html)
        plain_lines.append(footer)

    plain = "\n".join(plain_lines)
    return RenderedMessage(
        text=_safe_slice("\n".join(html_lines), TELEGRAM_MESSAGE_LIMIT),
        visible_length=len(plain),
        exceeds_target=len(plain) > NOTIFICATION_TARGET_LENGTH,
        truncated=truncated,
        plain=plain,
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
