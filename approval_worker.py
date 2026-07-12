"""Telegram approval worker that resumes a paused LangGraph thread."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"

from langgraph.types import Command

from graph import build_graph
from config import get_settings
from services.telegram import HumanApprovalService
from services.audit import AuditService
from services.checkpoint_security import private_sqlite_checkpointer
from services.quality_benchmark import (
    ComponentScore,
    QualityBenchmarkStore,
    QualityComponent,
    QualityReview,
    RejectionCode,
    RejectionReason,
    ReviewDecision,
    SourceExample,
)


DEFAULT_CHECKPOINT_DB = Path(".langgraph_checkpoints.sqlite")


def parse_args() -> argparse.Namespace:
    """Parse approval worker CLI arguments."""

    parser = argparse.ArgumentParser(
        description="Send the pending render to Telegram and resume the graph."
    )
    parser.add_argument(
        "--thread-id",
        required=True,
        help="LangGraph thread ID printed by run_pipeline.py.",
    )
    parser.add_argument(
        "--checkpoint-db",
        default=str(DEFAULT_CHECKPOINT_DB),
        help="SQLite checkpoint path used by run_pipeline.py.",
    )
    parser.add_argument(
        "--runs-dir",
        default="runs",
        help="Directory for per-thread audit artifacts.",
    )
    return parser.parse_args()


async def main() -> None:
    """Read the pending interrupt, request approval, and resume the graph."""

    args = parse_args()
    os.environ["AUDIT_RUNS_DIR"] = str(Path(args.runs_dir))
    os.environ["PUBLISH_LEDGER_PATH"] = str(
        Path(args.runs_dir) / "publish_ledger.sqlite"
    )
    os.environ["RIGHTS_LEDGER_PATH"] = str(
        Path(args.runs_dir) / "rights_ledger.sqlite"
    )
    os.environ["QUALITY_BENCHMARK_PATH"] = str(
        Path(args.runs_dir) / "quality_reviews.sqlite"
    )
    get_settings.cache_clear()
    _bootstrap_oauth_token_store()
    config = _thread_config(args.thread_id)
    audit = AuditService(runs_dir=Path(args.runs_dir))

    async with _sqlite_checkpointer(Path(args.checkpoint_db)) as checkpointer:
        app = build_graph(checkpointer=checkpointer)
        interrupt_payload = await _pending_interrupt_payload(app, config)

        output_path = str(interrupt_payload["output_path"])
        content_sha256 = str(interrupt_payload.get("content_sha256") or "")
        if len(content_sha256) != 64:
            raise ValueError("approval interrupt payload is missing content_sha256")
        approval_sha256 = str(interrupt_payload.get("approval_sha256") or "")
        if len(approval_sha256) != 64:
            raise ValueError("approval interrupt payload is missing approval_sha256")
        brief_summary = str(interrupt_payload.get("brief_summary") or "")

        async with HumanApprovalService() as approval_service:
            approved = await approval_service.send_for_approval(
                video_path=output_path,
                brief_summary=brief_summary,
                expected_sha256=content_sha256,
            )

        audit.record_event(
            thread_id=args.thread_id,
            event_type="approval_worker_decision",
            stage="approved" if approved else "rejected",
            payload={
                "approved": approved,
                "interrupt": interrupt_payload,
            },
        )
        _record_quality_review(interrupt_payload, approved, audit, args.thread_id)
        result = await app.ainvoke(
            Command(
                resume={
                    "approved": approved,
                    "content_sha256": content_sha256,
                    "approval_sha256": approval_sha256,
                }
            ),
            config=config,
        )

    audit.record_event(
        thread_id=args.thread_id,
        event_type="pipeline_completed",
        stage=str(result.get("current_stage", "")),
        payload={"approved": approved},
        state=result,
    )

    print(
        json.dumps(
            {
                "thread_id": args.thread_id,
                "approved": approved,
                "current_stage": str(result.get("current_stage", "")),
                "published_urls": _json_safe(result.get("published_urls", {})),
            },
            indent=2,
            default=str,
        )
    )


def _bootstrap_oauth_token_store() -> None:
    """Seed the private OAuth token store from env once, without logging secrets."""
    settings = get_settings()
    if not settings.oauth_refresh_enabled or settings.use_mock_publisher:
        return
    from services.oauth_tokens import (
        OAuthTokenStore,
        bootstrap_tokens_from_environment,
    )
    bootstrap_tokens_from_environment(OAuthTokenStore(settings.oauth_token_store_path))


@asynccontextmanager
async def _sqlite_checkpointer(checkpoint_db: Path) -> AsyncIterator[Any]:
    """Create a persistent async SQLite checkpointer for cross-process resume."""

    if os.environ.get("LANGGRAPH_STRICT_MSGPACK") != "true":
        raise RuntimeError("strict LangGraph checkpoint deserialization is required")
    async with private_sqlite_checkpointer(checkpoint_db) as checkpointer:
        yield checkpointer


async def _pending_interrupt_payload(app: Any, config: dict[str, Any]) -> dict[str, Any]:
    """Return the JSON-safe payload from the paused human approval interrupt."""

    if hasattr(app, "aget_state"):
        snapshot = await app.aget_state(config)
    else:
        snapshot = app.get_state(config)

    interrupts = getattr(snapshot, "interrupts", None) or ()
    if not interrupts:
        raise RuntimeError("no pending interrupt found for this thread_id")

    interrupt = interrupts[0]
    payload = getattr(interrupt, "value", interrupt)
    if not isinstance(payload, dict):
        raise ValueError("approval interrupt payload must be a dictionary")
    if "output_path" not in payload:
        if "url" in payload:
            raise ValueError(
                "stale approval interrupt from a pre-migration render (has 'url', not "
                "'output_path'); complete or discard that thread and re-run the pipeline"
            )
        raise ValueError("approval interrupt payload is missing output_path")
    if "content_sha256" not in payload:
        raise ValueError("approval interrupt payload is missing content_sha256")
    return payload


def _thread_config(thread_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": thread_id}}


def _record_quality_review(
    interrupt_payload: dict[str, Any],
    approved: bool,
    audit: AuditService,
    thread_id: str,
) -> None:
    """Persist a bounded calibration example without blocking graph resume."""

    context = interrupt_payload.get("quality_context")
    if not isinstance(context, dict):
        return
    score_payload = context.get("scores")
    if not isinstance(score_payload, dict) or not score_payload:
        return
    try:
        scores = tuple(
            ComponentScore(QualityComponent(str(component)), float(score))
            for component, score in score_payload.items()
        )
        decision = ReviewDecision.APPROVED if approved else ReviewDecision.REJECTED
        reasons = () if approved else (
            RejectionReason(
                RejectionCode.OTHER,
                detail="Human reviewer rejected the final edit; classify via review_quality.py.",
            ),
        )
        published_at = context.get("published_at")
        settings = get_settings()
        store = QualityBenchmarkStore(
            settings.quality_benchmark_path,
            max_examples=settings.quality_benchmark_max_examples,
            retention_days=settings.quality_benchmark_retention_days,
        )
        store.record(
            QualityReview(
                source=SourceExample(
                    platform=str(context["platform"]),
                    source_id=context.get("source_id"),
                    source_url=context.get("source_url"),
                    origin_account=context.get("origin_account"),
                    published_at=(
                        __import__("datetime").datetime.fromisoformat(published_at)
                        if isinstance(published_at, str) and published_at
                        else None
                    ),
                    duration_seconds=context.get("duration_seconds"),
                    view_count=context.get("view_count"),
                ),
                decision=decision,
                scores=scores,
                rejection_reasons=reasons,
            )
        )
    except Exception as exc:  # noqa: BLE001 - calibration must not block a reviewed run
        audit.record_event(
            thread_id=thread_id,
            event_type="quality_review_record_failed",
            stage="approved" if approved else "rejected",
            payload={"error_type": exc.__class__.__name__},
        )


def _json_safe(value: Any) -> Any:
    """Convert common Pydantic and enum values for CLI JSON output."""

    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [_json_safe(item) for item in value]
    return value


if __name__ == "__main__":
    asyncio.run(main())
