"""Source runway and drought projections for operations and scheduling."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from config import Settings
from services.audit import AuditService
from services.discovery_diagnostics import classify_discovery_failure_logs
from services.tennis_calendar import resolve_tournament_context


@dataclass(frozen=True, slots=True)
class SourceSupplyForecast:
    ready_items: int
    daily_goal: int
    runway_days: float | None
    target_depth: int
    shortfall: int
    drought_active: bool
    drought_reason: str | None
    tournament_activity: str | None
    recommended_retry_seconds: int

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def latest_discovery_failure_reasons(
    settings: Settings,
    *,
    runs_dir: Path,
) -> list[str]:
    """Read the newest real failed run without treating test thread ``local`` as live."""

    root = AuditService(settings, runs_dir=runs_dir).runs_dir
    try:
        candidates = sorted(
            (
                path
                for path in root.iterdir()
                if path.is_dir() and not path.is_symlink() and path.name != "local"
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except (FileNotFoundError, OSError):
        return []
    for run_dir in candidates:
        try:
            state = json.loads(
                (run_dir / "latest_state.json").read_text(encoding="utf-8")
            )
        except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(state, dict) or state.get("current_stage") != "failed":
            continue
        logs = state.get("logs")
        return (
            list(classify_discovery_failure_logs(logs))
            if isinstance(logs, list)
            else []
        )
    return []


def build_source_supply_forecast(
    settings: Settings,
    *,
    ready_items: int,
    healthy_sources: int,
    blocker: str | None,
    now: datetime,
) -> SourceSupplyForecast:
    """Project usable inventory and a reason-aware discovery retry interval."""

    if now.tzinfo is None:
        raise ValueError("source supply timestamp must include a timezone")
    instant = now.astimezone(timezone.utc)
    daily_goal = (
        settings.weekly_digest_youtube_daily_target
        if settings.scheduler_youtube_daily_post_goal_enabled
        else 0
    )
    runway = round(ready_items / daily_goal, 2) if daily_goal > 0 else None
    context = resolve_tournament_context(
        instant,
        enabled=settings.youtube_search_tournament_context_enabled,
        override=settings.youtube_search_tournament_override,
        override_year=settings.youtube_search_tournament_override_year,
        override_expires_at=settings.youtube_search_tournament_override_expires_at,
    )
    drought_active = ready_items == 0 and blocker is not None
    base_retry = 15 * 60
    recommended_retry = (
        base_retry
        if context is not None and context.phase in {"upcoming", "active"}
        else min(settings.supervisor_no_candidate_max_backoff_seconds, 2 * 60 * 60)
    )
    if healthy_sources == 0:
        recommended_retry = max(recommended_retry, 2 * 60 * 60)
    return SourceSupplyForecast(
        ready_items=ready_items,
        daily_goal=daily_goal,
        runway_days=runway,
        target_depth=settings.candidate_queue_target_depth,
        shortfall=max(0, settings.candidate_queue_target_depth - ready_items),
        drought_active=drought_active,
        drought_reason=blocker if drought_active else None,
        tournament_activity=(
            f"{context.name}:{context.phase}" if context is not None else None
        ),
        recommended_retry_seconds=int(recommended_retry),
    )


def tournament_activity_is_high(settings: Settings, *, now: datetime) -> bool:
    context = resolve_tournament_context(
        now,
        enabled=settings.youtube_search_tournament_context_enabled,
        override=settings.youtube_search_tournament_override,
        override_year=settings.youtube_search_tournament_override_year,
        override_expires_at=settings.youtube_search_tournament_override_expires_at,
    )
    return context is not None and context.phase in {"upcoming", "active"}
