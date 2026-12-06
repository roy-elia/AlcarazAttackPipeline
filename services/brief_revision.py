"""Deterministic edits applied to a rejected brief.

A rejection now carries a reason, and most reasons name a change precise enough
to make without a model: shorter, different metadata, remove the mark. Editing
the existing brief rather than regenerating it is what makes those repairs
accurate - one note changes one thing, and the change can be asserted instead of
trusted. Regeneration re-rolls every decision at once, so a complaint about
pacing can quietly cost the hook that was fine.

Pure by construction: no settings, no I/O, no model calls. The whole surface is
testable without the graph, which is the point of keeping it out of the nodes.
"""

from __future__ import annotations

from dataclasses import dataclass

from models import (
    MAX_TARGET_RENDER_SECONDS,
    MIN_TARGET_RENDER_SECONDS,
    PREFERRED_TARGET_RENDER_SECONDS,
    CreativeBrief,
    ScriptTone,
    VideoEditClip,
    VideoEditRole,
    VoicedAdjustments,
)
from services.reviewer_feedback import (
    VOICED_REVIEW_REASONS,
    FeedbackCategory,
)

# Trim a fifth at a time: enough that the reviewer can see the difference, small
# enough that one impatient tap does not gut the edit.
_TRIM_FRACTION = 0.2

# Below this a clip reads as a glitch rather than a shot.
_MIN_CLIP_SECONDS = 2.0

_ALREADY_MINIMAL = "already at the minimum length"

# Reasons that condemn the footage rather than the edit. Re-cutting a clip the
# reviewer called boring cannot make it interesting, so the source is dropped
# and the next already-analysed candidate is tried instead.
_WRONG_CLIP_REASONS = frozenset(
    {FeedbackCategory.BORING_SOURCE, FeedbackCategory.NO_TENNIS_ACTION}
)

# Reasons that need judgement rather than arithmetic. The strategist rebuilds
# the brief, so no partially-edited one is handed to it.
_STRATEGIST_REASONS = _WRONG_CLIP_REASONS | {
    FeedbackCategory.WEAK_MOMENT,
    FeedbackCategory.WEAK_HOOK,
}


@dataclass(frozen=True)
class RevisionPlan:
    """What to redo for one rejection, and what to tell the reviewer.

    ``route`` names the graph node the repair re-enters: ``optimize``
    regenerates metadata against the existing render, ``render`` rebuilds the
    video, ``strategy`` re-cuts it, and ``end`` means the reason cannot be acted
    on and the run should stop. ``brief`` is set only when the plan edited it.
    ``discards_source`` marks the rejections aimed at the footage rather than
    what was made of it.
    """

    route: str
    brief: CreativeBrief | None
    summary: str
    discards_source: bool = False
    #: Set for a voiced-edit button: the adjustments the next render uses.
    voiced_adjustments: VoicedAdjustments | None = None
    #: A script rewrite drops the old take; the reviewer records the new script.
    clears_voice_take: bool = False


@dataclass(frozen=True)
class VoicedContext:
    """What a voiced-edit button can act on: the current choices and song."""

    adjustments: VoicedAdjustments
    music_sha256: str | None = None


def plan_revision(
    brief: CreativeBrief,
    reason: FeedbackCategory,
    *,
    feedback: str | None,
    voiced: VoicedContext | None = None,
) -> RevisionPlan:
    """Map a reviewer's reason onto the narrowest repair that can serve it.

    ``feedback`` is the reviewer's free text. It is carried to whichever stage
    runs but never decides the route: the reviewer pressed a button saying why,
    and that answer outranks anything inferred from their prose.
    """

    if reason is FeedbackCategory.BAD_METADATA:
        return RevisionPlan(
            route="optimize",
            brief=None,
            summary="regenerating the title, caption and hashtags",
        )
    if reason is FeedbackCategory.SOURCE_WATERMARK:
        # The brief was right. What changed is that the renderer now has the
        # intervals this rejection recorded, so the same plan renders clean.
        return RevisionPlan(
            route="render",
            brief=None,
            summary="re-rendering with the creator's mark removed",
        )
    if reason is FeedbackCategory.VOICEOVER:
        # The cut was fine; the reviewer recorded the voice-over for it. The
        # same brief re-renders as the voiced edit with that take.
        return RevisionPlan(
            route="render",
            brief=None,
            summary="re-rendering with your recorded voice-over",
        )
    if reason in VOICED_REVIEW_REASONS:
        if voiced is None:
            return RevisionPlan(
                route="end", brief=None, summary="that button only applies to a voiced edit"
            )
        return _plan_voiced(brief, reason, voiced)
    if reason is FeedbackCategory.TOO_LONG:
        return _plan_trim(brief)
    if reason in _STRATEGIST_REASONS:
        discards_source = reason in _WRONG_CLIP_REASONS
        return RevisionPlan(
            route="strategy",
            # Left alone deliberately: the strategist rebuilds it, and handing
            # over a half-edited brief would mix a mechanical change into a
            # generated one, so neither could be judged on its own.
            brief=None,
            summary=(
                "trying the next clip"
                if discards_source
                else (
                    "rewriting the hook"
                    if reason is FeedbackCategory.WEAK_HOOK
                    else "re-cutting the same clip"
                )
            ),
            discards_source=discards_source,
        )
    return RevisionPlan(
        route="end",
        brief=None,
        summary="that reason names nothing the pipeline can repair",
    )


