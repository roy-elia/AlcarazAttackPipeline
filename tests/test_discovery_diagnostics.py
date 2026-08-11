"""Tests for secret-free discovery failure diagnostics."""

from __future__ import annotations

from services.discovery_diagnostics import (
    classify_discovery_failure_logs,
    count_discovery_failure_reasons,
)


def test_classifier_returns_only_fixed_codes_without_private_source_details() -> None:
    logs = [
        "Filtered 7 candidates below 50,000 views.",
        "Filtered 1 sources already published or queued for youtube_shorts.",
        "Rejected source 7663519571013340429: local vision did not confirm one "
        "coherent moment in the high-edit source.",
        "Scout found no source videos that met the quality gates.",
    ]

    reasons = classify_discovery_failure_logs(logs)

    assert reasons == (
        "view_floor",
        "already_used",
        "high_edit_incoherent",
    )
    assert "7663519571013340429" not in repr(reasons)


def test_classifier_uses_generic_fallback_for_unrecognized_exhaustion() -> None:
    assert classify_discovery_failure_logs(
        ["Scout found no source videos that met the quality gates."]
    ) == ("quality_gate_exhausted",)


def test_a_line_that_rejected_nothing_is_not_a_rejection() -> None:
    """Codes came from substring-matching the whole run log, so ordinary
    progress lines registered as gates. Every barren run in the ledger recorded
    the same three codes, which read like a ranking and was really a list of
    phrases that happened to appear. A gate must have dropped something.
    """

    logs = [
        "Scout evaluated example_creator_i: 8 videos, top clip has 412000 views.",
        "Source duration 42.0s is within limits.",
        "Selected candidate from the approved reuse-rights account list.",
        "Local media quality threshold is 55.",
    ]

    assert classify_discovery_failure_logs(logs) == ()


def test_reasons_carry_how_many_candidates_each_gate_dropped() -> None:
    """Gates legitimately fire together, so presence cannot rank them.

    Counting is what names the binding one: here the rights boundary removed
    one candidate and the view floor removed nine, and only the count says so.
    """

    logs = [
        "Filtered 1 sources outside the approved reuse-rights account list.",
        "Filtered 9 candidates below 15,000 views.",
        "Filtered 2 candidates outside 30-90s source duration.",
        "Scout found no source videos that met the quality gates.",
    ]

    assert count_discovery_failure_reasons(logs) == (
        ("view_floor", 9),
        ("technical_quality", 2),
        ("rights_excluded", 1),
    )


def test_an_uncounted_failure_still_registers_once() -> None:
    """A provider outage rejects no candidate and still has to be visible."""

    assert count_discovery_failure_reasons(
        ["Scout discovery failed with HTTPStatusError."]
    ) == (("provider_unavailable", 1),)


def test_the_view_floor_needs_a_view_count_not_the_word_views() -> None:
    """"views." as a bare substring matched any line ending in a view count,
    which is why the floor looked like the binding gate on every single run.
    """

    assert classify_discovery_failure_logs(
        ["Filtered 3 candidates below the local media quality threshold."]
    ) == ("technical_quality",)
    assert classify_discovery_failure_logs(
        ["Filtered 3 candidates below 15,000 views."]
    ) == ("view_floor",)
