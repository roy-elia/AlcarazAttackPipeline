"""Rescue narrow sources with Real-ESRGAN before they reach the renderer.

The vertical composition contain-fits into 1080x1920, so a source narrower than
1080 gets enlarged to fill the frame, which is how a 356 kbps 720x900 clip
reached YouTube looking like one. ``source_max_upscale_factor`` rejects those
outright; this service is the alternative, lifting the source to the canvas
width so the fit downscales instead.

It is deliberately expensive and deliberately off by default. Measured 1.4 fps
at fp16 on MPS, roughly 10-12 minutes of sustained GPU per 30s source, on the
same machine that already loses about one render in four to contention. It runs
once per render, on the winning candidate only, never during scouting.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from config import Settings
from services.subprocess_security import (
    communicate_with_cleanup,
    resolve_executable,
    spawn_process,
)

#: Standalone worker, run under the isolated torch interpreter.
_WORKER_SCRIPT = Path(__file__).resolve().parent.parent / "upscale_source.py"


class SourceUpscaleError(RuntimeError):
    """A rescue attempt failed; the caller decides whether that is fatal."""


@dataclass(frozen=True)
class UpscaleOutcome:
    """Result of one rescue attempt."""

    applied: bool
    output_path: Path | None = None
    width: int | None = None
    height: int | None = None
    frames: int | None = None
    elapsed_seconds: float | None = None
    device: str | None = None
    skipped_reason: str | None = None


class SourceUpscaleService:
    """Lift a narrow source to the vertical canvas width."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def should_rescue(self, width: int) -> bool:
        """Return whether a source of this width is worth the GPU time."""

        return (
            self.settings.source_upscale_rescue_enabled
            and width < self.settings.source_upscale_target_width
        )

    async def rescue(self, source: Path, destination: Path) -> UpscaleOutcome:
        """Upscale ``source`` into ``destination``, or explain why it was skipped."""

        if not self.settings.source_upscale_rescue_enabled:
            return UpscaleOutcome(applied=False, skipped_reason="rescue is disabled")

        model_path = Path(self.settings.source_upscale_model_path)
        if not model_path.is_file():
            raise SourceUpscaleError(
                f"the upscale model is missing at {model_path}; fetch "
                "realesr-general-x4v3.pth from the Real-ESRGAN releases"
            )

        command = [
            self.settings.source_upscale_python_bin,
            str(_WORKER_SCRIPT),
            "--input", str(source),
            "--output", str(destination),
            "--model", str(model_path),
            "--target-width", str(self.settings.source_upscale_target_width),
            "--ffmpeg", resolve_executable(self.settings.ffmpeg_bin),
            "--ffprobe", resolve_executable(self.settings.ffprobe_bin),
            "--device", self.settings.source_upscale_device,
        ]
        if self.settings.source_upscale_fp16:
            command.append("--fp16")

        process = await spawn_process(command, runtime="python")
        stdout, stderr = await communicate_with_cleanup(
            process,
            timeout_seconds=self.settings.source_upscale_timeout_seconds,
            timeout_message="source upscale timed out",
        )
        if process.returncode != 0:
            raise SourceUpscaleError(
                "the source upscale worker failed: "
                + stderr.decode("utf-8", errors="replace").strip()[-500:]
            )

        payload = self._parse_result(stdout)
        if payload.get("status") != "success":
            raise SourceUpscaleError(
                f"the source upscale worker reported: {payload.get('message')}"
            )
        if not destination.is_file():
            raise SourceUpscaleError("the source upscale produced no output file")

        return UpscaleOutcome(
            applied=True,
            output_path=destination,
            width=payload.get("width"),
            height=payload.get("height"),
            frames=payload.get("frames"),
            elapsed_seconds=payload.get("elapsedSeconds"),
            device=payload.get("device"),
        )

    @staticmethod
    def _parse_result(stdout: bytes) -> dict:
        """Read the worker's single JSON result line."""

        lines = [
            line.strip()
            for line in stdout.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        if not lines:
            raise SourceUpscaleError("the source upscale worker returned no result")
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as error:
            raise SourceUpscaleError(
                "the source upscale worker returned invalid JSON"
            ) from error
        if not isinstance(payload, dict):
            raise SourceUpscaleError("the source upscale worker returned invalid JSON")
        return payload
