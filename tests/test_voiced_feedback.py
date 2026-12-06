"""Voiced-edit feedback buttons: each maps to one fixed change in the next render."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import approval_worker
import graph as pipeline_graph
from models import (
    ApprovalDecision,
    PipelineStage,
    PipelineState,
    ScriptTone,
    VideoEditClip,
    VideoEditRole,
    VoicedAdjustments,
)
from services.brief_revision import VoicedContext, plan_revision
from services.renderer import VoicedRenderRequest
from services.reviewer_feedback import VOICED_REVIEW_REASONS, FeedbackCategory as F
from services.telegram import HumanApprovalService
from tests.test_voiceover_integration import SCRIPT, _render_service, _state, _take

SONG = "b" * 64
CTX = VoicedContext(adjustments=VoicedAdjustments(), music_sha256=SONG)


def _brief(clips: list[VideoEditClip]):
    return _state().active_brief.model_copy(update={"clips": clips})


BRIEF = _brief([VideoEditClip(start_time=5, end_time=35, overlay_text="MATCH POINT")])


# ------------------------------------------------------------- pure planning
def test_voiced_button_without_a_voiced_edit_changes_nothing() -> None:
    plan = plan_revision(BRIEF, F.VO_CAPTIONS_BIGGER, feedback=None, voiced=None)
    assert plan.route == "end" and plan.voiced_adjustments is None


@pytest.mark.parametrize(
    ("reason", "tone"),
    [(F.VO_SCRIPT_HYPE, ScriptTone.HYPE), (F.VO_SCRIPT_CONTEXT, ScriptTone.CONTEXT),
     (F.VO_SCRIPT_SHORTER, ScriptTone.SHORTER)],
)
def test_script_buttons_rewrite_and_ask_for_a_new_take(reason: F, tone: ScriptTone) -> None:
    plan = plan_revision(BRIEF, reason, feedback="ignored prose", voiced=CTX)
    assert plan.route == "render" and plan.clears_voice_take
    assert plan.voiced_adjustments.script_tone is tone
    assert plan.brief is None


def test_layout_buttons_step_and_stop_at_their_limits() -> None:
    plan = plan_revision(BRIEF, F.VO_LABELS_HIGHER, feedback=None, voiced=CTX)
    assert plan.route == "render" and plan.voiced_adjustments.label_offset_steps == 1
    assert not plan.clears_voice_take
    top = VoicedContext(adjustments=VoicedAdjustments(label_offset_steps=3))
    assert plan_revision(BRIEF, F.VO_LABELS_HIGHER, feedback=None, voiced=top).route == "end"
    lower = plan_revision(BRIEF, F.VO_LABELS_LOWER, feedback=None, voiced=top)
    assert lower.voiced_adjustments.label_offset_steps == 2
    small = VoicedContext(adjustments=VoicedAdjustments(caption_scale_steps=-2))
    assert plan_revision(BRIEF, F.VO_CAPTIONS_SMALLER, feedback=None, voiced=small).route == "end"
    assert (
        plan_revision(BRIEF, F.VO_CAPTIONS_BIGGER, feedback=None, voiced=small)
        .voiced_adjustments.caption_scale_steps == -1
    )


def test_different_song_blocks_the_current_one() -> None:
    plan = plan_revision(BRIEF, F.VO_MUSIC_CHANGE, feedback=None, voiced=CTX)
    assert plan.route == "render" and plan.voiced_adjustments.excluded_music_sha256 == [SONG]
    no_song = VoicedContext(adjustments=VoicedAdjustments())
    assert plan_revision(BRIEF, F.VO_MUSIC_CHANGE, feedback=None, voiced=no_song).route == "end"


def test_start_earlier_and_later_move_the_first_cut() -> None:
    earlier = plan_revision(BRIEF, F.VO_START_EARLIER, feedback=None, voiced=CTX)
    assert earlier.route == "render" and earlier.brief.clips[0].start_time == 3.5
    later = plan_revision(BRIEF, F.VO_START_LATER, feedback=None, voiced=CTX)
    assert later.brief.clips[0].start_time == 6.5
    at_zero = _brief([VideoEditClip(start_time=0, end_time=30)])
    assert plan_revision(at_zero, F.VO_START_EARLIER, feedback=None, voiced=CTX).route == "end"
    # Starting later may not break the 20 s minimum.
    short = _brief([VideoEditClip(start_time=0, end_time=21)])
    assert plan_revision(short, F.VO_START_LATER, feedback=None, voiced=CTX).route == "end"


def test_longer_slowmo_splits_then_slows_the_ending() -> None:
    first = plan_revision(BRIEF, F.VO_LONGER_SLOWMO, feedback=None, voiced=CTX)
    assert first.route == "render"
    tail = first.brief.clips[-1]
    assert tail.playback_rate == 0.7 and tail.end_time - tail.start_time == pytest.approx(1.5)
    assert first.brief.clips[0].playback_rate == 1.0  # the rally itself stays real speed
    second = plan_revision(first.brief, F.VO_LONGER_SLOWMO, feedback=None, voiced=CTX)
    assert second.brief.clips[-1].playback_rate == pytest.approx(0.55)
    slowest = _brief(
        [VideoEditClip(start_time=0, end_time=28), VideoEditClip(start_time=28, end_time=29.5, playback_rate=0.5)]
    )
    assert plan_revision(slowest, F.VO_LONGER_SLOWMO, feedback=None, voiced=CTX).route == "end"


def test_no_replay_removes_replay_clips_only_when_present() -> None:
    with_replay = _brief(
        [VideoEditClip(start_time=0, end_time=26),
         VideoEditClip(start_time=20, end_time=23, role=VideoEditRole.REPLAY)]
    )
    plan = plan_revision(with_replay, F.VO_NO_REPLAY, feedback=None, voiced=CTX)
    assert plan.route == "render" and len(plan.brief.clips) == 1
    assert plan_revision(BRIEF, F.VO_NO_REPLAY, feedback=None, voiced=CTX).route == "end"


def test_adjustments_refuse_anything_but_digests() -> None:
    with pytest.raises(ValueError):
        VoicedAdjustments(excluded_music_sha256=["../song.mp3"])
    with pytest.raises(ValueError):
        VoicedAdjustments(label_offset_steps=9)


# ------------------------------------------------------------- graph wiring
@pytest.fixture
def voice_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from config import Settings

    flags = Settings(
        voiceover_enabled=True,
        voiceover_storage_root=tmp_path,
        revision_max_rounds=2,
        audit_enabled=False,
        audit_runs_dir=tmp_path / "audit",
        _env_file=None,
    )
    monkeypatch.setattr(pipeline_graph, "get_settings", lambda: flags)
    return flags


def _voiced_state(**updates: Any) -> PipelineState:
    state = _state(voiceover_script=SCRIPT, voice_take=_take(), **updates)
    return state.model_copy(update={"active_brief": BRIEF})


def test_review_offers_only_buttons_that_can_act(voice_on: SimpleNamespace) -> None:
    offered = pipeline_graph._voiceover_interrupt_fields(_voiced_state())["voiced_reasons"]
    assert F.VO_SCRIPT_HYPE.value in offered and F.VO_LABELS_HIGHER.value in offered
    assert F.VO_MUSIC_CHANGE.value not in offered  # no song in this edit
    assert F.VO_NO_REPLAY.value not in offered  # no replay clip
    with_song = pipeline_graph._voiceover_interrupt_fields(_voiced_state(music_track_sha256=SONG))
    assert F.VO_MUSIC_CHANGE.value in with_song["voiced_reasons"]
    # One round left: a script rewrite could not be recorded, so it is not offered.
    late = pipeline_graph._voiceover_interrupt_fields(_voiced_state(revision_round=1))
    assert F.VO_SCRIPT_HYPE.value not in late["voiced_reasons"]
    assert F.VO_CAPTIONS_BIGGER.value in late["voiced_reasons"]
    assert pipeline_graph._voiceover_interrupt_fields(_voiced_state(revision_round=2)) == {}


def _rejected(reason: F, **updates: Any) -> PipelineState:
    return _voiced_state(
        approval_status=ApprovalDecision.REJECTED,
        current_stage=PipelineStage.REJECTED,
        revision_reason=reason.value,
        revision_round=0,
        **updates,
    )


def _apply(state: PipelineState, update: dict) -> PipelineState:
    return PipelineState.model_validate(
        {**state.model_dump(mode="json", exclude_computed_fields=True), **update}
    )


@pytest.mark.asyncio
async def test_layout_button_keeps_the_take_and_rerenders(voice_on: SimpleNamespace) -> None:
    state = _rejected(F.VO_CAPTIONS_BIGGER)
    revised = _apply(state, await pipeline_graph.revision_node(state))
    assert pipeline_graph._route_after_revision(revised) == "render"
    assert revised.voice_take == _take()
    assert revised.voiced_adjustments.caption_scale_steps == 1
    kwargs = pipeline_graph._voiced_render_kwargs(revised, voice_on)
    assert kwargs["voiced"].adjustments.caption_scale_steps == 1


@pytest.mark.asyncio
async def test_script_button_writes_a_new_script_and_drops_the_take(
    voice_on: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from models import VoiceoverScript

    seen: list[Any] = []
    new = VoiceoverScript.build(SCRIPT.text + " Again.", "stakes", list(SCRIPT.fact_refs), target_seconds=25)

    async def rewrite(state: PipelineState, tone: Any) -> VoiceoverScript:
        seen.append(tone)
        return new

    monkeypatch.setattr(pipeline_graph, "_voiceover_rewrite", rewrite)
    state = _rejected(F.VO_SCRIPT_HYPE)
    revised = _apply(state, await pipeline_graph.revision_node(state))
    assert seen == [ScriptTone.HYPE]
    assert revised.voiceover_script == new and revised.voice_take is None
    assert pipeline_graph._route_after_revision(revised) == "render"
    # The next review offers the new script to record.
    assert pipeline_graph._voiceover_interrupt_fields(revised)["voiceover_script"]["sha256"] == new.sha256


@pytest.mark.asyncio
async def test_failed_rewrite_ends_the_round_without_touching_the_take(
    voice_on: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def rewrite(_state: PipelineState, _tone: Any) -> None:
        return None

    monkeypatch.setattr(pipeline_graph, "_voiceover_rewrite", rewrite)
    state = _rejected(F.VO_SCRIPT_SHORTER)
    update = await pipeline_graph.revision_node(state)
    revised = _apply(state, update)
    assert pipeline_graph._route_after_revision(revised) == "end"
    assert "voice_take" not in update and revised.voiceover_script == SCRIPT


# ------------------------------------------------------- Telegram and worker
def test_reject_menu_shows_offered_voiced_rows_first() -> None:
    markup = HumanApprovalService._reason_markup(
        "a" * 32, rounds_remaining=1, voiced_reasons=(F.VO_CAPTIONS_BIGGER, F.VO_START_LATER)
    )
    rows = markup["inline_keyboard"]
    assert [b["text"] for b in rows[0]] == ["Captions bigger"]
    assert [b["text"] for b in rows[1]] == ["Start later"]
    data = [b["callback_data"] for row in rows for b in row]
    assert all(len(d.encode()) <= 64 for d in data)
    assert not any("vo_script" in d for d in data)
    assert HumanApprovalService._reason_markup("a" * 32, rounds_remaining=0, voiced_reasons=VOICED_REVIEW_REASONS) is None


def test_every_voiced_callback_fits_telegram_limit() -> None:
    markup = HumanApprovalService._reason_markup("f" * 32, voiced_reasons=VOICED_REVIEW_REASONS)
    buttons = [b for row in markup["inline_keyboard"] for b in row]
    assert {F(b["callback_data"].split(":")[1]) for b in buttons} >= set(VOICED_REVIEW_REASONS)
    assert max(len(b["callback_data"].encode()) for b in buttons) <= 64


def test_worker_passes_only_known_voiced_buttons_and_charges_a_render() -> None:
    settings = SimpleNamespace(voiceover_enabled=True)
    options = approval_worker._voiceover_review_options(
        settings, {"voiced_reasons": ["vo_captions_bigger", "approve", "voiceover", 7]}
    )
    assert options == {"voiced_reasons": (F.VO_CAPTIONS_BIGGER,)}
    assert approval_worker._voiceover_review_options(SimpleNamespace(voiceover_enabled=False), {"voiced_reasons": ["vo_no_replay"]}) == {}
    assert all(approval_worker._will_render(reason) for reason in VOICED_REVIEW_REASONS)


# ---------------------------------------------------------------- renderer
@pytest.mark.asyncio
async def test_voiced_props_carry_labels_and_reviewer_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _render_service(tmp_path, None)
    mix = tmp_path / "voice-mix.wav"
    mix.write_bytes(b"RIFF")
    work = tmp_path / "work"
    work.mkdir()
    props, _sha, _notes = await service._voiced_props(
        BRIEF,
        VoicedRenderRequest(
            script=SCRIPT,
            take=_take(),
            voice_mix_path=mix,
            adjustments=VoicedAdjustments(label_offset_steps=-1, caption_scale_steps=2),
        ),
        tmp_path / "source.mp4",
        work,
        source_width=1080,
        source_height=1440,
        clips=tuple(BRIEF.clips),
        destination_platform=None,
    )
    assert props["labels"] == [
        {"text": "MATCH POINT", "highlightWord": None, "startSec": 0.3, "durationSec": 1.8}
    ]
    assert props["labelOffsetSteps"] == -1 and props["captionScaleSteps"] == 2


def test_a_changed_song_is_not_chosen_again(tmp_path: Path) -> None:
    from tests.test_voiceover_integration import _music_service

    service, sha = _music_service(tmp_path)
    assert service._choose_voiced_music(30.0, 12.0) is not None
    assert service._choose_voiced_music(30.0, 12.0, excluded=(sha,)) is None


# ------------------------------------------------- the wait loop hears them
def _fake_bot(updates: list[dict]):
    import httpx

    queue = list(updates)

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        if request.url.path.endswith("/getUpdates"):
            result = [queue.pop(0)] if queue else []
            return httpx.Response(200, json={"ok": True, "result": result})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _press(update_id: int, data: str) -> dict:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "from": {"id": 42},
            "message": {"message_id": 5, "chat": {"id": -100999}},
            "data": data,
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offered", "expected"),
    [((F.VO_CAPTIONS_BIGGER,), F.VO_CAPTIONS_BIGGER), ((), None)],
)
async def test_wait_loop_hears_only_offered_voiced_buttons(
    tmp_path: Path, offered: tuple, expected: F | None
) -> None:
    from tests.test_telegram_video import _settings as telegram_settings

    approval_id = "c" * 32
    client = _fake_bot(
        [_press(1, f"reject:{approval_id}"), _press(2, f"reason:vo_captions_bigger:{approval_id}")]
    )
    service = HumanApprovalService(
        settings=telegram_settings(tmp_path, telegram_approval_timeout_seconds=3), client=client
    )
    outcome = await service._wait_for_review(
        approval_id,
        details_message_id=5,
        rounds_remaining=1,
        **({"voiced_reasons": offered} if offered else {}),
    )
    await service.aclose()
    assert outcome.approved is False
    # Not offered: the press is ignored and Reject settles as a plain rejection.
    assert outcome.reason is expected
