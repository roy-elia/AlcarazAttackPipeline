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
from dataclasses import dataclass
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


_WATERMARK_SCAN_X = 380
_WATERMARK_SCAN_Y = 1400
_WATERMARK_SCAN_WIDTH = 330
_WATERMARK_SCAN_HEIGHT = 260
_WATERMARK_SCAN_FPS = 4
_WATERMARK_MIN_SEED_FRAMES = 3
_WATERMARK_MAX_SEED_SECONDS = 2.0
_WATERMARK_LEAD_SECONDS = 1.0
_WATERMARK_TAIL_SECONDS = 3.0
_WATERMARK_CLEANUP_WIDTH = 330
_WATERMARK_CLEANUP_HEIGHT = 180
_WATERMARK_EDGE_SAMPLE_WIDTH = 16


@dataclass(frozen=True, slots=True)
class _WatermarkCleanupRegion:
    """A bounded rendered-time cleanup window and its detected top edge."""

    start: float
    end: float
    y_position: int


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
        """Replace a configured transient source mark with matched edge texture."""

        source_account = brief.source.origin_account.casefold().lstrip("@")
        if source_account not in self.settings.source_watermark_cleanup_accounts:
            return

        duration_seconds = sum(clip.duration_seconds for clip in brief.clips)
        learned = self._watermark_cleanup_intervals(brief)
        detected = await self._detect_watermark_cleanup_regions(
            output_path,
            duration_seconds=duration_seconds,
        )
        regions = self._extend_detected_regions_with_learned_intervals(
            detected,
            learned,
            duration_seconds=duration_seconds,
        )
        if not regions:
            raise RuntimeError("configured source mark could not be located safely")

        cleaned_path = output_path.with_name(f"{output_path.stem}.cleaned.mp4")
        cleaned_path.unlink(missing_ok=True)
        filter_graph = self._watermark_cleanup_filter_graph(regions)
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
        bounded: list[tuple[float, float]] = []
        for start, end in learned:
            safe_start = max(0.0, min(start, duration_seconds))
            safe_end = max(0.0, min(end, duration_seconds))
            if safe_end - safe_start >= 0.25:
                bounded.append((safe_start, safe_end))
        return tuple(bounded[:4])

    async def _detect_watermark_cleanup_regions(
        self,
        output_path: Path,
        *,
        duration_seconds: float,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Locate short example_creator_b mark animations and their vertical positions."""

        mask_filter = (
            f"fps={_WATERMARK_SCAN_FPS},"
            f"crop={_WATERMARK_SCAN_WIDTH}:{_WATERMARK_SCAN_HEIGHT}:"
            f"{_WATERMARK_SCAN_X}:{_WATERMARK_SCAN_Y},"
            "format=yuv444p,"
            "geq=lum='if(gt(lum(X,Y),170)*lt(abs(cb(X,Y)-128),40)*"
            "lt(abs(cr(X,Y)-128),40),255,0)':cb=128:cr=128,format=gray"
        )
        command = [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(output_path),
            "-vf",
            mask_filter,
            "-an",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "pipe:1",
        ]
        process = await spawn_process(command)
        stdout, _stderr = await communicate_with_cleanup(
            process,
            timeout_seconds=self.settings.source_analysis_timeout_seconds,
            timeout_message="source-watermark detection timed out",
        )
        if process.returncode != 0:
            raise RuntimeError("source-watermark detection failed")
        return self._watermark_regions_from_mask_bytes(
            stdout,
            duration_seconds=duration_seconds,
        )

    @staticmethod
    def _watermark_regions_from_mask_bytes(
        payload: bytes,
        *,
        duration_seconds: float,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Classify mask frames using the animated bar-and-wordmark signature."""

        width = _WATERMARK_SCAN_WIDTH
        height = _WATERMARK_SCAN_HEIGHT
        frame_size = width * height
        if not payload or len(payload) % frame_size != 0:
            raise RuntimeError("source-watermark detector returned malformed frames")

        seed_frames: list[tuple[int, int]] = []
        for frame_index in range(len(payload) // frame_size):
            frame = memoryview(payload)[
                frame_index * frame_size : (frame_index + 1) * frame_size
            ]
            seed_y = VideoRenderService._find_watermark_seed_y(frame)
            if seed_y is not None:
                seed_frames.append((frame_index, seed_y))

        groups: list[list[tuple[int, int]]] = []
        maximum_gap_frames = _WATERMARK_SCAN_FPS
        for frame_index, seed_y in seed_frames:
            if (
                not groups
                or frame_index - groups[-1][-1][0] > maximum_gap_frames
            ):
                groups.append([])
            groups[-1].append((frame_index, seed_y))

        regions: list[_WatermarkCleanupRegion] = []
        for group in groups:
            first_frame = group[0][0]
            last_frame = group[-1][0]
            group_duration = (last_frame - first_frame) / _WATERMARK_SCAN_FPS
            if (
                len(group) < _WATERMARK_MIN_SEED_FRAMES
                or group_duration > _WATERMARK_MAX_SEED_SECONDS
            ):
                continue
            start = max(
                0.0,
                first_frame / _WATERMARK_SCAN_FPS - _WATERMARK_LEAD_SECONDS,
            )
            end = min(
                duration_seconds,
                last_frame / _WATERMARK_SCAN_FPS + _WATERMARK_TAIL_SECONDS,
            )
            if end - start >= 0.25:
                seed_positions = sorted(seed_y for _frame, seed_y in group)
                median_seed_y = seed_positions[len(seed_positions) // 2]
                cleanup_y = max(
                    0,
                    min(
                        _WATERMARK_SCAN_Y + median_seed_y - 51,
                        1920 - _WATERMARK_CLEANUP_HEIGHT,
                    ),
                )
                regions.append(
                    _WatermarkCleanupRegion(
                        start=start,
                        end=end,
                        y_position=cleanup_y,
                    )
                )
        return VideoRenderService._merge_watermark_cleanup_regions(
            regions,
            duration_seconds=duration_seconds,
        )

    @staticmethod
    def _find_watermark_seed_y(
        frame: memoryview,
    ) -> int | None:
        """Return the top of a dense animated bar when adjacent text is present."""

        width = _WATERMARK_SCAN_WIDTH
        height = _WATERMARK_SCAN_HEIGHT
        stride = width + 1
        integral = [0] * (stride * (height + 1))
        for y_position in range(height):
            row_total = 0
            source_offset = y_position * width
            target_offset = (y_position + 1) * stride
            previous_offset = y_position * stride
            for x_position in range(width):
                row_total += frame[source_offset + x_position] > 127
                integral[target_offset + x_position + 1] = (
                    integral[previous_offset + x_position + 1] + row_total
                )

        def rectangle_count(
            x_start: int,
            y_start: int,
            x_end: int,
            y_end: int,
        ) -> int:
            return (
                integral[y_end * stride + x_end]
                - integral[y_start * stride + x_end]
                - integral[y_end * stride + x_start]
                + integral[y_start * stride + x_start]
            )

        best_count = 0
        best_y = 0
        for y_position in range(0, 171, 2):
            for x_position in range(220, 311, 2):
                count = rectangle_count(
                    x_position,
                    y_position,
                    x_position + 12,
                    y_position + 90,
                )
                if count > best_count:
                    best_count = count
                    best_y = y_position

        aligned_text_count = rectangle_count(
            20,
            max(0, best_y - 20),
            250,
            min(height, best_y + 110),
        )
        total_count = integral[-1]
        if (
            600 <= best_count <= 1_000
            and 2_500 <= aligned_text_count <= 6_500
            and total_count <= 13_000
        ):
            return best_y
        return None

    @staticmethod
    def _merge_watermark_cleanup_regions(
        regions: tuple[_WatermarkCleanupRegion, ...]
        | list[_WatermarkCleanupRegion],
        *,
        duration_seconds: float,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Clamp and merge overlapping detections at the same vertical position."""

        bounded = sorted(
            (
                _WatermarkCleanupRegion(
                    start=max(0.0, min(region.start, duration_seconds)),
                    end=max(0.0, min(region.end, duration_seconds)),
                    y_position=region.y_position,
                )
                for region in regions
                if region.end - region.start >= 0.25
            ),
            key=lambda region: (region.start, region.y_position),
        )
        merged: list[_WatermarkCleanupRegion] = []
        for region in bounded:
            if region.end <= region.start:
                continue
            if (
                merged
                and region.start <= merged[-1].end + 0.5
                and abs(region.y_position - merged[-1].y_position) <= 50
            ):
                previous = merged[-1]
                merged[-1] = _WatermarkCleanupRegion(
                    start=previous.start,
                    end=max(previous.end, region.end),
                    y_position=(previous.y_position + region.y_position) // 2,
                )
            else:
                merged.append(region)
        return tuple(merged[:8])

    @staticmethod
    def _extend_detected_regions_with_learned_intervals(
        regions: tuple[_WatermarkCleanupRegion, ...],
        learned: tuple[tuple[float, float], ...],
        *,
        duration_seconds: float,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Use learned timing only when a visual detection supplies safe geometry."""

        extended: list[_WatermarkCleanupRegion] = []
        for region in regions:
            start = region.start
            end = region.end
            for learned_start, learned_end in learned:
                if learned_start <= end + 0.5 and learned_end >= start - 0.5:
                    start = min(start, learned_start)
                    end = max(end, learned_end)
            extended.append(
                _WatermarkCleanupRegion(
                    start=max(0.0, start),
                    end=min(duration_seconds, end),
                    y_position=region.y_position,
                )
            )
        return VideoRenderService._merge_watermark_cleanup_regions(
            extended,
            duration_seconds=duration_seconds,
        )

    @staticmethod
    def _watermark_cleanup_filter_graph(
        regions: tuple[_WatermarkCleanupRegion, ...],
    ) -> str:
        """Build one FFmpeg graph for all detected time and position windows."""

        split_labels = ["[canvas_0]"]
        for index in range(len(regions)):
            split_labels.extend(
                [
                    f"[roi_target_{index}]",
                    f"[roi_left_{index}]",
                    f"[roi_right_{index}]",
                ]
            )
        filters = [f"[0:v]split={len(split_labels)}{''.join(split_labels)}"]
        feather_mask = (
            "clip((1-(sqrt(pow((X-W/2)/(W/2+20),2)+"
            "pow((Y-H/2)/(H/2+10),2))-0.88)/0.12)*255,0,255)"
        )
        for index, region in enumerate(regions):
            left_x = _WATERMARK_SCAN_X - _WATERMARK_EDGE_SAMPLE_WIDTH
            right_x = _WATERMARK_SCAN_X + _WATERMARK_CLEANUP_WIDTH
            filters.extend(
                [
                    f"[roi_target_{index}]crop={_WATERMARK_CLEANUP_WIDTH}:"
                    f"{_WATERMARK_CLEANUP_HEIGHT}:{_WATERMARK_SCAN_X}:"
                    f"{region.y_position},format=yuv444p,"
                    f"split=2[roi_base_{index}][masksrc_{index}]",
                    f"[roi_left_{index}]crop={_WATERMARK_EDGE_SAMPLE_WIDTH}:"
                    f"{_WATERMARK_CLEANUP_HEIGHT}:{left_x}:{region.y_position},"
                    f"scale={_WATERMARK_CLEANUP_WIDTH}:"
                    f"{_WATERMARK_CLEANUP_HEIGHT}:flags=bilinear,"
                    f"format=yuv444p[left_{index}]",
                    f"[roi_right_{index}]crop={_WATERMARK_EDGE_SAMPLE_WIDTH}:"
                    f"{_WATERMARK_CLEANUP_HEIGHT}:{right_x}:{region.y_position},"
                    f"scale={_WATERMARK_CLEANUP_WIDTH}:"
                    f"{_WATERMARK_CLEANUP_HEIGHT}:flags=bilinear,"
                    f"format=yuv444p[right_{index}]",
                    f"[left_{index}][right_{index}]blend="
                    f"all_expr='A*(1-X/W)+B*X/W'[cleanroi_{index}]",
                    f"[masksrc_{index}]geq=lum='{feather_mask}':"
                    f"cb='{feather_mask}':cr='{feather_mask}'[mask_{index}]",
                    f"[roi_base_{index}][cleanroi_{index}][mask_{index}]"
                    f"maskedmerge[mergedroi_{index}]",
                    f"[canvas_{index}][mergedroi_{index}]overlay="
                    f"{_WATERMARK_SCAN_X}:{region.y_position}:enable='"
                    f"between(t,{region.start:.3f},{region.end:.3f})'"
                    f"[canvas_{index + 1}]",
                ]
            )
        filters.append(f"[canvas_{len(regions)}]format=yuv420p[outv]")
        return ";".join(filters)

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
