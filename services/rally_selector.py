"""Pick an anchor rally and its supporting moments from long tennis footage.

The rules come from frame-matching eight reference Shorts against the official
highlight videos they were cut from (2026-12-06 analysis, recorded in
docs/field-notes.md under "Discovery and sources"):

- One complete rally is the anchor, shown at real speed from the serve, run
  1.5-4 s past the point into the reaction, keeping the broadcast's own short
  replay or close-up if it follows straight away.
- Points from the second half of the footage are preferred, the final 12% most.
- At most three distinct source moments; source order, except a cold open of
  six seconds or less taken from the end of the match.
- Slow motion only on the closing reaction, never inside a rally.

This module only plans. It never cuts, downloads or authorises anything, and
it refuses a source that does not already pass the rights gate before it reads
a single frame of it. Its labels are a fixed allowlist, used only when a
grounded fact names the exact phrase; nothing it emits is generated text.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import Field, model_validator

from models import (
    MAX_TARGET_RENDER_SECONDS,
    MIN_TARGET_RENDER_SECONDS,
    PREFERRED_TARGET_RENDER_SECONDS,
    Platform,
    SourceVideoAsset,
    StrictSchema,
    VideoEditClip,
    VideoEditRole,
)
from services.subprocess_security import minimal_subprocess_environment, resolve_executable

if TYPE_CHECKING:
    from config import Settings

#: A broadcast point is one continuous wide shot; shorter shots are replays,
#: close-ups or crowd. The anchor rallies in the reference set ran 24-27 s.
RALLY_MIN_SHOT_SEC = 6.0
ANCHOR_MIN_SEC = 12.0
ANCHOR_IDEAL_SEC = (20.0, 28.0)
#: Where the reference anchors started: 0.0-0.5 s after the cut to the wide shot.
SERVE_LEAD_SEC = 0.3
REACTION_MIN_SEC = 1.5
REACTION_MAX_SEC = 4.0
#: A broadcast replay or close-up straight after the point is kept up to this long.
IMMEDIATE_FOLLOW_MAX_SEC = 8.0
SUPPORT_SEC = 10.0
SECOND_HALF = 0.47
FINAL_STRETCH = 0.88
COLD_OPEN_MAX_SEC = 6.0
ENDING_MAX_SEC = 4.0
ENDING_SLOWMO_RATE = 0.7
#: Slow motion is held to 2.5 s of output time (source seconds / rate).
ENDING_SLOWMO_OUTPUT_SEC = 2.5
MAX_MOMENTS = 3
#: The ceiling a claimed-song edit may use; anything longer is refused outright.
CLAIMED_SONG_MAX_SEC = 59.0
SCENE_THRESHOLD = 0.25
FFMPEG_TIMEOUT_SECONDS = 600

#: The only on-screen stakes labels the selector can attach, each used only
#: when a grounded fact contains the exact phrase (case-insensitive).
STAKES_LABELS = (
    "CHAMPIONSHIP POINT",
    "MATCH POINT",
    "SET POINT",
    "BREAK POINT",
    "TIEBREAK",
)


class RallySelectorError(ValueError):
    """The footage cannot yield a plan that satisfies the rules."""


class RightsRefused(RallySelectorError):
    """The source does not pass the rights gate for this route."""


class _RightsLedger(Protocol):
    def active_grant_for(self, **kwargs: Any) -> object | None: ...


@dataclass(frozen=True)
class Shot:
    start: float
    end: float

    @property
    def length(self) -> float:
        return self.end - self.start

    @property
    def is_rally(self) -> bool:
        return self.length >= RALLY_MIN_SHOT_SEC


@dataclass(frozen=True)
class FootageTimeline:
    duration_sec: float
    cuts_sec: tuple[float, ...]

    def shots(self) -> list[Shot]:
        bounds = [0.0, *sorted(c for c in self.cuts_sec if 0 < c < self.duration_sec), self.duration_sec]
        return [Shot(a, b) for a, b in zip(bounds, bounds[1:]) if b - a > 0.05]


class CutPlan(StrictSchema):
    """Typed cut plan: the clips in output order, ready for the voiced edit."""

    source_id: str = Field(..., min_length=1, max_length=200)
    clips: list[VideoEditClip] = Field(..., min_length=1, max_length=MAX_MOMENTS + 1)
    anchor_index: int = Field(..., ge=0)
    cold_open: bool = False
    stakes_label: str | None = None
    total_seconds: float = Field(..., gt=0)
    anchor_position: float = Field(..., ge=0, le=1)

    @model_validator(mode="after")
    def _consistent(self) -> CutPlan:
        if self.anchor_index >= len(self.clips):
            raise ValueError("anchor index outside the plan")
        if self.stakes_label is not None and self.stakes_label not in STAKES_LABELS:
            raise ValueError("stakes label must come from the fixed allowlist")
        total = round(sum(clip.duration_seconds for clip in self.clips), 3)
        if abs(total - self.total_seconds) > 0.01:
            raise ValueError("total_seconds must equal the clips' rendered length")
        if self.clips[self.anchor_index].playback_rate != 1.0:
            raise ValueError("the anchor rally plays at real speed")
        return self


def require_rights(
    source: SourceVideoAsset,
    *,
    settings: Settings,
    rights_ledger: _RightsLedger | None,
    destination_platform: Platform,
) -> None:
    """Raise RightsRefused unless this exact route is licensed. Discovery is not authorisation."""

    account = source.origin_account.casefold().lstrip("@")
    if not settings.source_rights_confirmed:
        raise RightsRefused("source rights confirmation is off")
    if account not in settings.approved_source_accounts:
        raise RightsRefused("source account is not approved")
    if rights_ledger is None:
        raise RightsRefused("no rights ledger")
    grant = rights_ledger.active_grant_for(
        source_account=account,
        source_platform=source.platform,
        destination_platform=destination_platform,
        destination_territory=settings.destination_territory,
    )
    if grant is None:
        raise RightsRefused("no active grant covers this route")


def analyse_footage(path: Path, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> FootageTimeline:
    """Duration and camera cuts of a local file (shell-free ffmpeg)."""

    env = minimal_subprocess_environment("media")
    probe = subprocess.run(  # noqa: S603 - argument list, no shell
        [resolve_executable(ffprobe), "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, check=True, env=env, timeout=60, text=True,
    )
    duration = float(probe.stdout.strip())
    scan = subprocess.run(  # noqa: S603 - argument list, no shell
        [resolve_executable(ffmpeg), "-nostdin", "-hide_banner", "-i", str(path), "-an",
         "-vf", f"scale=320:-2,select='gt(scene,{SCENE_THRESHOLD})',showinfo", "-f", "null", "-"],
        capture_output=True, check=True, env=env, timeout=FFMPEG_TIMEOUT_SECONDS, text=True,
    )
    cuts = tuple(float(t) for t in re.findall(r"pts_time:([0-9.]+)", scan.stderr))
    return FootageTimeline(duration_sec=duration, cuts_sec=cuts)


def stakes_label(grounded_terms: Iterable[str]) -> str | None:
    """The first allowlisted label whose exact phrase a grounded fact contains."""

    text = " ".join(term.casefold() for term in grounded_terms)
    for label in STAKES_LABELS:
        if re.search(rf"\b{re.escape(label.casefold())}\b", text):
            return label
    return None


@dataclass(frozen=True)
class _Moment:
    start: float
    end: float
    rate: float = 1.0
    role: VideoEditRole = VideoEditRole.PRIMARY

    @property
    def output_sec(self) -> float:
        return (self.end - self.start) / self.rate


def _anchor_for(shots: Sequence[Shot], index: int) -> _Moment:
    """The rally from the serve, through the point, into the reaction."""

    rally = shots[index]
    start = rally.start + min(SERVE_LEAD_SEC, rally.length / 10)
    # Keep the broadcast's own replays and close-ups when they follow straight away.
    follow = []
    for shot in shots[index + 1 :]:
        if shot.is_rally or shot.end - rally.end > IMMEDIATE_FOLLOW_MAX_SEC:
            break
        follow.append(shot)
    if follow:
        end = max(follow[-1].end, min(rally.end + REACTION_MIN_SEC, follow[-1].end))
    else:
        # The next shot is another point (or nothing): stop at the cut rather
        # than show the next serve.
        end = rally.end
    return _Moment(start, end)


def _anchor_score(shot: Shot, duration: float) -> float:
    lo, hi = ANCHOR_IDEAL_SEC
    length = shot.length
    fit = 1.0 if lo <= length <= hi else max(0.0, 1.0 - min(abs(length - lo), abs(length - hi)) / 10)
    position = shot.start / duration
    place = 1.0 if position >= FINAL_STRETCH else 0.75 if position >= SECOND_HALF else 0.4
    return 2.0 * fit + place


def _ending(shots: Sequence[Shot], after: float, duration: float) -> _Moment | None:
    """A closing reaction from the final stretch, slowed, after the last rally."""

    last_rally = max((s for s in shots if s.is_rally), key=lambda s: s.start, default=None)
    floor = max(after, last_rally.end if last_rally else 0.0, FINAL_STRETCH * duration)
    candidates = [s for s in shots if s.start >= floor and not s.is_rally and s.length >= 1.0]
    if not candidates:
        return None
    shot = candidates[0]
    source_len = min(shot.length, ENDING_MAX_SEC, ENDING_SLOWMO_OUTPUT_SEC * ENDING_SLOWMO_RATE)
    return _Moment(shot.start, shot.start + source_len, rate=ENDING_SLOWMO_RATE)


def select_cut_plan(
    source: SourceVideoAsset,
    footage_path: Path,
    *,
    settings: Settings,
    rights_ledger: _RightsLedger | None,
    destination_platform: Platform,
    grounded_terms: Iterable[str] = (),
    cold_open: bool = False,
    max_total_sec: float = MAX_TARGET_RENDER_SECONDS,
    analyse: Callable[[Path], FootageTimeline] = analyse_footage,
) -> CutPlan:
    """Rights gate first, then plan the cut. Raises RightsRefused or RallySelectorError."""

    require_rights(
        source, settings=settings, rights_ledger=rights_ledger, destination_platform=destination_platform
    )
    if not MIN_TARGET_RENDER_SECONDS <= max_total_sec <= CLAIMED_SONG_MAX_SEC:
        raise RallySelectorError("maximum length is outside the allowed range")
    return plan_from_timeline(
        source.source_id or str(source.video_url),
        analyse(footage_path),
        grounded_terms=grounded_terms,
        cold_open=cold_open,
        max_total_sec=max_total_sec,
    )


def plan_from_timeline(
    source_id: str,
    timeline: FootageTimeline,
    *,
    grounded_terms: Iterable[str] = (),
    cold_open: bool = False,
    max_total_sec: float = MAX_TARGET_RENDER_SECONDS,
) -> CutPlan:
    """Pure planning over a cut timeline; no rights check, so keep it behind select_cut_plan."""

    duration = timeline.duration_sec
    if duration <= 0:
        raise RallySelectorError("footage has no duration")
    shots = timeline.shots()
    rallies = [i for i, s in enumerate(shots) if s.length >= ANCHOR_MIN_SEC]
    if not rallies:
        raise RallySelectorError("no rally long enough to anchor an edit")
    anchor_i = max(rallies, key=lambda i: (_anchor_score(shots[i], duration), shots[i].start))
    anchor = _anchor_for(shots, anchor_i)
    if anchor.output_sec > max_total_sec:
        raise RallySelectorError("the best rally is longer than the edit may be")

    extras: list[_Moment] = []
    ending = _ending(shots, anchor.end, duration)
    opener: _Moment | None = None
    if ending is not None and cold_open and ending.output_sec <= COLD_OPEN_MAX_SEC:
        opener, ending = ending, None
    if ending is not None and anchor.output_sec + ending.output_sec <= max_total_sec:
        extras.append(ending)

    def total(moments: Sequence[_Moment]) -> float:
        return sum(m.output_sec for m in moments)

    chosen = [anchor, *extras] + ([opener] if opener else [])
    # A supporting point: the end of another rally, before the anchor by
    # preference (source order), only while the edit is still short.
    if len(chosen) < MAX_MOMENTS and total(chosen) < PREFERRED_TARGET_RENDER_SECONDS:
        others = [i for i, s in enumerate(shots) if s.is_rally and i != anchor_i]
        others.sort(key=lambda i: (shots[i].start > shots[anchor_i].start, -shots[i].start))
        for i in others:
            shot = shots[i]
            start = max(shot.start, shot.end - SUPPORT_SEC)
            moment = _Moment(start, min(shot.end + REACTION_MIN_SEC, duration))
            if any(not (moment.end <= m.start or moment.start >= m.end) for m in chosen):
                continue
            if total(chosen) + moment.output_sec <= max_total_sec:
                extras.append(moment)
                chosen.append(moment)
                break
    body = sorted([anchor, *extras], key=lambda m: m.start)
    ordered = ([opener] if opener else []) + body
    seconds = total(ordered)
    if seconds < MIN_TARGET_RENDER_SECONDS:
        raise RallySelectorError("not enough usable footage for the minimum length")
    if seconds > max_total_sec:
        raise RallySelectorError("the plan exceeds the maximum length")
    clips = [
        VideoEditClip(
            start_time=round(m.start, 3),
            end_time=round(m.end, 3),
            playback_rate=m.rate,
            role=m.role,
        )
        for m in ordered
    ]
    return CutPlan(
        source_id=source_id,
        clips=clips,
        anchor_index=ordered.index(anchor),
        cold_open=opener is not None,
        stakes_label=stakes_label(grounded_terms),
        total_seconds=round(sum(c.duration_seconds for c in clips), 3),
        anchor_position=round(shots[anchor_i].start / duration, 3),
    )
