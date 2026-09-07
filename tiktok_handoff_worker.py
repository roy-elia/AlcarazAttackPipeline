"""Reconcile TikTok Inbox uploads with their eventual provider outcome."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any, Sequence

from config import Settings, get_settings
from models import PipelineStage
from services.audit import AuditService
from services.candidate_queue import CandidateQueue
from services.publish_ledger import PublishLedger
from services.publisher import TikTokPublisher


async def reconcile_handoffs(
    settings: Settings,
    *,
    runs_dir: Path,
    limit: int = 100,
    publisher: Any | None = None,
) -> dict[str, int]:
    """Poll each pending handoff once and persist only terminal provider facts."""

    counts = {"checked": 0, "pending": 0, "published": 0, "failed": 0}
    ledger = PublishLedger(settings, runs_dir=runs_dir)
    records = ledger.drafted_publications(limit=limit)
    if not records:
        return counts
    if publisher is None:
        async with TikTokPublisher(settings=settings) as live_publisher:
            return await reconcile_handoffs(
                settings,
                runs_dir=runs_dir,
                limit=limit,
                publisher=live_publisher,
            )

    queue = CandidateQueue(settings, runs_dir=runs_dir)
    audit = AuditService(settings, runs_dir=runs_dir)
    for record in records:
        publish_id = str(record.get("publication_id") or "")
        thread_id = str(record.get("thread_id") or "")
        render_id = str(record.get("render_id") or "")
        if not publish_id or not thread_id or not render_id:
            continue
        status_result = await publisher.fetch_upload_status(publish_id)
        status = str(status_result.get("status") or "").upper()
        counts["checked"] += 1
        if status == "PUBLISH_COMPLETE":
            post_id = status_result.get("post_id")
            share_url = None
            if post_id:
                try:
                    share_url = await publisher.fetch_post_share_url(str(post_id))
                except Exception:  # noqa: BLE001 - completion remains a provider fact
                    share_url = None
            if ledger.record_draft_handoff_status(
                thread_id=thread_id,
                render_id=render_id,
                publish_id=publish_id,
                handoff_status=status,
                post_id=str(post_id) if post_id else None,
                share_url=share_url,
            ):
                queue.mark_inbox_published(thread_id)
                counts["published"] += 1
                audit.record_event(
                    thread_id,
                    "tiktok_handoff_published",
                    stage=PipelineStage.PUBLISHED.value,
                    payload={"has_public_post_id": bool(post_id)},
                )
        elif status == "FAILED":
            reason = str(status_result.get("failure_reason") or "unknown")
            if ledger.record_draft_handoff_status(
                thread_id=thread_id,
                render_id=render_id,
                publish_id=publish_id,
                handoff_status=status,
                failure_reason=reason,
            ):
                queue.mark_inbox_failed(thread_id, reason)
                counts["failed"] += 1
                audit.record_event(
                    thread_id,
                    "tiktok_handoff_failed",
                    stage=PipelineStage.FAILED.value,
                    payload={"reason": reason},
                )
        else:
            ledger.record_draft_handoff_status(
                thread_id=thread_id,
                render_id=render_id,
                publish_id=publish_id,
                handoff_status="SEND_TO_USER_INBOX",
            )
            counts["pending"] += 1
    return counts


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Refresh final outcomes for TikTok Inbox uploads."
    )
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 1_000:
        parser.error("--limit must be between 1 and 1000")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    if settings.use_mock_publisher or not settings.tiktok_draft_route_enabled:
        print(json.dumps({"skipped": "tiktok_inbox_handoff_inactive"}))
        return 0
    result = asyncio.run(
        reconcile_handoffs(settings, runs_dir=args.runs_dir.resolve(), limit=args.limit)
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
