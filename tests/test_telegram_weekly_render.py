"""Tests for the weekly report's Telegram rendering."""

from __future__ import annotations

from datetime import date

from services.telegram_format import (
    MAX_REPORTED_FAILURE_REASONS,
    WeeklySummary,
    render_weekly_report,
)


def _summary(**overrides: object) -> WeeklySummary:
    params: dict[str, object] = {
        "period_start": date(2026, 8, 5),
        "period_end": date(2026, 8, 11),
        "total": 150,
        "successful": 120,
        "failed": 30,
        "failure_reasons": (("YouTube quota exceeded", 18), ("Render timeout", 12)),
    }
    params.update(overrides)
    return WeeklySummary(**params)


def test_report_states_the_period_and_the_three_headline_counts() -> None:
    rendered = render_weekly_report(_summary())

    assert "2026-08-05" in rendered.text
    assert "2026-08-11" in rendered.text
    assert "150" in rendered.text
    assert "120" in rendered.text
    assert "30" in rendered.text


def test_failure_reasons_are_listed_worst_first() -> None:
    """The point of the breakdown is knowing what to fix first."""

    rendered = render_weekly_report(
        _summary(
            failure_reasons=(("Render timeout", 12), ("YouTube quota exceeded", 18)),
        )
    )

    quota = rendered.text.index("YouTube quota exceeded")
    timeout = rendered.text.index("Render timeout")
    assert quota < timeout


def test_ties_break_alphabetically_so_the_report_is_stable() -> None:
    """Two runs over the same week must not produce two different messages."""

    reasons = (("beta", 5), ("alpha", 5))

    first = render_weekly_report(_summary(failure_reasons=reasons))
    second = render_weekly_report(_summary(failure_reasons=tuple(reversed(reasons))))

    assert first.text == second.text
    assert first.text.index("alpha") < first.text.index("beta")


def test_a_clean_week_reports_zero_failures_without_a_breakdown() -> None:
    rendered = render_weekly_report(
        _summary(total=40, successful=40, failed=0, failure_reasons=())
    )

    assert "40" in rendered.text
    assert " · " not in rendered.text


def test_an_empty_week_says_nothing_was_processed() -> None:
    """Silence and zero look the same otherwise, and they mean different things."""

    rendered = render_weekly_report(
        _summary(total=0, successful=0, failed=0, failure_reasons=())
    )

    assert "Nothing processed" in rendered.text


def test_a_long_tail_of_reasons_is_capped_and_the_remainder_counted() -> None:
    """A wall of twenty one-off reasons is not a report anybody reads."""

    reasons = tuple((f"reason {index}", 20 - index) for index in range(12))

    rendered = render_weekly_report(_summary(failure_reasons=reasons))

    assert rendered.text.count(" · ") == MAX_REPORTED_FAILURE_REASONS
    assert f"+{12 - MAX_REPORTED_FAILURE_REASONS} more" in rendered.text


def test_a_hostile_failure_reason_cannot_inject_markup() -> None:
    rendered = render_weekly_report(
        _summary(failure_reasons=(("<b>oops</b>", 3),)),
    )

    assert "<b>oops</b>" not in rendered.text
    assert "&lt;b&gt;oops&lt;/b&gt;" in rendered.text


def test_the_report_is_exempt_from_the_single_notification_budget() -> None:
    """The 200-character target is for alerts; a report is meant to be read."""

    reasons = tuple((f"a long failure reason number {i}", 3) for i in range(5))

    rendered = render_weekly_report(_summary(failure_reasons=reasons))

    assert rendered.exceeds_target is False


def test_rejections_are_reported_apart_from_failures() -> None:
    """A reviewer saying no is a decision; folding it into failures misreads the week."""

    rendered = render_weekly_report(
        _summary(total=150, successful=110, rejected=10, failed=30)
    )

    assert "Rejected: 10" in rendered.text
    assert "Failed: 30" in rendered.text


def test_a_week_with_no_rejections_does_not_mention_them() -> None:
    rendered = render_weekly_report(_summary(rejected=0))

    assert "Rejected" not in rendered.text
