"""Local JSONL audit logging for pipeline runs."""

from __future__ import annotations

import json
import hashlib
import os
import re
import shutil
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

import fcntl

from pydantic import BaseModel

from config import Settings, get_settings


SAFE_THREAD_ID_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")
SENSITIVE_KEY_PATTERN = re.compile(
    r"(?:authorization|cookie|credential|password|private.?key|secret|token)",
    re.IGNORECASE,
)
TELEGRAM_TOKEN_PATTERN = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b")
BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")


class AuditService:
    """Write per-thread event streams and latest-state snapshots to disk."""

    def __init__(
        self,
        settings: Settings | None = None,
        runs_dir: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.runs_dir = runs_dir or self.settings.audit_runs_dir

    def record_event(
        self,
        thread_id: str,
        event_type: str,
        *,
        stage: str | None = None,
        payload: dict[str, Any] | None = None,
        state: Any | None = None,
    ) -> None:
        """Append one audit event and optionally refresh latest_state.json."""

        if not self.settings.audit_enabled:
            return

        run_dir = self._run_dir(thread_id)
        self._ensure_private_dir(run_dir)
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "thread_id": thread_id,
            "event_type": event_type,
            "stage": stage,
            "payload": self._json_safe(payload or {}),
        }

        if state is not None:
            state_payload = self._json_safe(state)
            self.write_latest_state(thread_id, state_payload)
            if self.settings.audit_include_state_snapshots:
                event["state_snapshot"] = state_payload

        event_path = run_dir / "events.jsonl"
        serialized = self._bounded_event(event)
        with self._run_lock(run_dir):
            self._rotate_events_if_needed(event_path, len(serialized.encode("utf-8")) + 1)
            fd = os.open(event_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(serialized + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(event_path, 0o600)

    def write_latest_state(self, thread_id: str, state: Any) -> None:
        """Atomically write the latest state snapshot for a run."""

        if not self.settings.audit_enabled:
            return

        run_dir = self._run_dir(thread_id)
        self._ensure_private_dir(run_dir)
        output_path = run_dir / "latest_state.json"
        tmp_path = run_dir / f".latest_state.{os.getpid()}.{time.time_ns()}.tmp"
        self._write_private_json(tmp_path, self._json_safe(state))
        tmp_path.replace(output_path)
        os.chmod(output_path, 0o600)

    def write_run_metadata(self, thread_id: str, metadata: dict[str, Any]) -> None:
        """Write stable run metadata next to audit events."""

        if not self.settings.audit_enabled:
            return

        run_dir = self._run_dir(thread_id)
        self._ensure_private_dir(run_dir)
        self._write_private_json(run_dir / "run.json", self._json_safe(metadata))

    def prune_expired_runs(self) -> int:
        """Remove only recognizable expired run directories, never caches or ledgers."""

        root = self.runs_dir.resolve()
        if not root.exists() or root.is_symlink():
            return 0
        cutoff = time.time() - (self.settings.audit_retention_days * 86_400)
        removed = 0
        for candidate in root.iterdir():
            if not candidate.is_dir() or candidate.is_symlink() or candidate.name.startswith("."):
                continue
            recognizable = any(
                (candidate / filename).exists()
                for filename in ("run.json", "events.jsonl", "latest_state.json")
            ) or candidate.name.startswith(("remotion-", "mock-render-"))
            if not recognizable or candidate.stat().st_mtime >= cutoff:
                continue
            shutil.rmtree(candidate)
            removed += 1
        return removed

    def _run_dir(self, thread_id: str) -> Path:
        if self.runs_dir.is_symlink():
            raise ValueError("audit runs directory must not be a symlink")
        safe_thread_id = SAFE_THREAD_ID_PATTERN.sub("_", thread_id).strip("._")
        if not safe_thread_id:
            safe_thread_id = "unknown"
        run_dir = self.runs_dir / safe_thread_id
        if run_dir.is_symlink():
            raise ValueError("audit run directory must not be a symlink")
        return run_dir

    @staticmethod
    def _ensure_private_dir(path: Path) -> None:
        if path.is_symlink():
            raise ValueError("audit directory must not be a symlink")
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o700)

    @staticmethod
    def _write_private_json(path: Path, payload: Any) -> None:
        serialized = json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            default=str,
        )
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.write("\n")
        os.chmod(path, 0o600)

    def _json_safe(self, value: Any, *, key: str | None = None) -> Any:
        if isinstance(value, BaseModel):
            return self._json_safe(
                value.model_dump(mode="json", exclude_computed_fields=True),
                key=key,
            )
        if isinstance(value, dict):
            sanitized: dict[str, Any] = {}
            for item_key, item in value.items():
                key_text = str(item_key)
                sanitized[key_text] = (
                    "[redacted]"
                    if SENSITIVE_KEY_PATTERN.search(key_text)
                    else self._json_safe(item, key=key_text)
                )
            return sanitized
        if isinstance(value, list):
            return [self._json_safe(item, key=key) for item in value]
        if isinstance(value, tuple):
            return [self._json_safe(item, key=key) for item in value]
        if isinstance(value, str):
            return self._redact_string(value)
        return value

    def _bounded_event(self, event: dict[str, Any]) -> str:
        serialized = json.dumps(event, ensure_ascii=False, default=str)
        byte_count = len(serialized.encode("utf-8"))
        if byte_count <= self.settings.audit_max_event_bytes:
            return serialized
        compact = {
            "timestamp": event.get("timestamp"),
            "thread_id": event.get("thread_id"),
            "event_type": event.get("event_type"),
            "stage": event.get("stage"),
            "payload": {
                "truncated": True,
                "original_bytes": byte_count,
                "sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
            },
        }
        return json.dumps(compact, ensure_ascii=False)

    def _rotate_events_if_needed(self, path: Path, incoming_bytes: int) -> None:
        if not path.exists():
            return
        if path.stat().st_size + incoming_bytes <= self.settings.audit_max_file_bytes:
            return
        rotated = path.with_name("events.1.jsonl")
        rotated.unlink(missing_ok=True)
        path.replace(rotated)
        os.chmod(rotated, 0o600)

    @staticmethod
    @contextmanager
    def _run_lock(run_dir: Path) -> Iterator[None]:
        lock_path = run_dir / ".audit.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @staticmethod
    def _redact_string(value: str) -> str:
        redacted = TELEGRAM_TOKEN_PATTERN.sub("[redacted-token]", value)
        redacted = BEARER_PATTERN.sub("Bearer [redacted]", redacted)
        try:
            parsed = urlsplit(redacted)
        except ValueError:
            return redacted
        if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
            return redacted
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