def _plan_trim(brief: CreativeBrief) -> RevisionPlan:
    """Shorten the edit from the tail, never breaching the duration rule.

    Clip starts are left alone. Moving one would re-cut the moment the reviewer
    chose, which is a different complaint than the one they made.
    """

    total = sum(clip.duration_seconds for clip in brief.clips)
    target = max(PREFERRED_TARGET_RENDER_SECONDS, total * (1.0 - _TRIM_FRACTION))
    excess = total - target
    if excess <= 0:
        return RevisionPlan(route="end", brief=None, summary=_ALREADY_MINIMAL)

    trimmed: list[VideoEditClip] = list(brief.clips)
    for index in range(len(trimmed) - 1, -1, -1):
        if excess <= 0:
            break
        clip = trimmed[index]
        take = min(clip.duration_seconds - _MIN_CLIP_SECONDS, excess)
        if take <= 0:
            continue
        trimmed[index] = clip.model_copy(update={"end_time": clip.end_time - take})
        excess -= take

    new_total = sum(clip.duration_seconds for clip in trimmed)
    if new_total >= total or not (
        PREFERRED_TARGET_RENDER_SECONDS <= new_total <= MAX_TARGET_RENDER_SECONDS
    ):
        return RevisionPlan(route="end", brief=None, summary=_ALREADY_MINIMAL)

    return RevisionPlan(
        route="render",
        brief=brief.model_copy(update={"clips": trimmed}),
        summary=f"{total:.0f}s to {new_total:.0f}s",
    )


# ------------------------------------------------------------ voiced edits
_SCRIPT_TONES = {
    FeedbackCategory.VO_SCRIPT_HYPE: (ScriptTone.HYPE, "more hype"),
    FeedbackCategory.VO_SCRIPT_CONTEXT: (ScriptTone.CONTEXT, "more context"),
    FeedbackCategory.VO_SCRIPT_SHORTER: (ScriptTone.SHORTER, "shorter"),
}
_LAYOUT_STEPS = {
    FeedbackCategory.VO_LABELS_HIGHER: ("label_offset_steps", 1, 3, "labels higher"),
    FeedbackCategory.VO_LABELS_LOWER: ("label_offset_steps", -1, 3, "labels lower"),
    FeedbackCategory.VO_CAPTIONS_BIGGER: ("caption_scale_steps", 1, 2, "captions bigger"),
    FeedbackCategory.VO_CAPTIONS_SMALLER: ("caption_scale_steps", -1, 2, "captions smaller"),
}
#: How far one "start earlier/later" press moves the opening cut.
START_SHIFT_SECONDS = 1.5
#: "Longer slow-mo" on a real-speed ending slows this much of its tail.
SLOWMO_TAIL_SECONDS = 1.5
SLOWMO_FIRST_RATE = 0.7
SLOWMO_RATE_STEP = 0.15
SLOWMO_MIN_RATE = 0.5


def _end(summary: str) -> RevisionPlan:
    return RevisionPlan(route="end", brief=None, summary=summary)


def _total(clips: list[VideoEditClip]) -> float:
    return sum(clip.duration_seconds for clip in clips)


