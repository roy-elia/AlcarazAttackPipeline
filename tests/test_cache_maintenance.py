"""Storage-retention tests for local TTL caches."""

from __future__ import annotations

import os
import time

import fcntl

from config import Settings
from services.cache_maintenance import CacheMaintenanceService


def test_prunes_expired_payloads_but_preserves_fresh_files_and_locks(tmp_path) -> None:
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
    stale_scrape = scraper_dir / "stale.json"
    stale_analysis = analysis_dir / "stale.json"
    for path in (
        stale_source,
        stale_preview,
        fresh_source,
        lock_file,
        stale_scrape,
        stale_analysis,
    ):
        path.write_bytes(b"x")
    old_time = time.time() - 60
    os.utime(stale_source, (old_time, old_time))
    os.utime(stale_preview, (old_time, old_time))
    os.utime(lock_file, (old_time, old_time))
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
    assert lock_file.exists()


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
