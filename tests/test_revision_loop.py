"""Reject-with-reason revision loop.

A rejection used to be the end of a run. It now carries a reason the pipeline
can act on, so these tests pin the parts that decide whether a video comes back:
what the run records about a revision in progress, and whether an unchanged
revision can reach the reviewer at all.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

import approval_worker
from config import Settings
from graph import (
    _approval_response_reason,
    _route_after_approval,
    _route_after_revision,
    revision_node,
)
from models import (
    ApprovalDecision,
    CreativeBrief,
    PipelineStage,
    PipelineState,
    Platform,
    SourceVideoAsset,
    VideoEditClip,
    revision_fingerprint,
)
from services.reviewer_feedback import FeedbackCategory, TelegramReviewOutcome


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


def test_fingerprint_changes_only_when_reviewed_content_changes() -> None:
    """Every part the reviewer sees has to move the digest."""

    brief = {"hook_text": "Alcaraz return winner", "clips": [{"start_time": 0, "end_time": 30}]}
    metadata = {"title": "Alcaraz return winner"}

    baseline = revision_fingerprint(
        brief=brief, metadata=metadata, content_sha256="a" * 64
    )

    assert baseline == revision_fingerprint(
        brief=brief, metadata=metadata, content_sha256="a" * 64
    )
    assert baseline != revision_fingerprint(
        brief=brief, metadata={"title": "Different"}, content_sha256="a" * 64
    )
    assert baseline != revision_fingerprint(
        brief=brief, metadata=metadata, content_sha256="b" * 64
    )
    assert baseline != revision_fingerprint(
        brief={"hook_text": "Something else", "clips": []},
        metadata=metadata,
        content_sha256="a" * 64,
    )


def test_fingerprint_ignores_key_order() -> None:
    """Serialisation order is not a change; treating it as one hides no-ops."""

    first = revision_fingerprint(brief={"a": 1, "b": 2}, metadata=None, content_sha256="")
    second = revision_fingerprint(brief={"b": 2, "a": 1}, metadata=None, content_sha256="")

    assert first == second


def _brief() -> CreativeBrief:
    """A 45s edit: at the ceiling, so a trim has room to work."""

    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_e",
        video_url="https://cdn.example.com/source.mp4",
        view_count=1,
        comment_count=1,
        save_count=1,
        audio_id="sound-1",
        raw_transcript="Alcaraz rips a return winner.",
    )
    return CreativeBrief(
        source=source,
        hook_text="Alcaraz return winner",
        clips=[
            VideoEditClip(start_time=0, end_time=20),
            VideoEditClip(start_time=30, end_time=55),
        ],
        fact_checks=[],
    )


@pytest.fixture
def rejected_state() -> PipelineState:
    return _state(
        approval_status=ApprovalDecision.REJECTED,
        current_stage=PipelineStage.REJECTED,
        active_brief=_brief(),
        revision_reason=FeedbackCategory.TOO_LONG.value,
        revision_round=0,
    )


def test_a_reasoned_rejection_routes_into_revision(rejected_state) -> None:
    assert _route_after_approval(rejected_state) == "revision"


def test_a_reasonless_rejection_still_ends_the_run(rejected_state) -> None:
    """Nothing to act on means nothing to spend a render on."""

    state = rejected_state.model_copy(update={"revision_reason": None})

    assert _route_after_approval(state) == "end"


def test_the_last_round_ends_instead_of_revising(rejected_state) -> None:
    state = rejected_state.model_copy(update={"revision_round": 2})

    assert _route_after_approval(state) == "end"


def test_an_approval_still_goes_straight_to_publish(rejected_state) -> None:
    state = rejected_state.model_copy(
        update={"approval_status": ApprovalDecision.APPROVED}
    )

    assert _route_after_approval(state) == "publish"


@pytest.mark.asyncio
async def test_too_long_reaches_render_with_a_shorter_brief(rejected_state) -> None:
    update = await revision_node(rejected_state)

    assert update["current_stage"] == PipelineStage.REVISING.value
    assert update["revision_round"] == 1
    assert "active_brief" in update

    # Validate rather than model_copy: the graph merges node updates back
    # through the schema, so the edited brief arrives as a CreativeBrief.
    revised = PipelineState.model_validate(
        {**rejected_state.model_dump(mode="json"), **update}
    )
    assert _route_after_revision(revised) == "render"
    assert sum(clip.duration_seconds for clip in revised.active_brief.clips) < 45.0


@pytest.mark.asyncio
async def test_bad_metadata_reaches_optimize_without_a_new_render(
    rejected_state,
) -> None:
    """The cheap case: regenerate text against the render that already exists."""

    state = rejected_state.model_copy(
        update={"revision_reason": FeedbackCategory.BAD_METADATA.value}
    )

    update = await revision_node(state)

    assert _route_after_revision(state.model_copy(update=update)) == "optimize"
    assert "active_brief" not in update


@pytest.mark.asyncio
async def test_a_reason_with_no_repair_routes_nowhere(rejected_state) -> None:
    state = rejected_state.model_copy(
        update={"revision_reason": FeedbackCategory.WEAK_MOMENT.value}
    )

    update = await revision_node(state)

    assert _route_after_revision(state.model_copy(update=update)) == "end"


@pytest.mark.asyncio
async def test_an_unknown_reason_is_refused_rather_than_guessed(
    rejected_state,
) -> None:
    """The reason crosses a checkpoint as a string; it is not trusted on arrival."""

    state = rejected_state.model_copy(update={"revision_reason": "not_a_category"})

    with pytest.raises(ValueError):
        await revision_node(state)


def test_a_known_reason_survives_the_resume_payload() -> None:
    assert (
        _approval_response_reason({"reason": FeedbackCategory.TOO_LONG.value})
        == FeedbackCategory.TOO_LONG.value
    )


def test_an_absent_reason_is_not_an_error() -> None:
    """Approvals carry no reason, and neither does a reject with nothing to say."""

    assert _approval_response_reason({}) is None
    assert _approval_response_reason({"reason": None}) is None


@pytest.mark.parametrize("value", ["not_a_category", "", 7, ["too_long"]])
def test_an_unrecognised_reason_is_refused_at_the_boundary(value) -> None:
    """The payload crosses a process boundary, so it is checked on arrival."""

    with pytest.raises(ValueError):
        _approval_response_reason({"reason": value})


# --- worker loop -----------------------------------------------------------


def _interrupt(*, sha: str, brief: dict | None = None) -> dict:
    return {
        "output_path": "/tmp/render.mp4",
        "render_id": "render-1",
        "content_sha256": sha,
        "approval_sha256": "b" * 64,
        "source_platform": "youtube_shorts",
        "destination_platform": "tiktok",
        "source_key": "youtube_shorts:vid-1",
        "brief_summary": "a summary",
        "brief": brief if brief is not None else {"hook_text": "one"},
        "metadata": {"title": "one"},
    }


def _install_worker(monkeypatch, tmp_path, *, interrupts, reviews, max_rounds=2):
    """Drive approval_worker.main() over a scripted sequence of reviews."""

    from services.telegram import TelegramReviewSession

    settings = Settings(
        mock_mode=True, revision_max_rounds=max_rounds, _env_file=None
    )
    settings_fn = lambda: settings  # noqa: E731 - matches the module's own fake
    settings_fn.cache_clear = lambda: None

    sent: list[int] = []
    statuses: list[str] = []
    pending = list(interrupts)
    queued_reviews = list(reviews)

    @asynccontextmanager
    async def fake_context(*_args, **_kwargs):
        yield object()

    class FakeApp:
        async def ainvoke(self, _command, config=None):
            del config
            return {"current_stage": "rejected"}

    class FakeApproval:
        def __init__(self, *, settings) -> None:
            del settings

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def send_for_publish_review(self, **kwargs):
            sent.append(kwargs.get("rounds_remaining"))
            return TelegramReviewSession(
                outcome=queued_reviews.pop(0), details_message_id=None
            )

    async def pending_payload(_app, _config):
        if not pending:
            raise approval_worker.NoPendingApprovalError("done")
        return pending.pop(0)

    async def status(_settings, *args):
        # _send_status_update takes (settings, message); _edit_review_status
        # takes (settings, message_id, message). The message is always last.
        statuses.append(args[-1])
        return True

    class FakeAudit:
        def __init__(self, **_kwargs) -> None:
            pass

        def record_event(self, **_kwargs) -> None:
            return None

    monkeypatch.setattr(
        approval_worker,
        "parse_args",
        lambda: SimpleNamespace(
            thread_id="thread-1",
            checkpoint_db=str(tmp_path / "cp.sqlite"),
            runs_dir=str(tmp_path / "runs"),
            if_pending=False,
            resume_queued=False,
        ),
    )
    monkeypatch.setattr(approval_worker, "get_settings", settings_fn)
    monkeypatch.setattr(approval_worker, "_bootstrap_oauth_token_store", lambda: None)
    monkeypatch.setattr(approval_worker, "_set_run_artifact_environment", lambda _p: None)
    monkeypatch.setattr(approval_worker, "_approval_thread_lock", fake_context)
    monkeypatch.setattr(approval_worker, "_sqlite_checkpointer", fake_context)
    monkeypatch.setattr(approval_worker, "build_graph", lambda **_k: FakeApp())
    monkeypatch.setattr(approval_worker, "_pending_interrupt_payload", pending_payload)
    monkeypatch.setattr(approval_worker, "HumanApprovalService", FakeApproval)
    monkeypatch.setattr(approval_worker, "AuditService", FakeAudit)
    monkeypatch.setattr(approval_worker, "_record_review_feedback", lambda **_k: 1)
    monkeypatch.setattr(approval_worker, "_send_status_update", status)
    monkeypatch.setattr(approval_worker, "_edit_review_status", status)
    return sent, statuses


@pytest.mark.asyncio
async def test_a_revision_is_reviewed_again_in_the_same_run(
    tmp_path, monkeypatch
) -> None:
    """The whole point: the reviewer sees the repair, not just a saved note."""

    sent, _statuses = _install_worker(
        monkeypatch,
        tmp_path,
        interrupts=[
            _interrupt(sha="a" * 64, brief={"hook_text": "one"}),
            _interrupt(sha="c" * 64, brief={"hook_text": "two"}),
        ],
        reviews=[
            TelegramReviewOutcome(approved=False, reason=FeedbackCategory.TOO_LONG),
            TelegramReviewOutcome(approved=True),
        ],
    )

    exit_code = await approval_worker.main()

    assert exit_code == 0
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_an_unchanged_revision_is_never_sent_back(tmp_path, monkeypatch) -> None:
    """A round must not cost a render and a look to deliver the same video."""

    identical = _interrupt(sha="a" * 64, brief={"hook_text": "one"})
    sent, statuses = _install_worker(
        monkeypatch,
        tmp_path,
        interrupts=[identical, dict(identical)],
        reviews=[
            TelegramReviewOutcome(approved=False, reason=FeedbackCategory.TOO_LONG),
        ],
    )

    exit_code = await approval_worker.main()

    assert exit_code == 0
    assert len(sent) == 1
    assert any("could not be applied" in message for message in statuses)


@pytest.mark.asyncio
async def test_the_rounds_offered_shrink_towards_the_cap(
    tmp_path, monkeypatch
) -> None:
    """The reviewer stops being asked why once nothing can act on the answer."""

    sent, _statuses = _install_worker(
        monkeypatch,
        tmp_path,
        max_rounds=2,
        interrupts=[
            _interrupt(sha="a" * 64, brief={"hook_text": "one"}),
            _interrupt(sha="c" * 64, brief={"hook_text": "two"}),
            _interrupt(sha="d" * 64, brief={"hook_text": "three"}),
        ],
        reviews=[
            TelegramReviewOutcome(approved=False, reason=FeedbackCategory.TOO_LONG),
            TelegramReviewOutcome(approved=False, reason=FeedbackCategory.TOO_LONG),
            TelegramReviewOutcome(approved=False),
        ],
    )

    await approval_worker.main()

    assert sent == [2, 1, 0]