def _with_clips(brief: CreativeBrief, clips: list[VideoEditClip], summary: str) -> RevisionPlan:
    if not MIN_TARGET_RENDER_SECONDS <= _total(clips) <= MAX_TARGET_RENDER_SECONDS:
        return _end("that change would break the length rule")
    # Rebuilt through validation, not copied: a shifted cut must still sit inside
    # the approved analysis window and the source, or the change is refused here
    # rather than failing a later node.
    data = brief.model_dump(mode="python", exclude_computed_fields=True)
    data["clips"] = [clip.model_dump(mode="python", exclude_computed_fields=True) for clip in clips]
    try:
        revised = CreativeBrief.model_validate(data)
    except ValueError:
        return _end("that change falls outside the approved footage")
    return RevisionPlan(route="render", brief=revised, summary=summary)


def _plan_voiced(
    brief: CreativeBrief, reason: FeedbackCategory, voiced: VoicedContext
) -> RevisionPlan:
    """One fixed, deterministic change per button. Pure, like the rest of this module."""

    current = voiced.adjustments
    if reason in _SCRIPT_TONES:
        tone, label = _SCRIPT_TONES[reason]
        return RevisionPlan(
            route="render",
            brief=None,
            summary=f"rewriting the script ({label}); record the new one when it arrives",
            voiced_adjustments=current.model_copy(update={"script_tone": tone}),
            clears_voice_take=True,
        )
    if reason in _LAYOUT_STEPS:
        field, step, limit, label = _LAYOUT_STEPS[reason]
        value = getattr(current, field) + step
        if abs(value) > limit:
            return _end(f"{label} is already at its limit")
        return RevisionPlan(
            route="render",
            brief=None,
            summary=f"re-rendering with {label}",
            voiced_adjustments=current.model_copy(update={field: value, "script_tone": None}),
        )
    if reason is FeedbackCategory.VO_MUSIC_CHANGE:
        if voiced.music_sha256 is None:
            return _end("this edit has no song to change")
        excluded = [*current.excluded_music_sha256, voiced.music_sha256][-10:]
        return RevisionPlan(
            route="render",
            brief=None,
            summary="re-rendering with a different song",
            voiced_adjustments=current.model_copy(
                update={"excluded_music_sha256": excluded, "script_tone": None}
            ),
        )
    clips = list(brief.clips)
    if reason in (FeedbackCategory.VO_START_EARLIER, FeedbackCategory.VO_START_LATER):
        first = clips[0]
        if reason is FeedbackCategory.VO_START_EARLIER:
            start = max(0.0, first.start_time - START_SHIFT_SECONDS)
        else:
            start = first.start_time + START_SHIFT_SECONDS
            if first.end_time - start < _MIN_CLIP_SECONDS:
                return _end("the opening clip is too short to start later")
        if start == first.start_time:
            return _end("the clip already starts at the beginning of the source")
        clips[0] = first.model_copy(update={"start_time": round(start, 3)})
        direction = "earlier" if reason is FeedbackCategory.VO_START_EARLIER else "later"
        return _with_clips(brief, clips, f"starting {START_SHIFT_SECONDS:g}s {direction}")
    if reason is FeedbackCategory.VO_LONGER_SLOWMO:
        last = clips[-1]
        if last.playback_rate < 1.0:
            rate = round(max(SLOWMO_MIN_RATE, last.playback_rate - SLOWMO_RATE_STEP), 2)
            if rate == last.playback_rate:
                return _end("the slow-mo is already as slow as it goes")
            clips[-1] = last.model_copy(update={"playback_rate": rate})
        else:
            split = last.end_time - SLOWMO_TAIL_SECONDS
            if split - last.start_time < _MIN_CLIP_SECONDS:
                return _end("the closing clip is too short to slow")
            clips[-1:] = [
                last.model_copy(update={"end_time": round(split, 3)}),
                last.model_copy(
                    update={"start_time": round(split, 3), "playback_rate": SLOWMO_FIRST_RATE}
                ),
            ]
        return _with_clips(brief, clips, "longer slow-mo on the ending")
    if reason is FeedbackCategory.VO_NO_REPLAY:
        kept = [clip for clip in clips if clip.role is not VideoEditRole.REPLAY]
        if len(kept) == len(clips):
            return _end("this edit has no replay to remove")
        if not kept:
            return _end("removing the replay would leave nothing")
        return _with_clips(brief, kept, "removing the replay")
    return _end("that button names nothing the pipeline can repair")
