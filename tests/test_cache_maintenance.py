"""Storage-retention tests for local TTL caches."""

from __future__ import annotations

import os
import time

from config import Settings
from services.cache_maintenance import CacheMaintenanceService


def test_prunes_expired_payloads_but_preserves_fresh_files_and_locks(tmp_path) -> None:
    source_dir = tmp_path / "sources"
    scraper_dir = tmp_path / "scraper"
    source_dir.mkdir()
    scraper_dir.mkdir()
    stale_source = source_dir / "stale.mp4"
    fresh_source = source_dir / "fresh.mp4"
    lock_file = source_dir / "stale.lock"
    stale_scrape = scraper_dir / "stale.json"
    for path in (stale_source, fresh_source, lock_file, stale_scrape):
        path.write_bytes(b"x")
    old_time = time.time() - 60
    os.utime(stale_source, (old_time, old_time))
    os.utime(lock_file, (old_time, old_time))
    os.utime(stale_scrape, (old_time, old_time))

    settings = Settings(
        mock_mode=True,
        source_cache_dir=source_dir,
        scraper_cache_dir=scraper_dir,
        source_cache_ttl_seconds=10,
        scraper_cache_ttl_seconds=10,
        _env_file=None,
    )
    result = CacheMaintenanceService(settings=settings).prune_expired()

    assert result == {"source_files": 1, "scraper_files": 1}
    assert not stale_source.exists()
    assert not stale_scrape.exists()
    assert fresh_source.exists()
    assert lock_file.exists()
