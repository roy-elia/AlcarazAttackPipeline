"""Local JSONL audit logging for pipeline runs."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from config import Settings, get_settings


SAFE_THREAD_ID_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")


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
            event["state_snapshot"] = state_payload
            self.write_latest_state(thread_id, state_payload)

        event_path = run_dir / "events.jsonl"
        fd = os.open(event_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        os.chmod(event_path, 0o600)

    def write_latest_state(self, thread_id: str, state: Any) -> None:
        """Atomically write the latest state snapshot for a run."""

        if not self.settings.audit_enabled:
            return

        run_dir = self._run_dir(thread_id)
        self._ensure_private_dir(run_dir)
        output_path = run_dir / "latest_state.json"
        tmp_path = run_dir / "latest_state.json.tmp"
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

    def _run_dir(self, thread_id: str) -> Path:
        safe_thread_id = SAFE_THREAD_ID_PATTERN.sub("_", thread_id).strip("._")
        if not safe_thread_id:
            safe_thread_id = "unknown"
        return self.runs_dir / safe_thread_id

    @staticmethod
    def _ensure_private_dir(path: Path) -> None:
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

    def _json_safe(self, value: Any) -> Any:
        if isinstance(value, BaseModel):
            return value.model_dump(mode="json", exclude_computed_fields=True)
        if isinstance(value, dict):
            return {str(key): self._json_safe(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._json_safe(item) for item in value]
        if isinstance(value, tuple):
            return [self._json_safe(item) for item in value]
        return value
