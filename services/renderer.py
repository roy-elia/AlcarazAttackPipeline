"""Self-hosted Remotion video rendering wrapper.

The live path acquires the source MP4 once, invokes the Remotion render bridge
as an isolated subprocess, validates the output with ffprobe, and returns a
content-hashed local RenderedAsset.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

import httpx

from config import Settings, get_settings
from models import (
    CreativeBrief,
    MAX_TARGET_RENDER_SECONDS,
    MIN_TARGET_RENDER_SECONDS,
    SOURCE_END_TOLERANCE_SECONDS,
    RenderProvider,
    RenderedAsset,
    VideoEditRole,
)
from services.downloader import SourceDownloadService
from services.media_integrity import (
    probe_media_file,
    sha256_file,
    validate_rendered_media,
)
from services.reviewer_feedback import (
    feedback_prefers_clean_footage,
    load_feedback_watermark_intervals,
)
from services.subprocess_security import communicate_with_cleanup, spawn_process


class VideoRenderService:
    """Render CreativeBrief supercuts into local MP4s via self-hosted Remotion."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "VideoRenderService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def render_video(
        self,
        brief: CreativeBrief,
        *,
        run_dir: Path | str | None = None,
    ) -> RenderedAsset:
        """Validate a CreativeBrief and render it into a local MP4."""

        self._validate_brief_for_render(brief)
        render_id = f"mock-render-{uuid4().hex[:12]}"
        if self.settings.use_mock_renderer:
            await asyncio.sleep(1)
            mock_root = self.settings.render_output_dir.expanduser()
            if mock_root.is_symlink():
                raise ValueError("render output directory must not be a symlink")
            output_root = mock_root.resolve()
            mock_parent = Path(run_dir).expanduser() if run_dir is not None else output_root
            if mock_parent.is_symlink():
                raise ValueError("render run directory must not be a symlink")
            mock_dir = mock_parent.resolve() / render_id
            if not mock_dir.is_relative_to(output_root):
                raise ValueError("render run directory escapes the configured output root")
            mock_dir.mkdir(parents=True, exist_ok=True)
            mock_dir.chmod(0o700)
            mock_path = (mock_dir / f"{render_id}.mp4").resolve()
            self._write_mock_output(mock_path)
            return RenderedAsset(
                provider=self.settings.render_provider,
                render_id=render_id,
                output_path=str(mock_path),
                content_sha256=sha256_file(mock_path),
            )

        render_id = f"remotion-{uuid4().hex[:12]}"
        raw_output_root = self.settings.render_output_dir.expanduser()
        if raw_output_root.is_symlink():
            raise ValueError("render output directory must not be a symlink")
        output_root = raw_output_root.resolve()
        requested_work_dir = (
            Path(run_dir).expanduser() / render_id
            if run_dir is not None
            else output_root / render_id
        )
        if requested_work_dir.is_symlink():
            raise ValueError("render work directory must not be a symlink")
        work_dir = requested_work_dir.resolve()
        if not work_dir.is_relative_to(output_root):
            raise ValueError("render work directory escapes the configured output root")
        work_dir.mkdir(parents=True, exist_ok=True)
        work_dir.chmod(0o700)
        output_path = work_dir / f"{render_id}.mp4"
        source_path = work_dir / "source.mp4"
        job_path = work_dir / "job.json"

        try:
            downloader = SourceDownloadService(
                settings=self.settings,
                client=self._client,
            )
            await downloader.download_source_video(brief.source, source_path)
            source_media = await probe_media_file(source_path, self.settings)
            job = {
                "compositionId": self.settings.remotion_composition_id,
                "outputPath": str(output_path),
                "publicDir": str(work_dir),
                "inputProps": self._map_brief_to_props(
                    brief,
                    source_path.name,
                    source_width=source_media.width,
                    source_height=source_media.height,
                ),
                "timeoutMs": int(self.settings.remotion_render_timeout_seconds * 1000),
            }
            bundle_cache = self.settings.remotion_bundle_cache_dir.expanduser()
            if bundle_cache.is_symlink():
                raise ValueError("Remotion bundle cache cannot be a symlink")
            resolved_bundle_cache = bundle_cache.resolve()
            project_dir = self.settings.remotion_project_dir.resolve()
            if (
                resolved_bundle_cache == project_dir
                or not resolved_bundle_cache.is_relative_to(project_dir)
            ):
                raise ValueError("Remotion bundle cache must be inside the project directory")
            job["bundleCacheDir"] = str(resolved_bundle_cache)
            job["concurrency"] = self.settings.remotion_render_concurrency
            async with self._remotion_lock():
                result = await self._invoke_remotion(job, job_path)
        except Exception as exc:  # noqa: BLE001 - surfaced as a RenderedAsset error
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id=render_id,
                error_message=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self._cleanup(source_path, job_path)

        if result.get("status") != "success" or not output_path.exists():
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id=render_id,
                error_message=str(
                    result.get("message") or "Remotion render did not produce an output file"
                ),
            )

        try:
            await self._clean_configured_source_watermark(output_path, brief)
            if self.settings.render_audio_normalization_enabled:
                await self._normalize_audio(output_path)
            await self._fit_for_approval_delivery(
                output_path,
                duration_seconds=sum(clip.duration_seconds for clip in brief.clips),
            )
            media_info = await validate_rendered_media(output_path, self.settings)
        except Exception as exc:  # noqa: BLE001 - returned as a typed render failure
            output_path.unlink(missing_ok=True)
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id=render_id,
                error_message=f"Rendered media validation failed: {exc.__class__.__name__}",
            )

        output_path.chmod(0o600)

        return RenderedAsset(
            provider=RenderProvider.REMOTION,
            render_id=render_id,
            output_path=str(output_path),
            content_sha256=sha256_file(output_path),
            duration_seconds=round(media_info.duration_seconds, 3),
            width=media_info.width,
            height=media_info.height,
        )

    async def _clean_configured_source_watermark(
        self,
        output_path: Path,
        brief: CreativeBrief,
    ) -> None:
        """Replace a configured transient source mark with nearby court texture."""

        intervals = self._watermark_cleanup_intervals(brief)
        if not intervals:
            return

        cleaned_path = output_path.with_name(f"{output_path.stem}.cleaned.mp4")
        cleaned_path.unlink(missing_ok=True)
        enable_expression = "+".join(
            f"between(t,{start:.3f},{end:.3f})" for start, end in intervals
        )
        feather_mask = "clip(min(min(X,W-X),min(Y,H-Y))*28,0,255)"
        filter_graph = (
            "[0:v]split=5[canvas][roi_target][roi_left][roi_right][roi_top];"
            "[roi_target]crop=330:140:380:1530,format=yuv444p,"
            "split=2[roi_base][masksrc];"
            "[roi_left]crop=330:140:50:1530,format=yuv444p[left];"
            "[roi_right]crop=330:140:700:1530,format=yuv444p[right];"
            "[roi_top]crop=330:140:380:1390,format=yuv444p[top];"
            "[left][right][top]xmedian=inputs=3[cleanroi];"
            f"[masksrc]geq=lum='{feather_mask}':cb='{feather_mask}':"
            f"cr='{feather_mask}'[mask];"
            "[roi_base][cleanroi][mask]maskedmerge[mergedroi];"
            f"[canvas][mergedroi]overlay=380:1530:enable='{enable_expression}',"
            "format=yuv420p[outv]"
        )
        command = [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(output_path),
            "-filter_complex",
            filter_graph,
            "-map",
            "[outv]",
            "-map",
            "0:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(cleaned_path),
        ]
        try:
            process = await spawn_process(command)
            _stdout, _stderr = await communicate_with_cleanup(
                process,
                timeout_seconds=self.settings.remotion_render_timeout_seconds,
                timeout_message="source-watermark cleanup timed out",
            )
            if process.returncode != 0 or not cleaned_path.is_file():
                raise RuntimeError("source-watermark cleanup failed")
            os.replace(cleaned_path, output_path)
            output_path.chmod(0o600)
        finally:
            cleaned_path.unlink(missing_ok=True)

    def _watermark_cleanup_intervals(
        self,
        brief: CreativeBrief,
    ) -> tuple[tuple[float, float], ...]:
        """Return bounded rendered-time intervals for explicit cleanup accounts."""

        source_account = brief.source.origin_account.casefold().lstrip("@")
        if source_account not in self.settings.source_watermark_cleanup_accounts:
            return ()

        duration_seconds = sum(clip.duration_seconds for clip in brief.clips)
        learned = load_feedback_watermark_intervals(brief.source, self.settings)
        candidates = learned or ((15.0, min(26.0, duration_seconds)),)
        bounded: list[tuple[float, float]] = []
        for start, end in candidates:
            safe_start = max(0.0, min(start, duration_seconds))
            safe_end = max(0.0, min(end, duration_seconds))
            if safe_end - safe_start >= 0.25:
                bounded.append((safe_start, safe_end))
        return tuple(bounded[:4])

    async def _normalize_audio(self, output_path: Path) -> None:
        """Normalize the rendered audio track without re-encoding video frames."""

        normalized_path = output_path.with_name(f"{output_path.stem}.normalized.mp4")
        normalized_path.unlink(missing_ok=True)
        loudness_filter = (
            f"loudnorm=I={self.settings.render_audio_target_lufs:g}:"
            f"TP={self.settings.render_audio_true_peak_db:g}:"
            f"LRA={self.settings.render_audio_loudness_range:g}"
        )
        command = [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(output_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-af",
            loudness_filter,
            "-movflags",
            "+faststart",
            str(normalized_path),
        ]
        try:
            process = await spawn_process(command)
            _stdout, _stderr = await communicate_with_cleanup(
                process,
                timeout_seconds=self.settings.source_analysis_timeout_seconds,
                timeout_message="rendered-audio normalization timed out",
            )
            if process.returncode != 0 or not normalized_path.is_file():
                raise RuntimeError("rendered-audio normalization failed")
            os.replace(normalized_path, output_path)
            output_path.chmod(0o600)
        finally:
            normalized_path.unlink(missing_ok=True)

    async def _fit_for_approval_delivery(
        self,
        output_path: Path,
        *,
        duration_seconds: float,
    ) -> None:
        """Keep review videos below Telegram's hard upload boundary."""

        maximum_bytes = self.settings.telegram_max_video_bytes
        if output_path.stat().st_size <= maximum_bytes:
            return
        delivery_path = output_path.with_name(f"{output_path.stem}.delivery.mp4")
        delivery_path.unlink(missing_ok=True)
        target_total_bps = int(maximum_bytes * 8 * 0.88 / duration_seconds)
        video_bitrate = max(500_000, target_total_bps - 256_000)
        command = [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(output_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-b:v",
            str(video_bitrate),
            "-maxrate",
            str(video_bitrate),
            "-bufsize",
            str(video_bitrate * 2),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(delivery_path),
        ]
        try:
            process = await spawn_process(command)
            _stdout, _stderr = await communicate_with_cleanup(
                process,
                timeout_seconds=self.settings.remotion_render_timeout_seconds,
                timeout_message="review-video delivery transcode timed out",
            )
            if process.returncode != 0 or not delivery_path.is_file():
                raise RuntimeError("review-video delivery transcode failed")
            if delivery_path.stat().st_size > maximum_bytes:
                raise RuntimeError("review video exceeds the delivery-size limit")
            os.replace(delivery_path, output_path)
            output_path.chmod(0o600)
        finally:
            delivery_path.unlink(missing_ok=True)

    def _validate_brief_for_render(self, brief: CreativeBrief) -> None:
        """Re-check render-critical timing constraints before dispatch."""

        total_duration = sum(clip.duration_seconds for clip in brief.clips)
        if total_duration < MIN_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"render duration must be at least {MIN_TARGET_RENDER_SECONDS} seconds"
            )
        if total_duration > MAX_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"render duration must not exceed {MAX_TARGET_RENDER_SECONDS} seconds"
            )

        for clip in brief.clips:
            if clip.duration_seconds < 0.75:
                raise ValueError("render clips must be at least 0.75 seconds long")
            if (
                brief.source.duration_seconds is not None
                and clip.end_time
                > brief.source.duration_seconds + SOURCE_END_TOLERANCE_SECONDS
            ):
                raise ValueError("render clip exceeds the known source duration")
            analysis = brief.source.media_analysis
            if analysis is not None and (
                clip.start_time
                < analysis.recommended_start_time - SOURCE_END_TOLERANCE_SECONDS
                or clip.end_time
                > analysis.recommended_end_time + SOURCE_END_TOLERANCE_SECONDS
            ):
                raise ValueError("render clip exceeds the approved media-analysis window")

    def _map_brief_to_props(
        self,
        brief: CreativeBrief,
        source_basename: str,
        *,
        source_width: int | None = None,
        source_height: int | None = None,
    ) -> dict[str, Any]:
        """Translate a CreativeBrief into AlcarazEdit composition input props."""

        clean_footage = feedback_prefers_clean_footage(self.settings)
        burn_hook_text = self.settings.render_burn_hook_text and not clean_footage
        editorial_edit = any(clip.role == VideoEditRole.REPLAY for clip in brief.clips)
        return {
            "sourceSrc": source_basename,
            "sourceWidth": source_width,
            "sourceHeight": source_height,
            "hookText": brief.hook_text if burn_hook_text else "",
            "contextText": brief.hook_text if editorial_edit else "",
            "muteSource": False,
            "clips": [
                {
                    "startInSeconds": clip.start_time,
                    "endInSeconds": clip.end_time,
                    "overlayText": None if clean_footage else clip.overlay_text,
                    "role": clip.role.value,
                    "playbackRate": clip.playback_rate,
                }
                for clip in brief.clips
            ],
        }

    def _write_mock_output(self, output_path: Path) -> None:
        """Populate a mock render with a small real placeholder video.

        A real file lets the approval and publishing paths run end-to-end during
        the canary rungs where only some services are live (e.g. real Telegram
        review over mocked rendering).
        """

        fixture = self.settings.remotion_project_dir / "fixtures" / "mock_render.mp4"
        if fixture.exists():
            shutil.copyfile(fixture, output_path)
        else:
            output_path.write_bytes(b"\x00")
        output_path.chmod(0o600)

    async def _invoke_remotion(
        self,
        job: dict[str, Any],
        job_path: Path,
    ) -> dict[str, Any]:
        """Run the Remotion render bridge as a subprocess and parse its result."""

        fd = os.open(job_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(job))
        os.chmod(job_path, 0o600)
        project_dir = self.settings.remotion_project_dir.resolve()
        script = project_dir / "scripts" / "renderEdit.mjs"
        if not script.exists():
            raise FileNotFoundError(f"Remotion render script not found: {script}")

        process = await spawn_process(
            [self.settings.remotion_node_bin, str(script), str(job_path)],
            runtime="node",
            cwd=str(project_dir),
        )
        stdout, stderr = await communicate_with_cleanup(
            process,
            timeout_seconds=self.settings.remotion_render_timeout_seconds + 30,
            timeout_message="Remotion render timed out",
        )

        parsed = self._parse_render_result(stdout)
        if parsed is not None:
            return parsed
        if process.returncode != 0:
            tail = stderr.decode("utf-8", errors="replace").strip()[-500:]
            return {"status": "error", "message": tail or "Remotion render failed"}
        return {"status": "error", "message": "Remotion render returned no result"}

    @asynccontextmanager
    async def _remotion_lock(self) -> AsyncIterator[None]:
        """Serialize persistent bundle-cache writes across pipeline processes."""

        raw_lock_path = self.settings.remotion_render_lock_path.expanduser()
        if raw_lock_path.is_symlink() or raw_lock_path.parent.is_symlink():
            raise ValueError("Remotion render lock cannot be a symlink")
        lock_path = raw_lock_path.resolve()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.parent.chmod(0o700)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            await asyncio.to_thread(fcntl.flock, fd, fcntl.LOCK_EX)
            yield
        finally:
            await asyncio.to_thread(fcntl.flock, fd, fcntl.LOCK_UN)
            os.close(fd)

    @staticmethod
    def _parse_render_result(stdout: bytes) -> dict[str, Any] | None:
        """Return the last JSON result line printed by the render bridge."""

        for line in reversed(stdout.decode("utf-8", errors="replace").splitlines()):
            candidate = line.strip()
            if not candidate:
                continue
            try:
                payload = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and "status" in payload:
                return payload
        return None

    @staticmethod
    def _cleanup(*paths: Path) -> None:
        """Best-effort removal of intermediate render inputs (keeps the output)."""

        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
