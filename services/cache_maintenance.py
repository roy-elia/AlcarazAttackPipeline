"""Bounded cleanup for private scraper and acquired-media TTL caches."""

from __future__ import annotations

import time
from pathlib import Path

from config import Settings, get_settings


class CacheMaintenanceService:
    """Remove expired cache payloads without touching active lock files."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def prune_expired(self) -> dict[str, int]:
        return {
            "source_files": self._prune_directory(
                self.settings.source_cache_dir,
                ttl_seconds=self.settings.source_cache_ttl_seconds,
                suffixes={".mp4"},
            ),
            "scraper_files": self._prune_directory(
                self.settings.scraper_cache_dir,
                ttl_seconds=self.settings.scraper_cache_ttl_seconds,
                suffixes={".json"},
            ),
        }

    @staticmethod
    def _prune_directory(
        directory: Path,
        *,
        ttl_seconds: int,
        suffixes: set[str],
    ) -> int:
        raw_directory = directory.expanduser()
        if raw_directory.is_symlink():
            raise ValueError("cache directory must not be a symlink")
        resolved = raw_directory.resolve()
        if not resolved.exists():
            return 0
        cutoff = time.time() - max(0, ttl_seconds)
        removed = 0
        for candidate in resolved.iterdir():
            if (
                candidate.is_symlink()
                or not candidate.is_file()
                or candidate.suffix.casefold() not in suffixes
                or candidate.stat().st_mtime >= cutoff
            ):
                continue
            candidate.unlink()
            removed += 1
        return removed
