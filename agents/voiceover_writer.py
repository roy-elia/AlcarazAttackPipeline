"""Voice-over script writer for the voiced edit format.

Asks the configured LLM for one 20-40 second script that says why the clip
matters (the stakes of the point, or why a named shot worked) instead of
describing what is on screen. The prompt is built only from grounded facts
already in state: on-screen player and event text read by OCR, players the
reviewer picked from the fixed roster, the approved brief's hook and analysis
line, and verified fact checks. Scraped captions, transcripts and reviewer
prose never reach the prompt.

The draft must pass the same entity grounding the title optimizer uses, plus
a number check, a length check and a "why" check. One repair is allowed;
after a second failure the writer returns None and the run falls back to the
plain edit.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from typing import Any, Literal

from pydantic import Field

from models import (
    MAX_VOICEOVER_SCRIPT_CHARS,
    MAX_VOICEOVER_SECONDS,
    MIN_VOICEOVER_SECONDS,
    ScriptTone,
    PROMOTIONAL_CONTACT_PATTERN,
    VOICEOVER_FACT_REF_PATTERN,
    FactVerificationStatus,
    PipelineState,
    StrictSchema,
    VoiceoverScript,
)
from services.llm import create_structured_llm, structured_output_instructions
from services.player_roster import ROSTER, player_display_name

LOGGER = logging.getLogger(__name__)

WORDS_PER_SECOND = 2.5
MAX_FACT_CHARS = 160
#: Phrases that mark a sentence as explaining rather than describing.
WHY_MARKERS = (
    "because",
    "why",
    "which means",
    "that means",
    "so that",
    "forced",
    "forces",
    "sets up",
    "set up",
    "opens up",
    "opened up",
    "pressure",
    "had to",
    "has to",
    "needs to",
    "needed to",
    "the reason",
    "the key",
    "to stay in",
    "to hold",
    "to save",
)
#: Spelled-out numbers that must be grounded like digits ("one" is too common to police).
_NUMBER_WORDS = {
    "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12",
    "fifteen": "15", "twenty": "20", "thirty": "30", "forty": "40",
}
_SENTENCE = re.compile(r"[^.!?]+[.!?]?")


class VoiceoverFact(StrictSchema):
    ref: str = Field(..., pattern=VOICEOVER_FACT_REF_PATTERN)
    text: str = Field(..., min_length=1, max_length=MAX_FACT_CHARS)


class VoiceoverDraft(StrictSchema):
    """What the model returns; the writer turns a passing draft into a VoiceoverScript."""

    text: str = Field(..., min_length=1, max_length=MAX_VOICEOVER_SCRIPT_CHARS)
    angle: Literal["stakes", "named_shot"]
    fact_refs: list[str] = Field(..., min_length=1, max_length=12)


# ------------------------------------------------------------------- facts
def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")[:40] or "x"


def grounded_facts(state: PipelineState) -> list[VoiceoverFact]:
    """The only material the writer may use, each with a stable reference id."""
    brief = state.active_brief
    if brief is None:
        return []
    facts: list[VoiceoverFact] = []
    seen: set[str] = set()

    def add(ref: str, text: str) -> None:
        text = " ".join(text.split())[:MAX_FACT_CHARS]
        if text and ref not in seen and not PROMOTIONAL_CONTACT_PATTERN.search(text):
            seen.add(ref)
            facts.append(VoiceoverFact(ref=ref, text=text))

    analysis = brief.source.media_analysis
    for player in state.reviewer_named_players:
        add(f"player:{player.value}", f"Player in the clip: {ROSTER[player].display}")
    if analysis is not None:
        for name in analysis.visible_player_names:
            add(f"player:{_slug(name)}", f"Player in the clip: {player_display_name(name)}")
        if analysis.visible_event_text:
            add("event:onscreen", f"Event shown on screen: {analysis.visible_event_text}")
    add("brief:hook", f"Approved hook: {brief.hook_text}")
    if brief.analysis_text:
        add("brief:analysis", f"Approved observation: {brief.analysis_text}")
    verified = [c for c in brief.fact_checks if c.status == FactVerificationStatus.VERIFIED]
    for index, check in enumerate(verified[:6], start=1):
        add(f"fact:{index}", f"Verified fact: {check.claim}")
    duration = sum(clip.duration_seconds for clip in brief.clips)
    add("moment:length", f"The edit shows about {round(duration)} seconds of play")
    return facts


# ---------------------------------------------------------------- validation
def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9']+", text)


def estimated_seconds(text: str) -> float:
    return len(_words(text)) / WORDS_PER_SECOND


def _numbers(text: str) -> set[str]:
    lowered = text.casefold()
    found = set(re.findall(r"\d+", lowered))
    for word in re.findall(r"[a-z]+", lowered):
        if word in _NUMBER_WORDS:
            found.add(_NUMBER_WORDS[word])
    return found


def has_why_sentence(text: str) -> bool:
    for sentence in _SENTENCE.findall(text):
        lowered = f" {sentence.casefold()} "
        if any(re.search(rf"\b{re.escape(marker)}\b", lowered) for marker in WHY_MARKERS):
            return True
    return False


def script_failures(
    draft: VoiceoverDraft,
    facts: Sequence[VoiceoverFact],
    *,
    max_seconds: float = MAX_VOICEOVER_SECONDS,
) -> tuple[str, ...]:
    """Bounded failure codes; empty means the draft may be recorded."""
    # Imported here: graph imports the agents, and these are the title
    # optimizer's own grounding rules, reused rather than restated.
    from graph import GROUNDED_OUTCOME_TERMS, _grounded_entities

    failures: list[str] = []
    known = {f.ref for f in facts}
    failures.extend(f"unknown_fact_ref:{ref}" for ref in draft.fact_refs if ref not in known)
    facts_text = " ".join(f.text for f in facts)
    seconds = estimated_seconds(draft.text)
    if seconds < MIN_VOICEOVER_SECONDS:
        failures.append("too_short")
    if seconds > max_seconds:
        failures.append("too_long")
    if PROMOTIONAL_CONTACT_PATTERN.search(draft.text):
        failures.append("contact_or_link")
    unsupported = sorted(_grounded_entities(draft.text) - _grounded_entities(facts_text))
    failures.extend(f"unsupported_entity:{name}" for name in unsupported)
    lowered_text, lowered_facts = draft.text.casefold(), facts_text.casefold()
    for term in GROUNDED_OUTCOME_TERMS:
        pattern = rf"\b{re.escape(term)}\b"
        if re.search(pattern, lowered_text) and not re.search(pattern, lowered_facts):
            failures.append(f"unsupported_outcome:{term.replace(' ', '_')}")
    failures.extend(
        f"unsupported_number:{n}" for n in sorted(_numbers(draft.text) - _numbers(facts_text))
    )
    if not has_why_sentence(draft.text):
        failures.append("no_why_sentence")
    return tuple(dict.fromkeys(failures))


# -------------------------------------------------------------------- prompt
SYSTEM_RULES = (
    "You write a spoken voice-over for a short tennis clip, to be read aloud by the channel's "
    "presenter. Write one script of {min_words}-{max_words} words (20-40 seconds at about "
    "2.5 words a second). Explain WHY the moment matters: either the stakes of the point "
    "(angle 'stakes') or why a specific shot worked (angle 'named_shot'). Do not narrate what "
    "the viewer can already see. Include at least one sentence that gives a reason, for "
    "example with 'because' or 'which is why'. Use only the facts listed; every player, event, "
    "score, number and result you mention must appear in them. Do not invent outcomes. No "
    "links, handles or calls to action. List the ids of the facts you used in fact_refs."
)


#: Fixed rewrite directions, one per reviewer button. Only these strings, never
#: the reviewer's own words, are added to the prompt.
TONE_INSTRUCTIONS = {
    ScriptTone.HYPE: (
        " Make it more energetic: short punchy sentences, present tense, the stakes up front."
    ),
    ScriptTone.CONTEXT: (
        " Give more context: open with what was at stake in the match, using only the facts."
    ),
    ScriptTone.SHORTER: " Keep it short: close to the minimum length, one idea only.",
}
#: A "shorter" rewrite must land under this many seconds.
SHORTER_MAX_SECONDS = 28.0


def _max_seconds(tone: ScriptTone | None) -> float:
    return min(MAX_VOICEOVER_SECONDS, SHORTER_MAX_SECONDS) if tone is ScriptTone.SHORTER else MAX_VOICEOVER_SECONDS


def _messages(
    facts: Sequence[VoiceoverFact],
    provider: str,
    previous: VoiceoverDraft | None = None,
    failures: Sequence[str] = (),
    tone: ScriptTone | None = None,
) -> list[tuple[str, str]]:
    system = SYSTEM_RULES.format(
        min_words=int(MIN_VOICEOVER_SECONDS * WORDS_PER_SECOND),
        max_words=int(_max_seconds(tone) * WORDS_PER_SECOND),
    )
    if tone is not None:
        system += TONE_INSTRUCTIONS[ScriptTone(tone)]
    if previous is not None:
        system += (
            " Your previous script failed these checks: "
            + ", ".join(failures)
            + ". Rewrite it so every check passes."
        )
    if provider == "ollama":
        system += "\n\n" + structured_output_instructions(VoiceoverDraft)
    human = "Facts:\n" + "\n".join(f"- {f.ref}: {f.text}" for f in facts)
    if previous is not None:
        human += "\n\nPrevious script:\n" + previous.text
    return [("system", system), ("human", human)]


async def _draft(llm: Any, messages: list[tuple[str, str]]) -> VoiceoverDraft | None:
    try:
        result = await llm.ainvoke(messages)
        return result if isinstance(result, VoiceoverDraft) else VoiceoverDraft.model_validate(result)
    except Exception as exc:  # noqa: BLE001 - any model failure means "no draft"
        LOGGER.warning("voiceover draft failed: %s", type(exc).__name__)
        return None


async def write_voiceover_script(
    state: PipelineState,
    *,
    settings: Any = None,
    llm_factory: Callable[..., Any] = create_structured_llm,
    tone: ScriptTone | None = None,
) -> VoiceoverScript | None:
    """A grounded script, or None so the run falls back to the plain edit."""
    if settings is None:
        from config import get_settings

        settings = get_settings()
    if not getattr(settings, "voiceover_enabled", False):
        return None
    facts = grounded_facts(state)
    if not any(f.ref.startswith(("player:", "event:")) for f in facts):
        return None  # nothing concrete to say: do not let the model fill the gap
    provider = getattr(settings, "llm_provider", "")
    tone = ScriptTone(tone) if tone is not None else None
    max_seconds = _max_seconds(tone)
    draft = await _draft(
        llm_factory(VoiceoverDraft, settings=settings), _messages(facts, provider, tone=tone)
    )
    failures = (
        script_failures(draft, facts, max_seconds=max_seconds) if draft is not None else ("no_draft",)
    )
    if failures:
        # One repair, told exactly which checks failed; a second failure ends it.
        draft = await _draft(
            llm_factory(VoiceoverDraft, settings=settings, repair=True),
            _messages(facts, provider, previous=draft, failures=failures, tone=tone),
        )
        if draft is None or script_failures(draft, facts, max_seconds=max_seconds):
            return None
    return VoiceoverScript.build(
        draft.text,
        draft.angle,
        list(dict.fromkeys(draft.fact_refs)),
        target_seconds=round(estimated_seconds(draft.text), 1),
    )
