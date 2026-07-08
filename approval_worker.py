"""Telegram approval worker that resumes a paused LangGraph thread."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from langgraph.types import Command

from graph import build_graph
from services.telegram import HumanApprovalService
from services.audit import AuditService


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
    config = _thread_config(args.thread_id)
    audit = AuditService(runs_dir=Path(args.runs_dir))

    async with _sqlite_checkpointer(Path(args.checkpoint_db)) as checkpointer:
        app = build_graph(checkpointer=checkpointer)
        interrupt_payload = await _pending_interrupt_payload(app, config)

        output_path = str(interrupt_payload["output_path"])
        brief_summary = str(interrupt_payload.get("brief_summary") or "")

        async with HumanApprovalService() as approval_service:
            approved = await approval_service.send_for_approval(
                video_path=output_path,
                brief_summary=brief_summary,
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
        result = await app.ainvoke(
            Command(resume={"approved": approved}),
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
                "result": _json_safe(result),
            },
            indent=2,
            default=str,
        )
    )


@asynccontextmanager
async def _sqlite_checkpointer(checkpoint_db: Path) -> AsyncIterator[Any]:
    """Create a persistent async SQLite checkpointer for cross-process resume."""

    os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
    try:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    except ImportError as exc:
        raise RuntimeError(
            "Persistent approval resume requires langgraph-checkpoint-sqlite. "
            "Install dependencies with `pip install -r requirements.txt`."
        ) from exc

    checkpoint_db.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_db)) as checkpointer:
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
    return payload


def _thread_config(thread_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": thread_id}}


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
