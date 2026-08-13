"""Storage-retention tests for local TTL caches."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import fcntl

import services.cache_maintenance as cache_maintenance
from config import Settings
from models import Platform
from services.audit import AuditService
from services.cache_maintenance import CacheMaintenanceService
from services.candidate_queue import CandidateQueue


def test_prunes_expired_payloads_and_their_companion_locks(tmp_path) -> None:
    source_dir = tmp_path / "sources"
    preview_dir = tmp_path / "previews"
    analysis_dir = tmp_path / "analysis"
    scraper_dir = tmp_path / "scraper"
    source_dir.mkdir()
    preview_dir.mkdir()
    analysis_dir.mkdir()
    scraper_dir.mkdir()
    stale_source = source_dir / "stale.mp4"
    stale_preview = preview_dir / "stale.mp4"
    fresh_source = source_dir / "fresh.mp4"
    lock_file = source_dir / "stale.lock"
    fresh_lock_file = source_dir / "fresh.lock"
    stale_scrape = scraper_dir / "stale.json"
    stale_analysis = analysis_dir / "stale.json"
    for path in (
        stale_source,
        stale_preview,
        fresh_source,
        lock_file,
        fresh_lock_file,
        stale_scrape,
        stale_analysis,
    ):
        path.write_bytes(b"x")
    old_time = time.time() - 60
    os.utime(stale_source, (old_time, old_time))
    os.utime(stale_preview, (old_time, old_time))
    os.utime(lock_file, (old_time, old_time))
    os.utime(fresh_lock_file, (old_time, old_time))
    os.utime(stale_scrape, (old_time, old_time))
    os.utime(stale_analysis, (old_time, old_time))

    settings = Settings(
        mock_mode=True,
        source_cache_dir=source_dir,
        source_preview_cache_dir=preview_dir,
        source_analysis_cache_dir=analysis_dir,
        scraper_cache_dir=scraper_dir,
        source_cache_ttl_seconds=10,
        source_preview_cache_ttl_seconds=10,
        source_analysis_cache_ttl_seconds=10,
        scraper_cache_ttl_seconds=10,
        _env_file=None,
    )
    result = CacheMaintenanceService(settings=settings).prune_expired()

    assert result == {
        "source_preview_files": 1,
        "source_files": 1,
        "source_analysis_files": 1,
        "scraper_files": 1,
    }
    assert not stale_source.exists()
    assert not stale_preview.exists()
    assert not stale_scrape.exists()
    assert not stale_analysis.exists()
    assert fresh_source.exists()
    # The per-entry lock only guards its own payload, so it goes with it instead
    # of accumulating one file per cache entry forever.
    assert not lock_file.exists()
    assert fresh_lock_file.exists()


def test_pruning_skips_payload_held_by_an_active_consumer(tmp_path) -> None:
    payload = tmp_path / "source.mp4"
    payload.write_bytes(b"video")
    old_time = time.time() - 60
    os.utime(payload, (old_time, old_time))
    lock_path = payload.with_suffix(".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        removed = CacheMaintenanceService._prune_directory(
            tmp_path,
            ttl_seconds=10,
            suffixes={".mp4"},
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    assert removed == 0
    assert payload.exists()
    assert lock_path.exists()


def _media_settings(tmp_path, render_dir) -> Settings:
    return Settings(
        mock_mode=True,
        audit_runs_dir=tmp_path / "runs",
        candidate_queue_path=tmp_path / "runs" / "candidate_queue.sqlite",
        render_output_dir=render_dir,
        render_output_retention_days=3,
        _env_file=None,
    )


def _aged_render_dir(parent, name: str, *, age_days: float) -> Path:
    render_dir = parent / name
    render_dir.mkdir(parents=True)
    (render_dir / f"{name}.mp4").write_bytes(b"video")
    old_time = time.time() - age_days * 86_400
    os.utime(render_dir, (old_time, old_time))
    return render_dir


def test_render_sweep_keeps_bytes_owed_to_a_queued_candidate(tmp_path) -> None:
    render_dir = tmp_path / "renders"
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True)
    settings = _media_settings(tmp_path, render_dir)
    queue = CandidateQueue(settings, runs_dir=runs_dir)
    queue.enqueue(
        thread_id="queued-thread",
        source_platform=Platform.TIKTOK,
        source_key="tiktok:queued",
        destination_platform=Platform.YOUTUBE_SHORTS,
        render_id="remotion-queued",
        content_sha256="a" * 64,
        approval_sha256="b" * 64,
        checkpoint_db=tmp_path / "checkpoints.sqlite",
        runs_dir=runs_dir,
        review_message_id=None,
    )
    queued = _aged_render_dir(
        render_dir / "queued-thread",
        "remotion-queued",
        age_days=30,
    )
    abandoned = _aged_render_dir(
        render_dir / "other-thread",
        "mock-render-old",
        age_days=30,
    )
    fresh = _aged_render_dir(
        render_dir / "other-thread",
        "remotion-fresh",
        age_days=0,
    )

    result = CacheMaintenanceService(settings=settings).prune_expired_media(
        runs_dir=runs_dir
    )

    assert result["expired_render_directories"] == 1
    assert result["render_output_free_bytes"] > 0
    assert queued.exists()
    assert fresh.exists()
    assert not abandoned.exists()


def test_render_sweep_never_touches_the_audit_tree(tmp_path) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    settings = _media_settings(tmp_path, runs_dir)
    audit = AuditService(settings, runs_dir=runs_dir)
    audit.record_event("audit-thread", "pipeline_started")
    audit_run_dir = audit.runs_dir / "audit-thread"
    old_time = time.time() - 30 * 86_400
    os.utime(audit_run_dir, (old_time, old_time))

    removed = CacheMaintenanceService(settings=settings)._prune_render_outputs(
        runs_dir
    )

    assert removed == 0
    assert (audit_run_dir / "events.jsonl").exists()


def test_render_sweep_fails_closed_when_the_queue_cannot_be_read(
    tmp_path,
    monkeypatch,
) -> None:
    render_dir = tmp_path / "renders"
    settings = _media_settings(tmp_path, render_dir)
    abandoned = _aged_render_dir(
        render_dir / "other-thread",
        "remotion-old",
        age_days=30,
    )

    def _explode(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(cache_maintenance.CandidateQueue, "__init__", _explode)

    removed = CacheMaintenanceService(settings=settings)._prune_render_outputs(None)

    assert removed == 0
    assert abandoned.exists()


def test_idle_approval_locks_are_reclaimed_but_held_locks_survive(tmp_path) -> None:
    runs_dir = tmp_path / "runs"
    lock_root = runs_dir / ".locks"
    lock_root.mkdir(parents=True)
    settings = _media_settings(tmp_path, tmp_path / "renders")
    idle = lock_root / f"{'a' * 64}.approval.lock"
    held = lock_root / f"{'b' * 64}.approval.lock"
    recent = lock_root / f"{'c' * 64}.approval.lock"
    for path in (idle, held, recent):
        path.touch(mode=0o600)
    old_time = time.time() - 30 * 86_400
    os.utime(idle, (old_time, old_time))
    os.utime(held, (old_time, old_time))

    fd = os.open(held, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        removed = CacheMaintenanceService(settings=settings)._prune_approval_locks(
            runs_dir
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    assert removed == 1
    assert not idle.exists()
    assert held.exists()
    assert recent.exists()


def test_the_sweep_removes_the_thread_directory_it_just_emptied(tmp_path) -> None:
    """Only the render directory was collected, never its parent.

    Each cycle leaves one more empty thread directory behind; 66 had built up
    on the live machine. They cost almost no space, but they make the run root
    unreadable and they hide the directories that do still hold bytes.
    """

    render_dir = tmp_path / "renders"
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True)
    settings = _media_settings(tmp_path, render_dir)

    emptied = _aged_render_dir(render_dir / "spent-thread", "remotion-old", age_days=30)
    # A sibling that keeps something the sweep may not take.
    kept_parent = render_dir / "mixed-thread"
    _aged_render_dir(kept_parent, "remotion-also-old", age_days=30)
    (kept_parent / "operator-notes.txt").write_text("keep me", encoding="utf-8")

    CacheMaintenanceService(settings=settings).prune_expired_media(runs_dir=runs_dir)

    assert not emptied.exists()
    assert not emptied.parent.exists(), "the emptied thread directory should go too"
    assert kept_parent.exists(), "a thread directory still holding data must survive"
    assert (kept_parent / "operator-notes.txt").exists()
