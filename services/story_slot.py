"""The weekly story slot: one run a week may pick a source's own story edit.

YouTube Studio, 2026-09-18 to 2026-12-16: the channel's best subscriber
converter was a compilation ("Coldest Tennis Celebrations", 14,094 views, +14
subscribers) and every Short above 90% stayed-to-watch was a story clip (a
retirement interview, a trash-talk moment). Both came from sources' own edits,
which the pipeline now filters out (``REJECT_PREEDITED_SOURCE_FORMATS`` and
the vision gate's single-live-point requirement).

On the weekdays named in ``STORY_SLOT_WEEKDAYS`` the run admits those formats
through the switches that already exist for them, for that one process only.
It uses its own analysis cache directory because neither switch is part of the
analysis or rejection cache fingerprints: a verdict cached under one setting
must not be reused under the other. Rights, watermark, text, framing,
duplicate and human-review gates are unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from config import SCHEDULER_WEEKDAYS

STORY_SLOT_CACHE_DIRNAME = "story-slot"


@dataclass(frozen=True)
class StorySlot:
    open: bool
    reason: str
    weekday: str | None = None
    environment: dict[str, str] = field(default_factory=dict)


def story_slot(settings: object, now: datetime) -> StorySlot:
    """Whether this run is the weekly story slot, and the overrides it needs."""

    if now.tzinfo is None:
        raise ValueError("story slot clock must be timezone-aware")
    weekdays = frozenset(getattr(settings, "story_slot_weekdays", frozenset()))
    if not weekdays:
        return StorySlot(open=False, reason="off")
    timezone_name = settings.scheduler_timezone_at(now)  # type: ignore[attr-defined]
    weekday = SCHEDULER_WEEKDAYS[now.astimezone(ZoneInfo(timezone_name)).weekday()]
    if weekday not in weekdays:
        return StorySlot(open=False, reason="not_slot_day", weekday=weekday)
    if not getattr(settings, "source_vision_enabled", False):
        # Edit formats are recognised by the vision model; without it the
        # setting is refused at startup, so the slot stays shut instead.
        return StorySlot(open=False, reason="vision_disabled", weekday=weekday)
    cache_dir = settings.source_analysis_cache_dir  # type: ignore[attr-defined]
    return StorySlot(
        open=True,
        reason="slot_day",
        weekday=weekday,
        environment={
            "SOURCE_VISION_ADMIT_EDIT_FORMATS": "true",
            "REJECT_PREEDITED_SOURCE_FORMATS": "false",
            "SOURCE_ANALYSIS_CACHE_DIR": str(cache_dir / STORY_SLOT_CACHE_DIRNAME),
        },
    )
