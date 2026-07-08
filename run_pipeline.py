"""CLI runner for starting the Alcaraz Attack LangGraph workflow."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

from graph import build_graph
from models import PipelineStage, PipelineState, Platform
from services.audit import AuditService


DEFAULT_CHECKPOINT_DB = Path(".langgraph_checkpoints.sqlite")
DEFAULT_RUNS_DIR = Path("runs")


def parse_args() -> argparse.Namespace:
    """Parse runner CLI arguments."""

    parser = argparse.ArgumentParser(description="Start the video pipeline graph.")
    parser.add_argument(
        "--accounts",
        nargs="+",
        required=True,
        help="Target AEP account usernames. Comma-separated values are also accepted.",
    )
    parser.add_argument(
        "--platform",
        choices=[platform.value for platform in Platform],
        default=Platform.YOUTUBE_SHORTS.value,
        help="Primary publishing platform for this run.",
    )
    parser.add_argument(
        "--thread-id",
        default=None,
        help="LangGraph thread ID. Defaults to a generated UUID.",
    )
    parser.add_argument(
        "--checkpoint-db",
        default=str(DEFAULT_CHECKPOINT_DB),
        help="SQLite checkpoint path shared with approval_worker.py.",
    )
    parser.add_argument(
        "--runs-dir",
        default=str(DEFAULT_RUNS_DIR),
        help="Directory for small run metadata JSON files.",
    )
    return parser.parse_args()


async def main() -> None:
    """Start the graph and stop cleanly when it reaches the approval interrupt."""

    args = parse_args()
    thread_id = args.thread_id or uuid4().hex
    checkpoint_db = Path(args.checkpoint_db)
    runs_dir = Path(args.runs_dir)
    target_accounts = _normalize_accounts(args.accounts)
    initial_state = PipelineState(
        target_platform=Platform(args.platform),
        target_accounts=target_accounts,
    )
    config = _thread_config(thread_id)
    audit = AuditService(runs_dir=runs_dir)
    audit.record_event(
        thread_id=thread_id,
        event_type="pipeline_started",
        stage=PipelineStage.DISCOVERY.value,
        payload={
            "target_platform": args.platform,
            "target_accounts": target_accounts,
            "checkpoint_db": str(checkpoint_db),
        },
        state=initial_state,
    )

    async with _sqlite_checkpointer(checkpoint_db) as checkpointer:
        app = build_graph(checkpointer=checkpointer)
        result = await app.ainvoke(initial_state.model_dump(mode="json"), config=config)

    run_metadata = {
        "thread_id": thread_id,
        "checkpoint_db": str(checkpoint_db),
        "target_platform": args.platform,
        "target_accounts": target_accounts,
        "interrupted": "__interrupt__" in result,
        "interrupt": _interrupt_payload(result),
    }
    audit.write_run_metadata(thread_id, run_metadata)
    if run_metadata["interrupted"]:
        audit.record_event(
            thread_id=thread_id,
            event_type="approval_interrupted",
            stage=PipelineStage.AWAITING_APPROVAL.value,
            payload=run_metadata["interrupt"],
            state=_state_payload_from_graph_result(result),
        )
    else:
        audit.record_event(
            thread_id=thread_id,
            event_type="pipeline_completed",
            stage=str(result.get("current_stage", "")),
            payload={"completed_without_interrupt": True},
            state=_state_payload_from_graph_result(result),
        )

    print(json.dumps(run_metadata, indent=2, default=str))
    if run_metadata["interrupted"]:
        print(
            "\nGraph is paused for human approval. Resume it with:\n"
            f"python approval_worker.py --thread-id {thread_id} "
            f"--checkpoint-db {checkpoint_db} --runs-dir {runs_dir}"
        )


@asynccontextmanager
async def _sqlite_checkpointer(checkpoint_db: Path) -> AsyncIterator[Any]:
    """Create a persistent async SQLite checkpointer for cross-process resume."""

    os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
    try:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    except ImportError as exc:
        raise RuntimeError(
            "Persistent CLI runs require langgraph-checkpoint-sqlite. "
            "Install dependencies with `pip install -r requirements.txt`."
        ) from exc

    checkpoint_db.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_db)) as checkpointer:
        yield checkpointer


def _normalize_accounts(raw_accounts: list[str]) -> list[str]:
    accounts: list[str] = []
    for raw_account in raw_accounts:
        accounts.extend(
            account.strip()
            for account in raw_account.split(",")
            if account.strip()
        )
    if not accounts:
        raise ValueError("at least one target account is required")
    return accounts


def _thread_config(thread_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": thread_id}}


def _interrupt_payload(result: dict[str, Any]) -> Any:
    interrupts = result.get("__interrupt__")
    if not interrupts:
        return None
    interrupt = interrupts[0]
    return getattr(interrupt, "value", interrupt)


def _state_payload_from_graph_result(result: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in result.items() if key != "__interrupt__"}


if __name__ == "__main__":
    asyncio.run(main())
