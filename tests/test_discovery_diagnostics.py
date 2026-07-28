"""Tests for secret-free discovery failure diagnostics."""

from __future__ import annotations

from services.discovery_diagnostics import classify_discovery_failure_logs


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
