"""Hermetic tests for the pipeline runner's termination and settlement paths."""

from __future__ import annotations

import os
import signal
import time
from decimal import Decimal

import pytest

import run_pipeline
from config import Settings
from services.audit import AuditService


def test_sigterm_handler_routes_through_the_budget_commit() -> None:
    # A scheduler stop must unwind through main's ``finally`` so the reservation
    # is settled instead of leaking a render slot for the rest of the day.
    with pytest.raises(KeyboardInterrupt):
        run_pipeline._raise_keyboard_interrupt(signal.SIGTERM, None)


def test_actual_budget_releases_scraper_spend_when_no_paid_request_ran() -> None:
    reserved = run_pipeline.BudgetAmounts(
        scraper_usd=Decimal("0.50"),
        scraper_runs=1,
        renders=1,
    )

    actual = run_pipeline._actual_budget_amounts(
        reserved,
        {"paid_scrape_started": False, "render_output": {"render_id": "render-1"}},
    )

    assert actual == run_pipeline.BudgetAmounts(
        scraper_usd=Decimal("0"),
        scraper_runs=0,
        renders=1,
    )


def test_actual_budget_commits_scraper_spend_when_the_graph_is_silent() -> None:
    reserved = run_pipeline.BudgetAmounts(
        scraper_usd=Decimal("0.50"),
        scraper_runs=1,
        renders=1,
    )

    unknown = run_pipeline._actual_budget_amounts(reserved, {"render_output": None})
    started = run_pipeline._actual_budget_amounts(
        reserved,
        {"paid_scrape_started": True, "render_output": None},
    )

    assert unknown.scraper_usd == Decimal("0.50")
    assert unknown.scraper_runs == 1
    assert started.scraper_usd == Decimal("0.50")


def test_startup_maintenance_reclaims_render_bytes_and_rotates_logs(tmp_path) -> None:
    runs_dir = tmp_path / "runs"
    render_dir = tmp_path / "renders"
    runs_dir.mkdir()
    settings = Settings(
        mock_mode=True,
        audit_runs_dir=runs_dir,
        candidate_queue_path=runs_dir / "candidate_queue.sqlite",
        render_output_dir=render_dir,
        render_output_retention_days=3,
        audit_max_file_bytes=64 * 1024,
        _env_file=None,
    )
    abandoned = render_dir / "old-thread" / "remotion-abandoned"
    abandoned.mkdir(parents=True)
    (abandoned / "remotion-abandoned.mp4").write_bytes(b"video")
    expired = time.time() - 30 * 86_400
    os.utime(abandoned, (expired, expired))
    oversized = runs_dir / "com.alcarazattack.pipeline.stderr.log"
    oversized.write_bytes(b"e" * (70 * 1024))

    maintenance = run_pipeline._startup_maintenance(
        AuditService(settings=settings, runs_dir=runs_dir),
        settings,
        runs_dir=runs_dir,
    )

    assert maintenance["expired_render_directories"] == 1
    assert maintenance["rotated_worker_logs"] == 1
    assert maintenance["expired_run_directories"] == 0
    assert maintenance["render_output_free_bytes"] > 0
    assert not abandoned.exists()
    assert oversized.stat().st_size == 0
