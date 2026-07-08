"""Private local publish-attempt ledger for fail-safe retries."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import Settings, get_settings
from models import Platform


SAFE_THREAD_ID_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")


class PublishLedger:
    """Track publish attempts so resume/retry does not double-post blindly."""

    def __init__(
        self,
        settings: Settings | None = None,
        runs_dir: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.runs_dir = runs_dir or self.settings.audit_runs_dir

    def record_for(
        self,
        thread_id: str,
        platform: Platform,
        render_id: str,
    ) -> dict[str, Any] | None:
        """Return a prior publish record for this render/platform, if present."""

        data = self._read(thread_id)
        record = data.get(platform.value)
        if isinstance(record, dict) and record.get("render_id") == render_id:
            return record
        return None

    def reserve(
        self,
        thread_id: str,
        platform: Platform,
        render_id: str,
    ) -> dict[str, Any]:
        """Create an in-progress publish record before external side effects."""

        data = self._read(thread_id)
        existing = data.get(platform.value)
        if isinstance(existing, dict) and existing.get("render_id") == render_id:
            return existing

        record = {
            "render_id": render_id,
            "platform": platform.value,
            "status": "in_progress",
            "url": None,
            "updated_at": self._now(),
        }
        data[platform.value] = record
        self._write(thread_id, data)
        return record

    def mark_success(
        self,
        thread_id: str,
        platform: Platform,
        render_id: str,
        url: str,
    ) -> None:
        """Mark a publish attempt as completed."""

        data = self._read(thread_id)
        data[platform.value] = {
            "render_id": render_id,
            "platform": platform.value,
            "status": "success",
            "url": url,
            "updated_at": self._now(),
        }
        self._write(thread_id, data)

    def mark_needs_reconciliation(
        self,
        thread_id: str,
        platform: Platform,
        render_id: str,
        error_message: str,
    ) -> None:
        """Mark an uncertain attempt so operators reconcile before retrying."""

        data = self._read(thread_id)
        data[platform.value] = {
            "render_id": render_id,
            "platform": platform.value,
            "status": "needs_reconciliation",
            "url": None,
            "error_message": error_message,
            "updated_at": self._now(),
        }
        self._write(thread_id, data)

    def _read(self, thread_id: str) -> dict[str, Any]:
        path = self._path(thread_id)
        if not path.exists():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("publish ledger must contain a JSON object")
        return payload

    def _write(self, thread_id: str, payload: dict[str, Any]) -> None:
        path = self._path(thread_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        tmp_path = path.with_suffix(".json.tmp")
        serialized = json.dumps(payload, indent=2, sort_keys=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp_path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.write("\n")
        os.chmod(tmp_path, 0o600)
        tmp_path.replace(path)
        os.chmod(path, 0o600)

    def _path(self, thread_id: str) -> Path:
        safe_thread_id = SAFE_THREAD_ID_PATTERN.sub("_", thread_id).strip("._")
        if not safe_thread_id:
            safe_thread_id = "unknown"
        return self.runs_dir / safe_thread_id / "publish_ledger.json"

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
