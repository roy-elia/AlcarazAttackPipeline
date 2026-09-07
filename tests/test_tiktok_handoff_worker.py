"""Hermetic tests for post-Inbox TikTok status reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from config import Settings
from models import Platform
from services.publish_ledger import PublishLedger
from tiktok_handoff_worker import reconcile_handoffs


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        mock_mode=True,
        publish_ledger_path=tmp_path / "runs" / "publish_ledger.sqlite",
        candidate_queue_path=tmp_path / "runs" / "candidate_queue.sqlite",
        audit_runs_dir=tmp_path / "runs",
        tiktok_draft_route_enabled=True,
        _env_file=None,
    )


def _draft(ledger: PublishLedger) -> None:
    ledger.claim(
        thread_id="draft-thread",
        source_platform=Platform.YOUTUBE_SHORTS,
        source_key="youtube_shorts:source-1",
        destination_platform=Platform.TIKTOK,
        render_id="render-1",
        content_sha256="a" * 64,
    )
    ledger.mark_drafted(
        "draft-thread",
        Platform.TIKTOK,
        "render-1",
        "v_inbox_file~v2.1",
    )


@pytest.mark.asyncio
async def test_worker_promotes_completed_inbox_upload(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    runs_dir = tmp_path / "runs"
    ledger = PublishLedger(settings, runs_dir=runs_dir)
    _draft(ledger)

    class Publisher:
        async def fetch_upload_status(self, publish_id: str) -> dict[str, str]:
            assert publish_id == "v_inbox_file~v2.1"
            return {"status": "PUBLISH_COMPLETE", "post_id": "post-1"}

        async def fetch_post_share_url(self, post_id: str) -> str:
            assert post_id == "post-1"
            return "https://www.tiktok.com/@creator/video/post-1"

    result = await reconcile_handoffs(
        settings,
        runs_dir=runs_dir,
        publisher=Publisher(),
    )

    record = ledger.record_for("draft-thread", Platform.TIKTOK, "render-1")
    assert result == {"checked": 1, "pending": 0, "published": 1, "failed": 0}
    assert record is not None
    assert record["status"] == "success"
    assert record["handoff_status"] == "PUBLISH_COMPLETE"


@pytest.mark.asyncio
async def test_worker_keeps_inbox_delivery_pending(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    runs_dir = tmp_path / "runs"
    ledger = PublishLedger(settings, runs_dir=runs_dir)
    _draft(ledger)

    class Publisher:
        async def fetch_upload_status(self, _publish_id: str) -> dict[str, str]:
            return {"status": "SEND_TO_USER_INBOX"}

    result = await reconcile_handoffs(
        settings,
        runs_dir=runs_dir,
        publisher=Publisher(),
    )

    record = ledger.record_for("draft-thread", Platform.TIKTOK, "render-1")
    assert result == {"checked": 1, "pending": 1, "published": 0, "failed": 0}
    assert record is not None
    assert record["status"] == "drafted"


@pytest.mark.asyncio
async def test_worker_records_provider_failure_for_reconciliation(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    runs_dir = tmp_path / "runs"
    ledger = PublishLedger(settings, runs_dir=runs_dir)
    _draft(ledger)

    class Publisher:
        async def fetch_upload_status(self, _publish_id: str) -> dict[str, str]:
            return {"status": "FAILED", "failure_reason": "video_pull_failed"}

    result = await reconcile_handoffs(
        settings,
        runs_dir=runs_dir,
        publisher=Publisher(),
    )

    record = ledger.record_for("draft-thread", Platform.TIKTOK, "render-1")
    assert result == {"checked": 1, "pending": 0, "published": 0, "failed": 1}
    assert record is not None
    assert record["status"] == "needs_reconciliation"
    assert record["handoff_status"] == "FAILED"
