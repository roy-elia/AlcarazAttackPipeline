"""Reject-with-reason revision loop.

A rejection used to be the end of a run. It now carries a reason the pipeline
can act on, so these tests pin the parts that decide whether a video comes back:
what the run records about a revision in progress, and whether an unchanged
revision can reach the reviewer at all.
"""

from __future__ import annotations

from config import Settings
from models import PipelineStage, PipelineState, Platform


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def _state(**overrides) -> PipelineState:
    return PipelineState(
        destination_platform=Platform.TIKTOK,
        target_accounts=[],
        **overrides,
    )


def test_revision_rounds_default_to_two_and_zero_disables() -> None:
    """Zero is the kill switch: it restores plain terminal rejection."""

    assert _settings().revision_max_rounds == 2
    assert _settings(revision_max_rounds=0).revision_max_rounds == 0


def test_pipeline_state_carries_revision_progress() -> None:
    state = _state()

    assert state.revision_round == 0
    assert state.revision_reason is None
    assert state.revision_feedback is None
    assert state.revision_route is None
    assert state.revision_summary is None
    assert state.excluded_source_keys == []
    assert state.revision_fingerprint is None
    assert PipelineStage.REVISING.value == "revising"
