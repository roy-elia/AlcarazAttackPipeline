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
        retry_publish._verify_ledger_record(
            _record(status="in_progress"), _state()
        )


def test_retry_allows_a_render_the_ledger_never_claimed() -> None:
    """No row means the upload never started, so this is a first attempt.

    The claim is written before the provider is called, so a render with no row
    cannot have reached TikTok or YouTube. A publish refused at the claim - by
    the gate a stale row was holding - leaves exactly this state, and refusing
    it here stranded an approved render behind a full re-render and re-review.

    The operator still passes --confirm-not-published, and main() separately
    refuses if the source already carries a publication or a draft.
    """

    retry_publish._verify_ledger_record(None, _state())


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


def test_retry_refuses_a_source_that_already_has_a_post_or_draft() -> None:
    """A spent source is the one case where 'no row' must not mean 'never sent'.

    A purged or rotated ledger can lose the row that described a real
    publication. The source key surviving as a success or a draft is the
    evidence that catches it before a duplicate goes out.
    """

    with pytest.raises(RuntimeError, match="already"):
        retry_publish._verify_source_unspent(
            {"tiktok:source-123"}, "tiktok:source-123"
        )

    retry_publish._verify_source_unspent({"tiktok:other"}, "tiktok:source-123")
