"""Preconditions guarding the explicit publication retry command."""

from __future__ import annotations

import pytest

from graph import _approval_payload_sha256
from models import PipelineState, Platform, RenderProvider, RenderedAsset

import retry_publish


def _state() -> PipelineState:
    return PipelineState(
        target_accounts=["@tennis"],
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        render_output=RenderedAsset(
            provider=RenderProvider.REMOTION,
            render_id="render-one",
            output_path="/tmp/render-one.mp4",
            content_sha256="a" * 64,
        ),
    )


def _record(**overrides) -> dict:
    record = {
        "status": "needs_reconciliation",
        "content_sha256": "a" * 64,
        "approval_sha256": None,
    }
    record.update(overrides)
    return record


def test_retry_requires_a_reconciliation_record() -> None:
    with pytest.raises(RuntimeError, match="needs_reconciliation"):
        retry_publish._verify_ledger_record(None, _state())

    with pytest.raises(RuntimeError, match="needs_reconciliation"):
        retry_publish._verify_ledger_record(
            _record(status="in_progress"), _state()
        )


def test_retry_requires_the_checkpointed_render_digest() -> None:
    with pytest.raises(RuntimeError, match="ledger digest"):
        retry_publish._verify_ledger_record(
            _record(content_sha256="b" * 64), _state()
        )


def test_retry_refuses_publish_options_changed_since_approval() -> None:
    state = _state()

    with pytest.raises(RuntimeError, match="re-run the review"):
        retry_publish._verify_ledger_record(
            _record(approval_sha256="b" * 64), state
        )

    # The digest recorded with the claim still matching means nothing drifted.
    retry_publish._verify_ledger_record(
        _record(approval_sha256=_approval_payload_sha256(state)), state
    )
    # A row claimed before the digest was recorded stays retryable.
    retry_publish._verify_ledger_record(_record(), state)
