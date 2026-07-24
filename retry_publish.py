"""Explicitly retry one TikTok/YouTube publication confirmed not to exist."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"

from langgraph.graph import END, START, StateGraph

from graph import retry_publish_node
from models import PipelineState
from services.checkpoint_security import private_sqlite_checkpointer
from services.publish_ledger import PublishLedger
from config import get_settings


DEFAULT_CHECKPOINT_DB = Path(".langgraph_checkpoints.sqlite")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Retry one publication after confirming it was not created."
    )
    parser.add_argument("--thread-id", required=True)
    parser.add_argument("--checkpoint-db", default=str(DEFAULT_CHECKPOINT_DB))
    parser.add_argument("--runs-dir", default="runs")
    parser.add_argument(
        "--confirm-not-published",
        action="store_true",
        help="Required explicit confirmation that the provider did not publish the asset.",
    )
    return parser.parse_args()


def _thread_config(thread_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": thread_id}}


@asynccontextmanager
async def _sqlite_checkpointer(checkpoint_db: Path) -> AsyncIterator[Any]:
    async with private_sqlite_checkpointer(checkpoint_db) as checkpointer:
        yield checkpointer


def _retry_graph() -> Any:
    workflow = StateGraph(PipelineState)
    workflow.add_node("retry_publish", retry_publish_node)
    workflow.add_edge(START, "retry_publish")
    workflow.add_edge("retry_publish", END)
    return workflow.compile()


async def main() -> int:
    args = parse_args()
    if not args.confirm_not_published:
        raise SystemExit(
            "refusing to retry without --confirm-not-published; "
            "check the destination account first"
        )

    runs_dir = Path(args.runs_dir).expanduser().resolve()
    os.environ["AUDIT_RUNS_DIR"] = str(runs_dir)
    os.environ["PUBLISH_LEDGER_PATH"] = str(runs_dir / "publish_ledger.sqlite")
    os.environ["RIGHTS_LEDGER_PATH"] = str(runs_dir / "rights_ledger.sqlite")
    os.environ["QUALITY_BENCHMARK_PATH"] = str(runs_dir / "quality_reviews.sqlite")
    os.environ["REVIEWER_FEEDBACK_PATH"] = str(runs_dir / "reviewer_feedback.sqlite")
    os.environ["RUN_BUDGET_PATH"] = str(runs_dir / "run_budget.sqlite")
    get_settings.cache_clear()
    settings = get_settings()
    thread_id = str(args.thread_id)
    config = _thread_config(thread_id)

    async with _sqlite_checkpointer(Path(args.checkpoint_db).expanduser()) as checkpointer:
        from graph import build_graph

        source_graph = build_graph(checkpointer=checkpointer)
        snapshot = await source_graph.aget_state(config)

    if not snapshot.values:
        raise RuntimeError("no checkpointed state found for this thread")
    state = PipelineState.model_validate(snapshot.values)
    if state.approval_status.value != "approved":
        raise RuntimeError("publication retry requires an approved checkpoint")
    if state.render_output is None:
        raise RuntimeError("publication retry requires a rendered asset")

    ledger = PublishLedger(settings=settings)
    record = ledger.record_for(
        thread_id,
        state.destination_platform,
        state.render_output.render_id,
    )
    if record is None or record.get("status") != "needs_reconciliation":
        raise RuntimeError(
            "no needs_reconciliation ledger record exists for this exact render"
        )
    if record.get("content_sha256") != state.render_output.content_sha256:
        raise RuntimeError("ledger digest does not match the checkpointed render")

    result = await _retry_graph().ainvoke(
        state.model_dump(mode="json", exclude_computed_fields=True),
        config=config,
    )
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
