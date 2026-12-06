from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from agents import voiceover_writer as vw
from models import (
    CreativeBrief,
    PipelineState,
    Platform,
    SourceMediaAnalysis,
    SourceVideoAsset,
    VideoEditClip,
    VoiceoverScript,
    VoiceTake,
    VoiceWord,
)
from services.player_roster import RosterPlayer

SETTINGS = SimpleNamespace(voiceover_enabled=True, llm_provider="anthropic")

# 60 words (24 s), grounded, with a "why" sentence.
GOOD = (
    "Djokovic and Alcaraz at the Olympics, and this rally is the whole match in miniature. "
    "Every ball comes back deep, because neither player will give the other a short ball to attack. "
    "Watch how the pressure builds shot by shot. "
    "Djokovic keeps sliding wide to stay in the point, which is why the rally lasts as long as it does, "
    "and why the crowd is on its feet."
)
UNGROUNDED = GOOD.replace("Alcaraz", "Sinner")
SHORT = "Djokovic and Alcaraz, because pressure."


def _state(*, transcript: str = "Huge point, Federer wins it.") -> PipelineState:
    analysis = SourceMediaAnalysis(
        duration_seconds=36,
        width=1080,
        height=1440,
        fps=60,
        has_audio=True,
        mean_motion_score=10,
        peak_motion_score=30,
        recommended_start_time=0,
        recommended_end_time=35,
        technical_quality_score=90,
        visible_player_names=["Djokovic", "Alcaraz"],
        visible_event_text="Olympics",
    )
    source = SourceVideoAsset(
        platform=Platform.TIKTOK,
        origin_account="example_creator_b_0",
        video_url="https://www.tiktok.com/@example_creator_b_0/video/7564008762403589398",
        source_id="7564008762403589398",
        view_count=100,
        comment_count=10,
        save_count=5,
        audio_id="a",
        raw_transcript=transcript,
        media_analysis=analysis,
    )
    brief = CreativeBrief(
        source=source,
        hook_text="The longest rally of the gold medal match",
        clips=[VideoEditClip(start_time=0, end_time=35, overlay_text=None)],
        fact_checks=[],
    )
    return PipelineState(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        target_accounts=["example_creator_b_0"],
        scouted_videos=[source],
        active_brief=brief,
        reviewer_named_players=[RosterPlayer.ALCARAZ],
        revision_feedback="make it about Federer instead",
    )


class FakeLLM:
    """Returns queued drafts in order; records every prompt and whether it was a repair."""

    def __init__(self, *outputs: object) -> None:
        self.outputs = list(outputs)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, schema: type, *, settings: Any, repair: bool = False) -> FakeLLM:
        assert schema is vw.VoiceoverDraft
        self._repair = repair
        return self

    async def ainvoke(self, messages: list[tuple[str, str]]) -> object:
        self.calls.append({"messages": messages, "repair": self._repair})
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def draft(text: str, refs: list[str] | None = None) -> vw.VoiceoverDraft:
    return vw.VoiceoverDraft(
        text=text, angle="stakes", fact_refs=refs or ["player:djokovic", "player:alcaraz"]
    )


@pytest.mark.asyncio
async def test_grounded_script_passes_first_time() -> None:
    llm = FakeLLM(draft(GOOD))
    script = await vw.write_voiceover_script(_state(), settings=SETTINGS, llm_factory=llm)
    assert isinstance(script, VoiceoverScript)
    assert len(llm.calls) == 1 and llm.calls[0]["repair"] is False
    assert vw.MIN_VOICEOVER_SECONDS <= script.target_seconds <= vw.MAX_VOICEOVER_SECONDS
    assert script.angle == "stakes"


@pytest.mark.asyncio
async def test_prompt_uses_facts_only_never_transcript_or_reviewer_prose() -> None:
    llm = FakeLLM(draft(GOOD))
    await vw.write_voiceover_script(_state(), settings=SETTINGS, llm_factory=llm)
    prompt = json.dumps(llm.calls[0]["messages"])
    assert "Federer" not in prompt  # neither the transcript nor the revision feedback
    assert "instead" not in prompt
    assert "Djokovic" in prompt and "Olympics" in prompt


@pytest.mark.asyncio
async def test_ungrounded_name_is_rejected_then_repaired() -> None:
    llm = FakeLLM(draft(UNGROUNDED), draft(GOOD))
    script = await vw.write_voiceover_script(_state(), settings=SETTINGS, llm_factory=llm)
    assert script is not None and "Sinner" not in script.text
    assert [c["repair"] for c in llm.calls] == [False, True]
    repair_prompt = json.dumps(llm.calls[1]["messages"])
    assert "unsupported_entity:sinner" in repair_prompt


@pytest.mark.asyncio
async def test_second_failure_returns_none() -> None:
    llm = FakeLLM(draft(UNGROUNDED), draft(UNGROUNDED))
    assert await vw.write_voiceover_script(_state(), settings=SETTINGS, llm_factory=llm) is None
    assert len(llm.calls) == 2


@pytest.mark.asyncio
async def test_model_error_gets_one_retry_then_none() -> None:
    llm = FakeLLM(RuntimeError("timeout"), RuntimeError("timeout"))
    assert await vw.write_voiceover_script(_state(), settings=SETTINGS, llm_factory=llm) is None
    assert len(llm.calls) == 2


