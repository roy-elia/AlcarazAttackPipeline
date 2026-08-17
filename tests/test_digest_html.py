"""The attached report is one self-contained, escaped document."""

from __future__ import annotations

from datetime import date, datetime, timezone

from services.competitor_intelligence import PatternScore
from services.digest_analysis import Finding
from services.digest_html import render_html
from services.digest_report import DeepReport, VideoReview

NOW = datetime(2026, 8, 18, 9, 0, tzinfo=timezone.utc)


def _report(**overrides) -> DeepReport:
    base = dict(
        period_start=date(2026, 8, 11),
        period_end=date(2026, 8, 18),
        generated_at=NOW,
        baseline_posts=5,
        method_notes=("Trends compare recent uploads against older ones.",),
    )
    base.update(overrides)
    return DeepReport(**base)


def test_the_report_makes_no_external_request() -> None:
    """It has to open offline, and must not phone anywhere when it does."""

    html = render_html(_report())

    assert "http://" not in html
    assert "https://" not in html
    assert "<script" not in html.lower()


def test_competitor_text_is_escaped_not_trusted() -> None:
    """Titles are third-party scrape output going into a document you open."""

    hostile = PatternScore(
        kind="title",
        pattern="<script>alert(1)</script>",
        samples=5,
        channels=2,
        median_outperformance=2.0,
    )

    html = render_html(_report(patterns=(hostile,)))

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_a_thin_finding_is_marked_as_such() -> None:
    thin = Finding(
        lever="hook",
        headline="This hook sits with below-median retention",
        evidence="held 30% against your median 60%",
        action="Try a sharper opening",
        samples=2,
        thin=True,
    )

    html = render_html(_report(actions=(thin,)))

    assert "thin evidence" in html.lower()


def test_every_video_review_reaches_the_document() -> None:
    review = VideoReview(
        video_id="vid1",
        title="Alcaraz breaks serve",
        views=6056,
        retention=76.0,
        retention_delta=15.0,
        duration_seconds=30.0,
        hook_text="Alcaraz breaks serve",
        origin_account="example_creator_b_0",
    )

    html = render_html(_report(videos=(review,)))

    assert "Alcaraz breaks serve" in html
    assert "6,056" in html


def test_this_weeks_gaps_are_stated_and_not_buried_with_the_method_notes() -> None:
    """The line that varies must not sit inside three that never do."""

    html = render_html(_report(gaps=("Nothing cleared the evidence bar this week.",)))

    assert "Nothing cleared the evidence bar this week." in html
    gaps_at = html.index("Nothing cleared the evidence bar")
    notes_at = html.index("Trends compare recent uploads")
    assert gaps_at < notes_at
