"""Allowlisted, secret-free projection for local operations visibility."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config import Settings, get_settings
from manage_launch_agent import inspect_status
from models import Platform
from services.audit import AuditService
from services.candidate_queue import CandidateQueue
from services.creative_experiments import CreativeExperimentStore
from services.discovery_diagnostics import classify_discovery_failure_logs
from services.discovery_funnel import DiscoveryFunnelLedger
from services.publish_ledger import PublishLedger
from services.render_telemetry import RenderTelemetryStore
from services.source_registry import SourceRegistry
from services.telegram_review_registry import TelegramReviewRegistry
from services.watermark_canary import load_watermark_canary_result
from services.watermark_policy import watermark_repair_policy_fingerprint
from services.watermark_quarantine import WatermarkQuarantineStore
from services.youtube_oauth_health import YouTubeOAuthHealthStore
from services.youtube_performance import YouTubePerformanceStore


SCHEMA_VERSION = 11
DEFAULT_LAUNCH_AGENT_LABEL = "com.alcarazattack.pipeline.tiktok-to-youtube"
#: Renders are contended on a single machine, so an occasional loss is normal
#: and an alert that fires on one is noise. These are set to catch the observed
#: failure mode - a sustained 30% - rather than a bad afternoon.
RENDER_FAILURE_ALERT_SHARE = 0.2
RENDER_FAILURE_ALERT_MINIMUM = 2
RENDER_OUTCOME_WINDOW_DAYS = 7
METADATA_OUTCOME_WINDOW_DAYS = 7


def operator_blockers(settings: Settings) -> list[dict[str, str]]:
    """Return external account-state blockers that code cannot clear itself."""

    blockers: list[dict[str, str]] = []
    if (
        not settings.use_mock_publisher
        and settings.youtube_privacy_status == "public"
        and settings.allow_public_posts
        and settings.environment != "production"
    ):
        blockers.append(
            {
                "code": "public_posts_require_production_environment",
                "platform": "youtube",
                "summary": (
                    "Public YouTube publishing is blocked while ENVIRONMENT is "
                    f"{settings.environment}."
                ),
                "action": (
                    "Set ENVIRONMENT=production, run preflight, then restart both "
                    "pipeline LaunchAgents."
                ),
            }
        )
    if (
        not settings.use_mock_publisher
        and not settings.youtube_oauth_consent_in_production
    ):
        blockers.append(
            {
                "code": "youtube_oauth_consent_not_in_production",
                "platform": "youtube",
                "summary": "Google OAuth consent-screen Production status is not attested.",
                "action": (
                    "Publish the OAuth consent screen in Google Cloud Console, "
                    "reauthorize once with authorize_youtube.py, then set "
                    "YOUTUBE_OAUTH_CONSENT_IN_PRODUCTION=true."
                ),
            }
        )
    elif (
        not settings.use_mock_publisher
        and not settings.youtube_oauth_scope_verification_complete
    ):
        blockers.append(
            {
                "code": "youtube_oauth_scope_verification_required",
                "platform": "youtube",
                "summary": (
                    "Google OAuth scope verification is incomplete; new "
                    "authorizations still show an unverified-app warning."
                ),
                "action": (
                    "Submit the exact scopes and evidence in "
                    "docs/google-oauth-verification.md, then set "
                    "YOUTUBE_OAUTH_SCOPE_VERIFICATION_COMPLETE=true only after approval."
                ),
            }
        )
    if settings.tiktok_publish_enabled and settings.tiktok_draft_route_enabled:
        blockers.append(
            {
                "code": "tiktok_inbox_completion_required",
                "platform": "tiktok",
                "summary": "TikTok uploads stop in the creator Inbox for manual completion.",
                "action": (
                    "Open TikTok's Inbox notifications, continue the editing flow, "
                    "verify the caption and visibility, and publish each approved upload."
                ),
            }
        )
    elif settings.tiktok_publish_enabled:
        blockers.append(
            {
                "code": "tiktok_direct_post_product_ineligible",
                "platform": "tiktok",
                "summary": (
                    "TikTok Direct Post is not eligible for this cross-platform "
                    "repurposing product."
                ),
                "action": (
                    "Use the verified Inbox handoff, or build a separate "
                    "creator-facing product for creator-supplied eligible content "
                    "before requesting a Content Posting API audit."
                ),
            }
        )
    return blockers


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
        watermark_canary, render_epoch, repair_policy_fingerprint = (
            self._watermark_canary_status()
        )
        watermark_cleanup = WatermarkQuarantineStore(
            self.settings,
            runs_dir=self.runs_dir,
        ).summary(
            policy_fingerprint=repair_policy_fingerprint,
            now=instant,
        )
        render_outcomes = self._render_outcomes(
            now=instant,
            active_since=render_epoch,
            repair_policy_fingerprint=repair_policy_fingerprint,
        )
        metadata_outcomes = self._metadata_outcomes(now=instant)
        subscribe_cue = YouTubePerformanceStore(
            self.settings
        ).subscribe_cue_measurement().as_dict()
        blockers = operator_blockers(self.settings)
        tiktok_handoffs = PublishLedger(
            self.settings, runs_dir=self.runs_dir
        ).tiktok_handoff_summary()
        tiktok_handoff_sla = PublishLedger(
            self.settings, runs_dir=self.runs_dir
        ).tiktok_handoff_sla_summary(now=instant)
        render_slo = RenderTelemetryStore(
            self.settings,
            path=self.runs_dir / self.settings.render_telemetry_path.name,
        ).summary(now=instant)
        creative_experiment = CreativeExperimentStore(
            self.settings,
            path=self.runs_dir / self.settings.creative_experiment_ledger_path.name,
        ).summary()
        review_counts = TelegramReviewRegistry(
            self.runs_dir / self.settings.telegram_review_registry_path.name
        ).status_counts()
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
        # This graph's TikTok destination always repurposes another platform's
        # source. Account audit state cannot make that Direct Post use case
        # eligible, so the only supported live delivery mode is Inbox handoff.
        tiktok_public_ready = False
        alerts.extend(blocker["code"] for blocker in blockers)
        if (
            render_outcomes["active_failed"] >= RENDER_FAILURE_ALERT_MINIMUM
            and render_outcomes["active_failure_share"]
            >= RENDER_FAILURE_ALERT_SHARE
        ):
            alerts.append("renders_failing")
        if (
            watermark_canary["enabled"]
            and watermark_canary["status"] != "passed"
        ):
            alerts.append("watermark_canary_not_ready")
        if watermark_cleanup["quarantined"]:
            alerts.append("watermark_cleanup_quarantined")
        if tiktok_handoff_sla["over_sla"]:
            alerts.append("tiktok_handoff_sla_missed")
        if render_slo["status"] == "missed":
            alerts.append("render_slo_missed")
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
                "tiktok_delivery_mode": (
                    "inbox"
                    if self.settings.tiktok_publish_enabled
                    and self.settings.tiktok_draft_route_enabled
                    else "direct_blocked"
                    if self.settings.tiktok_publish_enabled
                    else "disabled"
                ),
                "youtube_oauth_consent_in_production": (
                    self.settings.youtube_oauth_consent_in_production
                ),
                "youtube_oauth_scope_verification_complete": (
                    self.settings.youtube_oauth_scope_verification_complete
                ),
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
            "render_slo": render_slo,
            "metadata": metadata_outcomes,
            "tiktok_handoffs": {
                "waiting_in_inbox": tiktok_handoffs.get(
                    "SEND_TO_USER_INBOX", 0
                ),
                "publish_complete": tiktok_handoffs.get("PUBLISH_COMPLETE", 0),
                "failed": tiktok_handoffs.get("FAILED", 0),
                "over_sla": tiktok_handoff_sla["over_sla"],
                "oldest_age_seconds": tiktok_handoff_sla["oldest_age_seconds"],
                "sla_seconds": tiktok_handoff_sla["sla_seconds"],
            },
            "creative_experiment": creative_experiment,
            "action_center": {
                "reviews_pending": review_counts.get("pending", 0),
                "youtube_queue_ready": queue_depth,
                "tiktok_inbox_waiting": tiktok_handoff_sla["waiting"],
                "tiktok_over_sla": tiktok_handoff_sla["over_sla"],
                "oauth_scope_verification_required": (
                    not self.settings.use_mock_publisher
                    and not self.settings.youtube_oauth_scope_verification_complete
                ),
            },
            "watermark_canary": watermark_canary,
            "watermark_cleanup": watermark_cleanup,
            "subscribe_cue": subscribe_cue,
            "operator_blockers": blockers,
            "recent_runs": self._recent_runs(limit=12),
            "alerts": alerts,
        }

    def _metadata_outcomes(self, *, now: datetime) -> dict[str, object]:
        """Measure how often source-derived fallback metadata actually ships."""

        root = AuditService(self.settings, runs_dir=self.runs_dir).runs_dir
        cutoff = now - timedelta(days=METADATA_OUTCOME_WINDOW_DAYS)
        generated = fallback = repaired = 0
        try:
            run_dirs = [
                path
                for path in root.iterdir()
                if path.is_dir()
                and not path.is_symlink()
                and path.name != "local"
            ]
        except (FileNotFoundError, OSError):
            run_dirs = []
        for run_dir in run_dirs:
            try:
                lines = (run_dir / "events.jsonl").read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
            except (FileNotFoundError, OSError):
                continue
            for line in lines:
                if '"event_type":"optimize_completed"' not in line.replace(" ", ""):
                    continue
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, AttributeError):
                    continue
                if not isinstance(event, dict):
                    continue
                observed_at = self._event_timestamp(event.get("timestamp"))
                if observed_at is None or observed_at < cutoff:
                    continue
                payload = event.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                generated += 1
                repaired += payload.get("schema_repaired") is True
                fallback += payload.get("fallback_used") is True or (
                    payload.get("fallback_used") is None
                    and payload.get("metadata_grounded") is False
                )
        return {
            "generated": generated,
            "fallback": fallback,
            "fallback_share": round(fallback / generated, 3) if generated else 0.0,
            "schema_repaired": repaired,
            "window_days": METADATA_OUTCOME_WINDOW_DAYS,
        }

    def _watermark_canary_status(
        self,
    ) -> tuple[dict[str, object], datetime | None, str]:
        """Expose only deployment-relevant fields from the private canary result."""

        enabled = self.settings.source_watermark_canary_enabled
        result = load_watermark_canary_result(self.settings) if enabled else None
        current_fingerprint = watermark_repair_policy_fingerprint(self.settings)
        recorded_fingerprint = str(result.get("policy_fingerprint") or "") if result else ""
        policy_current = bool(
            enabled
            and result
            and result.get("status") == "passed"
            and recorded_fingerprint == current_fingerprint
        )
        reported_status = str(result.get("status")) if result else (
            "missing" if enabled else "disabled"
        )
        if reported_status == "passed" and not policy_current:
            reported_status = "stale"
        checked_at = result.get("checked_at") if result else None
        epoch = self._event_timestamp(checked_at) if policy_current else None
        public = {
            "enabled": enabled,
            "status": reported_status,
            "checked_at": checked_at,
            "elapsed_seconds": result.get("elapsed_seconds") if result else None,
            "source_mark_resolution": (
                result.get("source_mark_resolution") if result else None
            ),
            "policy_current": policy_current,
            "fixture_count": result.get("fixture_count") if result else None,
            "full_path_count": result.get("full_path_count") if result else None,
            "detection_count": result.get("detection_count") if result else None,
            "negative_count": result.get("negative_count") if result else None,
        }
        return public, epoch, current_fingerprint

    def _render_outcomes(
        self,
        *,
        now: datetime,
        active_since: datetime | None,
        repair_policy_fingerprint: str,
    ) -> dict[str, object]:
        """Count recent production renders that produced a file or failed.

        Read from the audit event stream rather than a ledger because a render
        failure never reaches one: the funnel counts discovery and the publish
        ledger counts publishes, so a candidate dying between them was only ever
        visible by reading per-thread event logs by hand.
        """

        root = AuditService(self.settings, runs_dir=self.runs_dir).runs_dir
        cutoff = now - timedelta(days=RENDER_OUTCOME_WINDOW_DAYS)
        done = failed = active_done = active_failed = 0
        failure_categories = {
            "source_access": 0,
            "source_processing": 0,
            "watermark_removal": 0,
            "render": 0,
            "output_validation": 0,
        }
        latest_failure: dict[str, str] | None = None
        latest_failure_at: datetime | None = None
        active_failure_categories = dict.fromkeys(failure_categories, 0)
        active_latest_failure: dict[str, str] | None = None
        active_latest_failure_at: datetime | None = None
        try:
            run_dirs = [
                path
                for path in root.iterdir()
                if path.is_dir()
                and not path.is_symlink()
                and path.name != "local"
            ]
        except (FileNotFoundError, OSError):
            return {
                "attempts": 0,
                "failed": 0,
                "failure_share": 0.0,
                "window_days": RENDER_OUTCOME_WINDOW_DAYS,
                "failure_categories": failure_categories,
                "latest_failure": None,
                "active_since": active_since.isoformat() if active_since else None,
                "active_attempts": 0,
                "active_failed": 0,
                "active_failure_share": 0.0,
                "active_failure_categories": active_failure_categories,
                "active_latest_failure": None,
                "historical_attempts": 0,
            }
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
                    event = json.loads(line)
                except (json.JSONDecodeError, AttributeError):
                    continue
                if not isinstance(event, dict):
                    continue
                observed_at = self._event_timestamp(event.get("timestamp"))
                if observed_at is None or observed_at < cutoff:
                    continue
                event_type = event.get("event_type")
                payload = event.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                reason = str(payload.get("error_message") or "").strip()
                is_active_policy = active_since is None or (
                    observed_at >= active_since
                    and payload.get("repair_policy_fingerprint")
                    == repair_policy_fingerprint
                )
                # Before render_failed existed, failures were emitted as
                # render_completed with an error payload. Keep the rolling
                # window honest while those legacy rows age out.
                is_failure = event_type == "render_failed" or (
                    event_type == "render_completed" and bool(reason)
                )
                if event_type == "render_completed" and not is_failure:
                    done += 1
                    if is_active_policy:
                        active_done += 1
                elif is_failure:
                    failed += 1
                    is_watermark = bool(payload.get("source_mark_unrepairable")) or (
                        "sourcemarkunrepairable" in reason.casefold()
                        or "watermark" in reason.casefold()
                    )
                    reported_category = str(payload.get("failure_kind") or "")
                    category = (
                        reported_category
                        if reported_category in failure_categories
                        else "watermark_removal"
                        if is_watermark
                        else "render"
                    )
                    failure_categories[category] += 1
                    if is_active_policy:
                        active_failed += 1
                        active_failure_categories[category] += 1
                    if latest_failure_at is None or observed_at > latest_failure_at:
                        latest_failure_at = observed_at
                        latest_failure = {
                            "timestamp": observed_at.isoformat(),
                            "category": category,
                            "reason": reason[:500] or "No reason was recorded.",
                        }
                    if is_active_policy and (
                        active_latest_failure_at is None
                        or observed_at > active_latest_failure_at
                    ):
                        active_latest_failure_at = observed_at
                        active_latest_failure = {
                            "timestamp": observed_at.isoformat(),
                            "category": category,
                            "reason": reason[:500] or "No reason was recorded.",
                        }
        attempts = done + failed
        active_attempts = active_done + active_failed
        return {
            "attempts": attempts,
            "failed": failed,
            "failure_share": round(failed / attempts, 3) if attempts else 0.0,
            "window_days": RENDER_OUTCOME_WINDOW_DAYS,
            "failure_categories": failure_categories,
            "latest_failure": latest_failure,
            "active_since": active_since.isoformat() if active_since else None,
            "active_attempts": active_attempts,
            "active_failed": active_failed,
            "active_failure_share": (
                round(active_failed / active_attempts, 3) if active_attempts else 0.0
            ),
            "active_failure_categories": active_failure_categories,
            "active_latest_failure": active_latest_failure,
            "historical_attempts": attempts - active_attempts,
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
                    if path.is_dir()
                    and not path.is_symlink()
                    and path.name != "local"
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
                    if path.is_dir()
                    and not path.is_symlink()
                    and path.name != "local"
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

    @staticmethod
    def _event_timestamp(value: object) -> datetime | None:
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