@pytest.mark.asyncio
async def test_switched_off_or_factless_makes_no_call() -> None:
    llm = FakeLLM()
    off = SimpleNamespace(voiceover_enabled=False, llm_provider="anthropic")
    assert await vw.write_voiceover_script(_state(), settings=off, llm_factory=llm) is None
    bare = _state().model_copy(update={"active_brief": None})
    assert await vw.write_voiceover_script(bare, settings=SETTINGS, llm_factory=llm) is None
    assert llm.calls == []


def test_length_bounds() -> None:
    facts = vw.grounded_facts(_state())
    assert "too_short" in vw.script_failures(draft(SHORT), facts)
    long_text = GOOD + " And on" * 22 + "."  # 104 words, still under 600 characters
    assert len(long_text) <= 600
    assert "too_long" in vw.script_failures(draft(long_text), facts)
    assert vw.script_failures(draft(GOOD), facts) == ()


def test_numbers_and_outcomes_must_be_grounded() -> None:
    facts = vw.grounded_facts(_state())
    with_score = GOOD.replace("this rally", "at four all this rally")
    assert "unsupported_number:4" in vw.script_failures(draft(with_score), facts)
    with_result = GOOD.replace("on its feet", "on its feet as Djokovic won")
    assert "unsupported_outcome:won" in vw.script_failures(draft(with_result), facts)


def test_script_must_explain_why() -> None:
    facts = vw.grounded_facts(_state())
    describe_only = (
        "Djokovic and Alcaraz at the Olympics. The ball goes left. The ball goes right. "
        "Djokovic slides. Alcaraz runs. The ball goes deep again and again and again. "
        "The crowd watches. Djokovic slides again. Alcaraz runs again. The ball goes left "
        "again and right again and the rally goes on and on and on for a long time."
    )
    assert "no_why_sentence" in vw.script_failures(draft(describe_only), facts)


def test_unknown_fact_refs_fail() -> None:
    facts = vw.grounded_facts(_state())
    assert "unknown_fact_ref:fact:9" in vw.script_failures(draft(GOOD, ["fact:9"]), facts)


def test_voiceover_script_binds_text_by_digest() -> None:
    script = VoiceoverScript.build(GOOD, "stakes", ["player:djokovic"], 24.0)
    with pytest.raises(ValidationError):
        VoiceoverScript(**{**script.model_dump(), "text": GOOD + " Extra."})
    with pytest.raises(ValidationError):
        VoiceoverScript.build(GOOD, "stakes", ["Bad Ref"], 24.0)
    with pytest.raises(ValidationError):
        VoiceoverScript.build(GOOD, "stakes", ["player:x"], 45.0)


def _dump(state: PipelineState) -> dict[str, Any]:
    # Computed fields are outputs, not inputs; a checkpoint stores field values.
    return state.model_dump(mode="json", exclude_computed_fields=True)


def test_old_serialized_state_round_trips_without_voice_fields() -> None:
    state = _state()
    old = _dump(state)
    old.pop("voiceover_script")
    old.pop("voice_take")
    restored = PipelineState.model_validate(json.loads(json.dumps(old)))
    assert restored.voiceover_script is None and restored.voice_take is None
    assert restored == state
    assert PipelineState.model_validate(_dump(restored)) == restored


def test_state_with_voice_fields_round_trips() -> None:
    script = VoiceoverScript.build(GOOD, "stakes", ["player:djokovic"], 24.0)
    take = VoiceTake(
        voice_sha256="a" * 64,
        script_sha256="e" * 64,
        duration_sec=24.5,
        words=[VoiceWord(word="Djokovic", start_sec=0.2, end_sec=0.7)],
        match_score=0.93,
        caption_source="transcript",
    )
    state = _state().model_copy(update={"voiceover_script": script, "voice_take": take})
    assert PipelineState.model_validate(_dump(state)) == state


@pytest.mark.asyncio
async def test_tone_adds_only_its_fixed_instruction() -> None:
    from models import ScriptTone

    llm = FakeLLM(draft(GOOD))
    script = await vw.write_voiceover_script(
        _state(), settings=SETTINGS, llm_factory=llm, tone=ScriptTone.HYPE
    )
    assert script is not None
    system = llm.calls[0]["messages"][0][1]
    assert vw.TONE_INSTRUCTIONS[ScriptTone.HYPE] in system
    prompt = json.dumps(llm.calls[0]["messages"])
    assert "Federer" not in prompt and "instead" not in prompt  # reviewer prose never enters


@pytest.mark.asyncio
async def test_shorter_tone_refuses_a_long_script() -> None:
    from models import ScriptTone

    longer = GOOD + " Djokovic and Alcaraz keep trading deep balls from the baseline here."
    assert vw.estimated_seconds(longer) > vw.SHORTER_MAX_SECONDS
    llm = FakeLLM(draft(longer), draft(longer))
    script = await vw.write_voiceover_script(
        _state(), settings=SETTINGS, llm_factory=llm, tone=ScriptTone.SHORTER
    )
    assert script is None and len(llm.calls) == 2
    # The same draft passes without the shorter tone.
    assert "too_long" not in vw.script_failures(draft(longer), vw.grounded_facts(_state()))
