"""Private TTL cache for local source-media analysis results."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from uuid import uuid4

from config import Settings
from models import SourceMediaAnalysis, SourceVideoAsset
from services.media_integrity import sha256_file


ANALYSIS_CACHE_VERSION = "source-analysis-v17-temporal-match-context"


class SourceMediaAnalysisCache:
    """Reuse expensive local-vision verdicts only for identical media and settings."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def load(
        self,
        source: SourceVideoAsset,
        media_path: Path,
    ) -> SourceMediaAnalysis | None:
        if not self.settings.source_analysis_cache_enabled:
            return None
        path = self._path(source)
        if not path.is_file() or path.is_symlink():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - float(payload["created_at"]) > (
                self.settings.source_analysis_cache_ttl_seconds
            ):
                return None
            if payload["source_sha256"] != sha256_file(media_path):
                return None
            if payload["settings_fingerprint"] != self._settings_fingerprint():
                return None
            return SourceMediaAnalysis.model_validate(payload["analysis"])
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return None

    def store(
        self,
        source: SourceVideoAsset,
        media_path: Path,
        analysis: SourceMediaAnalysis,
    ) -> None:
        if not self.settings.source_analysis_cache_enabled:
            return
        path = self._path(source)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink():
            raise ValueError("source analysis cache directory must not be a symlink")
        path.parent.chmod(0o700)
        payload = {
            "created_at": time.time(),
            "source_sha256": sha256_file(media_path),
            "settings_fingerprint": self._settings_fingerprint(),
            "analysis": analysis.model_dump(
                mode="json",
                exclude_computed_fields=True,
            ),
        }
        temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            temp_path.replace(path)
            path.chmod(0o600)
        finally:
            temp_path.unlink(missing_ok=True)

    def _path(self, source: SourceVideoAsset) -> Path:
        identity = (
            f"{source.platform.value}:"
            f"{source.source_id or str(source.video_url)}"
        )
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        root = self.settings.source_analysis_cache_dir.expanduser()
        if root.is_symlink():
            raise ValueError("source analysis cache directory must not be a symlink")
        return root.resolve() / f"{digest}.json"

    def _settings_fingerprint(self) -> str:
        settings_payload = {
            "version": ANALYSIS_CACHE_VERSION,
            "vision_enabled": self.settings.source_vision_enabled,
            "vision_required": self.settings.source_vision_required,
            "vision_model": self.settings.source_vision_model,
            "vision_frame_count": self.settings.source_vision_frame_count,
            "vision_frame_width": self.settings.source_vision_frame_width,
            "vision_context_tokens": self.settings.source_vision_context_tokens,
            "vision_min_vertical_fit": (
                self.settings.source_vision_min_vertical_fit_score
            ),
            "motion_sample_fps": self.settings.source_motion_sample_fps,
            "max_scene_changes": self.settings.source_max_scene_change_count,
            "segment_mining_enabled": self.settings.source_segment_mining_enabled,
            "segment_max_duration": (
                self.settings.source_segment_max_duration_seconds
            ),
            "segment_target_duration": (
                self.settings.source_segment_target_duration_seconds
            ),
            "segment_scan_stride": (
                self.settings.source_segment_scan_stride_seconds
            ),
            "segment_visual_candidates": (
                self.settings.source_segment_visual_candidate_count
            ),
            "preview_enabled": self.settings.source_preview_enabled,
            "preview_max_height": self.settings.source_preview_max_height,
            "min_mean_motion": self.settings.source_min_mean_motion,
            "max_black_ratio": self.settings.source_max_black_frame_ratio,
        }
        encoded = json.dumps(
            settings_payload,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()
