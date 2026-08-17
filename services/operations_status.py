"""Allowlisted, secret-free projection for local operations visibility."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config import Settings, get_settings
from manage_launch_agent import inspect_status
from models import Platform
from services.audit import AuditService
from services.candidate_queue import CandidateQueue
from services.discovery_diagnostics import classify_discovery_failure_logs
from services.discovery_funnel import DiscoveryFunnelLedger
from services.source_registry import SourceRegistry
from services.youtube_oauth_health import YouTubeOAuthHealthStore


SCHEMA_VERSION = 2
DEFAULT_LAUNCH_AGENT_LABEL = "com.alcarazattack.pipeline.tiktok-to-youtube"
#: Renders are contended on a single machine, so an occasional loss is normal
#: and an alert that fires on one is noise. These are set to catch the observed
#: failure mode - a sustained 30% - rather than a bad afternoon.
RENDER_FAILURE_ALERT_SHARE = 0.2
RENDER_FAILURE_ALERT_MINIMUM = 2


class OperationsStatusService:
    """Aggregate only operational counters and fixed-state labels."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        runs_dir: Path | None = None,
        launch_agent_label: str = DEFAULT_LAUNCH_AGENT_LABEL,
    ) -> None:
        self.settings = settings or get_settings()
        self.runs_dir = (runs_dir or self.settings.audit_runs_dir).expanduser().resolve()
        self.launch_agent_label = launch_agent_label

    def snapshot(self, *, now: datetime | None = None) -> dict[str, Any]:
        instant = self._utc(now)
        posting_timezone = self.settings.scheduler_timezone_at(instant)
        local_now = instant.astimezone(ZoneInfo(posting_timezone))
        agent_raw = inspect_status(self.launch_agent_label)
        queue = CandidateQueue(self.settings, runs_dir=self.runs_dir)
        source_registry = SourceRegistry(self.settings, runs_dir=self.runs_dir)
        source_health = source_registry.list_health(
            source_platform=Platform.TIKTOK,
            destination_platform=Platform.YOUTUBE_SHORTS,
        )
        source_prospects = source_registry.list_prospects(
            source_platform=Platform.TIKTOK,
            destination_platform=Platform.YOUTUBE_SHORTS,
        )
        enabled_source_health = [item for item in source_health if item.enabled]
        source_counts: dict[str, int] = {}
        for item in enabled_source_health:
            source_counts[item.health_state] = (
                source_counts.get(item.health_state, 0) + 1
            )
        oauth_store = YouTubeOAuthHealthStore(
            self.settings,
            runs_dir=self.runs_dir,
        )
        oauth = oauth_store.current(
            now=instant,
            token_revision=oauth_store.token_revision(self.settings),
        )
        queue_depth = queue.queued_count(Platform.YOUTUBE_SHORTS)
        discovery_failure_reasons = self._latest_discovery_failure_reasons()
        render_outcomes = self._render_outcomes()
        alerts: list[str] = []
        agent_healthy = bool(agent_raw.get("healthy"))
        oauth_ready = bool(oauth and oauth.ready)
        healthy_sources = source_counts.get("healthy", 0)
        if not agent_healthy:
            alerts.append("scheduler_offline")
        if not oauth_ready:
            alerts.append("youtube_oauth_not_ready")
        if healthy_sources == 0:
            alerts.append("no_healthy_sources")
        if queue_depth < self.settings.candidate_queue_target_depth:
            alerts.append("candidate_queue_below_target")
            alerts.extend(
                f"discovery_{reason}" for reason in discovery_failure_reasons[:3]
            )
        tiktok_public_ready = bool(
            self.settings.tiktok_publish_enabled
            and self.settings.allow_public_posts
            and self.settings.tiktok_client_audited
            and self.settings.tiktok_privacy_level == "PUBLIC_TO_EVERYONE"
        )
        if self.settings.tiktok_publish_enabled and not tiktok_public_ready:
            # TikTok forces posts from an unaudited client into private mode, so
            # the route can look entirely healthy while nothing it publishes is
            # ever visible. Say so rather than reporting a silent success.
            alerts.append("tiktok_posts_are_private")
        if (
            render_outcomes["failed"] >= RENDER_FAILURE_ALERT_MINIMUM
            and render_outcomes["failure_share"] >= RENDER_FAILURE_ALERT_SHARE
        ):
            alerts.append("renders_failing")
        overall = (
            "healthy"
            if not alerts
            else "degraded"
            if agent_healthy and oauth_ready
            else "blocked"
        )
        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at": instant.isoformat(),
            "overall_state": overall,
            "safety": {
                "youtube_public_enabled": (
                    self.settings.youtube_privacy_status == "public"
                    and self.settings.allow_public_posts
                ),
                "human_approval_required": True,
                "candidate_queue_enabled": self.settings.candidate_queue_enabled,
                "source_registry_enabled": self.settings.source_registry_enabled,
                "tiktok_public_ready": tiktok_public_ready,
            },
            "schedule": {
                "timezone": posting_timezone,
                "local_time": local_now.strftime("%H:%M"),
                "timezone_transition_at": (
                    self.settings.scheduler_timezone_transition_at.isoformat()
                    if self.settings.scheduler_timezone_transition_at is not None
                    else None
                ),
                "timezone_after_transition": (
                    self.settings.scheduler_timezone_after_transition
                ),
                "preparation_start": (
                    self.settings.candidate_preparation_window_start.strftime("%H:%M")
                ),
                "publication_start": (
                    self.settings.scheduler_posting_window_start.strftime("%H:%M")
                ),
                "publication_end": (
                    self.settings.scheduler_posting_window_end.strftime("%H:%M")
                ),
            },
            "agent": {
                "installed": bool(agent_raw.get("installed")),
                "loaded": bool(agent_raw.get("loaded")),
                "healthy": agent_healthy,
                "state": str(agent_raw.get("state") or "unknown"),
            },
            "youtube_oauth": {
                "ready": oauth_ready,
                "reason_code": oauth.reason_code if oauth else "stale_or_missing",
                "checked_at": oauth.checked_at.isoformat() if oauth else None,
                "valid_until": oauth.valid_until.isoformat() if oauth else None,
            },
            "queue": {
                "youtube_ready": queue_depth,
                "target_depth": self.settings.candidate_queue_target_depth,
            },
            "source_health": {
                "total": len(source_health),
                "enabled_total": len(enabled_source_health),
                "disabled": len(source_health) - len(enabled_source_health),
                "counts": source_counts,
            },
            "source_prospects": {
                "total": len(source_prospects),
                "relevant": sum(
                    item.prospect_state == "relevant"
                    for item in source_prospects
                ),
                "irrelevant": sum(
                    item.prospect_state == "irrelevant"
                    for item in source_prospects
                ),
                "unavailable": sum(
                    item.prospect_state == "unavailable"
                    for item in source_prospects
                ),
                "retired_irrelevant": sum(
                    item.consecutive_irrelevant >= 3
                    for item in source_prospects
                ),
                "last_refreshed_at": (
                    max(
                        item.last_checked_at for item in source_prospects
                    ).isoformat()
                    if source_prospects
                    else None
                ),
            },
            "discovery": {
                "latest_failure_reason_codes": discovery_failure_reasons,
                # The latest codes describe one cycle out of roughly a hundred a
                # day. The rollup is what shows which gate is actually binding.
                "funnel_1d": self._funnel(days=1),
                "funnel_7d": self._funnel(days=7),
            },
            # Discovery losses are cheap and expected; a render dying after every
            # gate has passed is the most expensive loss in the pipeline, and it
            # appears in neither the funnel nor the publish ledger.
            "render": render_outcomes,
            "recent_runs": self._recent_runs(limit=12),
            "alerts": alerts,
        }

    def _render_outcomes(self) -> dict[str, object]:
        """Count renders that produced a file against those that did not.

        Read from the audit event stream rather than a ledger because a render
        failure never reaches one: the funnel counts discovery and the publish
        ledger counts publishes, so a candidate dying between them was only ever
        visible by reading per-thread event logs by hand.
        """

        root = AuditService(self.settings, runs_dir=self.runs_dir).runs_dir
        done = failed = 0
        try:
            run_dirs = [
                path
                for path in root.iterdir()
                if path.is_dir() and not path.is_symlink()
            ]
        except (FileNotFoundError, OSError):
            return {"attempts": 0, "failed": 0, "failure_share": 0.0}
        for run_dir in run_dirs:
            try:
                lines = (run_dir / "events.jsonl").read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
            except (FileNotFoundError, OSError):
                continue
            for line in lines:
                # Substring first: parsing every event of every run to find two
                # types is the dashboard's most expensive read otherwise.
                if "render_" not in line:
                    continue
                try:
                    event_type = json.loads(line).get("event_type")
                except (json.JSONDecodeError, AttributeError):
                    continue
                if event_type == "render_completed":
                    done += 1
                elif event_type == "render_failed":
                    failed += 1
        attempts = done + failed
        return {
            "attempts": attempts,
            "failed": failed,
            "failure_share": round(failed / attempts, 3) if attempts else 0.0,
        }

    def _funnel(self, *, days: int) -> dict[str, object]:
        """Roll discovery outcomes up over a window, worst gate first."""

        try:
            summary = DiscoveryFunnelLedger(
                self.settings, runs_dir=self.runs_dir
            ).summary(days=days)
        except Exception:  # noqa: BLE001 - the dashboard must still render
            return {"available": False}
        return {
            "available": True,
            "runs": summary.total_runs,
            "barren_runs": summary.barren_runs,
            "barren_share": round(summary.barren_share, 3),
            "binding_reason": summary.binding_reason,
            "reasons": [
                {
                    "code": reason.reason_code,
                    "runs": reason.runs,
                    "candidates": reason.candidates,
                }
                for reason in summary.reasons[:8]
            ],
        }

    def _latest_discovery_failure_reasons(self) -> list[str]:
        root = AuditService(self.settings, runs_dir=self.runs_dir).runs_dir
        try:
            candidates = sorted(
                (
                    path
                    for path in root.iterdir()
                    if path.is_dir() and not path.is_symlink()
                ),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        except FileNotFoundError:
            return []
        for run_dir in candidates:
            try:
                state = json.loads(
                    (run_dir / "latest_state.json").read_text(encoding="utf-8")
                )
            except (
                FileNotFoundError,
                OSError,
                UnicodeDecodeError,
                json.JSONDecodeError,
            ):
                continue
            if not isinstance(state, dict):
                continue
            if str(state.get("current_stage", "")) != "failed":
                continue
            logs = state.get("logs")
            if not isinstance(logs, list):
                return []
            return list(classify_discovery_failure_logs(logs))
        return []

    def _recent_runs(self, *, limit: int) -> list[dict[str, str | None]]:
        root = AuditService(self.settings, runs_dir=self.runs_dir).runs_dir
        try:
            candidates = sorted(
                (
                    path
                    for path in root.iterdir()
                    if path.is_dir() and not path.is_symlink()
                ),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )[:limit]
        except FileNotFoundError:
            return []
        summaries: list[dict[str, str | None]] = []
        for run_dir in candidates:
            event_path = run_dir / "events.jsonl"
            try:
                lines = event_path.read_text(encoding="utf-8").splitlines()[-20:]
            except (FileNotFoundError, OSError, UnicodeDecodeError):
                continue
            events: list[dict[str, Any]] = []
            for line in lines:
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(event, dict):
                    events.append(event)
            if not events:
                continue
            latest = events[-1]
            completion = next(
                (
                    event
                    for event in reversed(events)
                    if event.get("event_type") == "pipeline_completed"
                ),
                latest,
            )
            stage = completion.get("stage")
            summaries.append(
                {
                    "timestamp": (
                        str(completion.get("timestamp"))
                        if completion.get("timestamp")
                        else None
                    ),
                    "stage": str(stage) if stage else "unknown",
                    "outcome": (
                        "completed"
                        if stage in {"published", "approved", "queued"}
                        else "failed"
                        if stage == "failed"
                        else "pending"
                    ),
                }
            )
        return summaries

    @staticmethod
    def _utc(value: datetime | None) -> datetime:
        instant = value or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            raise ValueError("operations status clock must be timezone-aware")
        return instant.astimezone(timezone.utc)
