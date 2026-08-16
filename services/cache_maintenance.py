"""Bounded cleanup for private scraper, acquired-media and render TTL caches."""

from __future__ import annotations

import fcntl
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from config import Settings, get_settings
from services.audit import safe_thread_component
from services.candidate_queue import CandidateQueue


RENDER_OUTPUT_PREFIXES = ("remotion-", "mock-render-")
APPROVAL_LOCK_SUFFIX = ".approval.lock"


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

    def prune_expired_media(self, *, runs_dir: Path | None = None) -> dict[str, int]:
        """Reclaim rendered bytes and stale locks that live outside the TTL caches."""

        return {
            "expired_render_directories": self._prune_render_outputs(runs_dir),
            "stale_approval_locks": self._prune_approval_locks(runs_dir),
            "render_output_free_bytes": self._free_bytes(
                self.settings.render_output_dir
            ),
        }

    def _prune_render_outputs(self, runs_dir: Path | None) -> int:
        """Delete aged render directories whose thread owes no publication.

        The sweep only walks ``render_output_dir/<thread>/<render id>/`` because
        a render directory sitting at the root carries no thread, and therefore
        cannot be proven unreferenced. The audit tree is a dotted sibling with a
        much longer retention, so it is skipped along with every other dotfile.
        """

        raw_root = self.settings.render_output_dir.expanduser()
        if raw_root.is_symlink():
            raise ValueError("render output directory must not be a symlink")
        if not raw_root.exists():
            return 0
        root = raw_root.resolve()
        try:
            # The publication workers bind the queue to the run directory, so the
            # sweep has to read the very same file rather than the default path.
            queue = CandidateQueue(self.settings, runs_dir=runs_dir)
            protected = {
                safe_thread_component(thread_id)
                for thread_id in queue.active_thread_ids()
            }
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            # Fail closed: without the queue nothing proves a candidate's bytes
            # are unreferenced, so keep every render until it can be read.
            return 0
        retention_days = max(0, self.settings.render_output_retention_days)
        cutoff = time.time() - retention_days * 86_400
        removed = 0
        for thread_dir in root.iterdir():
            if (
                thread_dir.name.startswith(".")
                or thread_dir.is_symlink()
                or not thread_dir.is_dir()
                or thread_dir.name in protected
            ):
                continue
            for candidate in thread_dir.iterdir():
                if (
                    candidate.is_symlink()
                    or not candidate.is_dir()
                    or not candidate.name.startswith(RENDER_OUTPUT_PREFIXES)
                    or candidate.stat().st_mtime >= cutoff
                ):
                    continue
                shutil.rmtree(candidate)
                removed += 1
            # Once its last render is gone the thread directory is the sweep's
            # own leftover. rmdir refuses a directory that still holds
            # anything, so a thread keeping bytes the sweep may not take
            # survives without needing a second check.
            try:
                thread_dir.rmdir()
            except OSError:
                pass
        return removed

    def _prune_approval_locks(self, runs_dir: Path | None) -> int:
        """Remove long-idle per-thread approval locks that nothing holds.

        The lock is only claimed with LOCK_NB, so an approval in flight always
        keeps its file. A worker that opened the path but has not yet flocked it
        would end up on the unlinked inode, so the age gate is the full render
        retention rather than a short idle window.
        """

        raw_root = (runs_dir or self.settings.audit_runs_dir).expanduser()
        if raw_root.is_symlink():
            raise ValueError("runs directory must not be a symlink")
        lock_root = raw_root.resolve() / ".locks"
        if lock_root.is_symlink() or not lock_root.is_dir():
            return 0
        retention_days = max(1, self.settings.render_output_retention_days)
        cutoff = time.time() - retention_days * 86_400
        removed = 0
        for candidate in lock_root.iterdir():
            if (
                candidate.is_symlink()
                or not candidate.is_file()
                or not candidate.name.endswith(APPROVAL_LOCK_SUFFIX)
            ):
                continue
            metadata = candidate.stat()
            if metadata.st_size != 0 or metadata.st_mtime >= cutoff:
                continue
            with CacheMaintenanceService._lock_file(candidate) as acquired:
                if not acquired:
                    continue
                try:
                    candidate.unlink()
                except FileNotFoundError:
                    continue
                removed += 1
        return removed

    @staticmethod
    def _free_bytes(directory: Path) -> int:
        """Report free space so an operator sees pressure before a render fails."""

        try:
            return int(shutil.disk_usage(directory.expanduser()).free)
        except OSError:
            return 0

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
                    # The companion lock only guards this payload, so retire it
                    # here rather than leaving one file per entry behind forever.
                    CacheMaintenanceService._unlink_companion_lock(candidate)
                except FileNotFoundError:
                    continue
        return removed

    @staticmethod
    def _unlink_companion_lock(candidate: Path) -> None:
        lock_path = CacheMaintenanceService._lock_path(candidate)
        if lock_path.is_symlink():
            return
        try:
            lock_path.unlink()
        except OSError:
            return

    @staticmethod
    def _lock_path(candidate: Path) -> Path:
        return candidate.with_suffix(".lock")

    @staticmethod
    @contextmanager
    def _entry_lock(candidate: Path) -> Iterator[bool]:
        """Acquire the same per-entry lock used by scraper and media caches."""

        with CacheMaintenanceService._lock_file(
            CacheMaintenanceService._lock_path(candidate)
        ) as acquired:
            yield acquired

    @staticmethod
    @contextmanager
    def _lock_file(lock_path: Path) -> Iterator[bool]:
        """Take one advisory lock without blocking on an active holder."""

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
