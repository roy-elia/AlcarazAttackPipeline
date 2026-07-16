"""Bounded cleanup for private scraper and acquired-media TTL caches."""

from __future__ import annotations

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from config import Settings, get_settings


class CacheMaintenanceService:
    """Remove expired cache payloads without touching active lock files."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def prune_expired(self) -> dict[str, int]:
        return {
            "source_preview_files": self._prune_directory(
                self.settings.source_preview_cache_dir,
                ttl_seconds=self.settings.source_preview_cache_ttl_seconds,
                suffixes={".mp4"},
            ),
            "source_files": self._prune_directory(
                self.settings.source_cache_dir,
                ttl_seconds=self.settings.source_cache_ttl_seconds,
                suffixes={".approved", ".mp4"},
            ),
            "source_analysis_files": self._prune_directory(
                self.settings.source_analysis_cache_dir,
                ttl_seconds=self.settings.source_analysis_cache_ttl_seconds,
                suffixes={".json"},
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
            with CacheMaintenanceService._entry_lock(candidate) as acquired:
                if not acquired:
                    continue
                try:
                    if (
                        candidate.is_symlink()
                        or not candidate.is_file()
                        or candidate.stat().st_mtime >= cutoff
                    ):
                        continue
                    candidate.unlink()
                    removed += 1
                except FileNotFoundError:
                    continue
        return removed

    @staticmethod
    @contextmanager
    def _entry_lock(candidate: Path) -> Iterator[bool]:
        """Acquire the same per-entry lock used by scraper and media caches."""

        lock_path = candidate.with_suffix(".lock")
        if lock_path.is_symlink():
            yield False
            return
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(lock_path, flags, 0o600)
        except OSError:
            yield False
            return
        acquired = False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError:
                pass
            yield acquired
        finally:
            if acquired:
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
