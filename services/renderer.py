"""Self-hosted Remotion video rendering wrapper.

The live path acquires the source MP4 once, invokes the Remotion render bridge
as an isolated subprocess, validates the output with ffprobe, and returns a
content-hashed local RenderedAsset.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import math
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
    VERTICAL_HEIGHT,
    VERTICAL_WIDTH,
    Platform,
    RenderProvider,
    RenderedAsset,
    VideoEditClip,
    VideoEditRole,
)
from services.downloader import SourceDownloadService
from services.gpu_inpainting import RemoteGpuInpaintingClient
from services.gpu_tunnel import GpuTunnelService
from services.media_integrity import (
    probe_media_file,
    sha256_file,
    validate_rendered_media,
)
from services.reviewer_feedback import (
    feedback_requires_clean_source_substitution,
    feedback_prefers_clean_footage,
    load_feedback_watermark_intervals,
)
from services.rights_ledger import RightsGrant, RightsLedger
from services.subprocess_security import communicate_with_cleanup, spawn_process
from services.video_inpainting import (
    InpaintingRegion,
    ProPainterAdapter,
    VsrLocalAdapter,
)


_WATERMARK_SCAN_X = 380
_WATERMARK_SCAN_Y = 1400
_WATERMARK_SCAN_WIDTH = 330
_WATERMARK_SCAN_HEIGHT = 260
_WATERMARK_SCAN_FPS = 4
_WATERMARK_MIN_SEED_FRAMES = 3
_WATERMARK_MAX_SEED_SECONDS = 2.0
_WATERMARK_LEAD_SECONDS = 2.0
_WATERMARK_TAIL_SECONDS = 3.25
_WATERMARK_SOURCE_END_GUARD_SECONDS = 2.5
_WATERMARK_CLEANUP_WIDTH = 330
_WATERMARK_CLEANUP_HEIGHT = 160
_WATERMARK_MIN_BRIGHT_PIXELS = 2_500
_WATERMARK_MAX_BRIGHT_PIXELS = 13_000
_WATERMARK_BRIGHT_TABLE = bytes(1 if value > 127 else 0 for value in range(256))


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
        inpainting_adapter: ProPainterAdapter | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None
        self._gpu_tunnel = (
            GpuTunnelService(self.settings)
            if self.settings.gpu_tunnel_enabled
            else None
        )
        remote_inpainting_client = (
            RemoteGpuInpaintingClient(
                self.settings,
                self._client,
                tunnel=self._gpu_tunnel,
            )
            if self.settings.video_inpainting_backend == "propainter_remote"
            else None
        )
        if inpainting_adapter is not None:
            self._inpainting_adapter = inpainting_adapter
        elif self.settings.video_inpainting_backend == "vsr_local":
            self._inpainting_adapter = VsrLocalAdapter(self.settings)
        else:
            self._inpainting_adapter = ProPainterAdapter(
                self.settings,
                remote_client=remote_inpainting_client,
            )

    async def __aenter__(self) -> "VideoRenderService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._gpu_tunnel is not None:
            await self._gpu_tunnel.aclose()
        if self._owns_client:
            await self._client.aclose()

    async def render_video(
        self,
        brief: CreativeBrief,
        *,
        run_dir: Path | str | None = None,
        destination_platform: Platform | None = None,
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
        inpainted_source_path = work_dir / "source.inpainted.mp4"
        job_path = work_dir / "job.json"
        render_clips = tuple(brief.clips)
        render_duration_seconds = sum(clip.duration_seconds for clip in render_clips)
        processing_notes: list[str] = []

        try:
            downloader = SourceDownloadService(
                settings=self.settings,
                client=self._client,
            )
            await downloader.download_source_video(brief.source, source_path)
            source_media = await probe_media_file(source_path, self.settings)
            render_source_path = source_path

            if self._should_clean_source_watermark(brief):
                scan_start, scan_end = self._source_scan_window(
                    brief,
                    duration_seconds=source_media.duration_seconds,
                )
                source_regions = await self._detect_source_watermark_regions(
                    source_path,
                    duration_seconds=source_media.duration_seconds,
                    scan_start=scan_start,
                    scan_end=scan_end,
                )
                inpainting_regions = self._source_inpainting_regions(
                    source_regions,
                    source_width=source_media.width,
                    source_height=source_media.height,
                )
                inpainting_grant = self._source_inpainting_grant(
                    brief,
                    destination_platform=destination_platform,
                )
                if source_regions and inpainting_regions and inpainting_grant is not None:
                    inpainting_backend_label = (
                        "VSR" if self.settings.video_inpainting_backend == "vsr_local"
                        else "ProPainter"
                    )
                    outcome = await self._inpainting_adapter.process_asset(
                        source_path,
                        inpainted_source_path,
                        inpainting_regions,
                        fps=source_media.fps,
                        duration_seconds=source_media.duration_seconds,
                        frame_width=source_media.width,
                        frame_height=source_media.height,
                        work_dir=work_dir,
                        authorization_reference=inpainting_grant.grant_id,
                    )
                    if outcome.applied and outcome.output_path is not None:
                        render_source_path = outcome.output_path
                        source_media = await probe_media_file(
                            render_source_path,
                            self.settings,
                        )
                        processing_notes.append(
                            f"Applied rights-gated {inpainting_backend_label} inpainting to "
                            f"{len(inpainting_regions)} bounded source region(s)."
                        )
                        processing_notes.append(
                            f"{inpainting_backend_label} licence basis: "
                            f"{self._inpainting_licence_reference()}."
                        )
                    else:
                        processing_notes.append(
                            f"{inpainting_backend_label} fallback selected: "
                            f"{outcome.fallback_reason}; used clean source windows."
                        )
                        render_clips = self._watermark_free_clip_plan(
                            brief,
                            source_regions,
                            source_duration_seconds=source_media.duration_seconds,
                        )
                else:
                    if (
                        source_regions
                        and self.settings.video_inpainting_backend
                        in {"propainter_local", "propainter_remote", "vsr_local"}
                    ):
                        processing_notes.append(
                            "AI inpainting skipped because no active exact-source rights "
                            "grant covered this route; used clean source windows."
                        )
                    render_clips = self._watermark_free_clip_plan(
                        brief,
                        source_regions,
                        source_duration_seconds=source_media.duration_seconds,
                    )
                render_duration_seconds = sum(
                    clip.duration_seconds for clip in render_clips
                )
            job = {
                "compositionId": self.settings.remotion_composition_id,
                "outputPath": str(output_path),
                "publicDir": str(work_dir),
                "inputProps": self._map_brief_to_props(
                    brief,
                    render_source_path.name,
                    source_width=source_media.width,
                    source_height=source_media.height,
                    clips=render_clips,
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
                processing_notes=processing_notes,
            )
        finally:
            self._cleanup(source_path, inpainted_source_path, job_path)

        if result.get("status") != "success" or not output_path.exists():
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id=render_id,
                error_message=str(
                    result.get("message") or "Remotion render did not produce an output file"
                ),
                processing_notes=processing_notes,
            )

        try:
            processing_notes.extend(
                await self._clean_configured_source_watermark(
                    output_path,
                    brief,
                    duration_seconds=render_duration_seconds,
                    destination_platform=destination_platform,
                )
            )
            if self.settings.render_audio_normalization_enabled:
                await self._normalize_audio(output_path)
            await self._fit_for_approval_delivery(
                output_path,
                duration_seconds=render_duration_seconds,
            )
            media_info = await validate_rendered_media(output_path, self.settings)
        except Exception as exc:  # noqa: BLE001 - returned as a typed render failure
            output_path.unlink(missing_ok=True)
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id=render_id,
                error_message=f"Rendered media validation failed: {exc.__class__.__name__}",
                processing_notes=processing_notes,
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
            processing_notes=processing_notes,
        )

    async def _clean_configured_source_watermark(
        self,
        output_path: Path,
        brief: CreativeBrief,
        *,
        duration_seconds: float | None = None,
        destination_platform: Platform | None = None,
    ) -> tuple[str, ...]:
        """Remove detected source-mark windows with clean timeline edits."""

        source_account = brief.source.origin_account.casefold().lstrip("@")
        if not self._should_clean_source_watermark(brief):
            return ()

        # Excising the mark is as destructive to the source creator's credit as
        # inpainting it, so it needs the same active exact-source grant.
        excision_grant = self._source_excision_grant(
            brief,
            destination_platform=destination_platform,
        )
        if excision_grant is None:
            return (
                "Source-mark excision skipped because no active exact-source rights "
                f"grant covered this route for @{source_account}.",
            )

        resolved_duration = (
            duration_seconds
            if duration_seconds is not None
            else sum(clip.duration_seconds for clip in brief.clips)
        )
        learned = self._watermark_cleanup_intervals(brief)
        detected = await self._detect_watermark_cleanup_regions(
            output_path,
            duration_seconds=resolved_duration,
        )
        regions = self._extend_detected_regions_with_learned_intervals(
            detected,
            learned,
            duration_seconds=resolved_duration,
        )
        if not regions:
            return ()

        cleaned_path = output_path.with_name(f"{output_path.stem}.cleaned.mp4")
        cleaned_path.unlink(missing_ok=True)
        filter_graph = self._watermark_excision_filter_graph(
            regions,
            duration_seconds=resolved_duration,
        )
        # Capped CRF: the excised short is already the delivery candidate, so
        # bounding it here keeps the separate delivery transcode from running.
        delivery_bitrate = self._delivery_video_bitrate(resolved_duration)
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
            "[outa]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-maxrate",
            str(delivery_bitrate),
            "-bufsize",
            str(delivery_bitrate * 2),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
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

        return (
            f"Excised the configured center-bottom source mark for @{source_account} "
            f"from {len(regions)} rendered window(s) under rights grant "
            f"{excision_grant.grant_id}.",
        )

    def _should_clean_source_watermark(self, brief: CreativeBrief) -> bool:
        """Require evidence before applying destructive source-mark cleanup.

        The account allowlist enables a focused scan, but it is not proof that
        every video from that account contains a removable mark. A bright
        scoreboard, audience area, or editorial graphic can otherwise be
        mistaken for a watermark and permanently damage clean footage. Vision
        confirmation or explicit reviewer feedback is required when analysis is
        available; older briefs without analysis retain the historical behavior.
        """

        source_account = brief.source.origin_account.casefold().lstrip("@")
        if source_account not in self.settings.source_watermark_cleanup_accounts:
            return False
        if feedback_requires_clean_source_substitution(self.settings):
            return False

        analysis = brief.source.media_analysis
        assessment = analysis.visual_assessment if analysis is not None else None
        if assessment is None:
            return True
        if assessment.foreign_watermark_visible:
            return True
        return bool(load_feedback_watermark_intervals(brief.source, self.settings))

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
    def _source_scan_window(
        brief: CreativeBrief,
        *,
        duration_seconds: float,
    ) -> tuple[float, float]:
        """Bound the source scan to the window the clip plan can actually use.

        ``_watermark_free_clip_plan`` only consults regions inside the approved
        window, so decoding the rest of a long source buys nothing and costs
        roughly 86 KiB of buffered mask per scanned frame. The window is padded
        by the detector's own lead/tail so an animation that straddles an edge
        still produces its full region.
        """

        analysis = brief.source.media_analysis
        approved_start = (
            analysis.recommended_start_time if analysis is not None else 0.0
        )
        approved_end = (
            analysis.recommended_end_time if analysis is not None else duration_seconds
        )
        window_start = max(
            approved_start,
            min(clip.start_time for clip in brief.clips),
        )
        window_end = max(
            window_start,
            min(
                approved_end,
                duration_seconds - _WATERMARK_SOURCE_END_GUARD_SECONDS,
            ),
        )
        return (
            max(0.0, window_start - _WATERMARK_TAIL_SECONDS),
            min(duration_seconds, window_end + _WATERMARK_LEAD_SECONDS),
        )

    async def _detect_source_watermark_regions(
        self,
        source_path: Path,
        *,
        duration_seconds: float,
        scan_start: float = 0.0,
        scan_end: float | None = None,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Detect source-time mark windows after mirroring the vertical render fit."""

        window_start = max(0.0, min(scan_start, max(0.0, duration_seconds)))
        window_end = (
            max(0.0, duration_seconds)
            if scan_end is None
            else max(window_start, min(scan_end, max(0.0, duration_seconds)))
        )
        window_duration = window_end - window_start

        # Decimate before scaling: a full-length source would otherwise be
        # rescaled to 1080x1920 at its native frame rate only to have most of
        # those frames discarded, which alone can exhaust the analysis timeout.
        mask_filter = (
            f"fps={_WATERMARK_SCAN_FPS},"
            "scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,"
            f"crop={_WATERMARK_SCAN_WIDTH}:{_WATERMARK_SCAN_HEIGHT}:"
            f"{_WATERMARK_SCAN_X}:{_WATERMARK_SCAN_Y},"
            "format=yuv444p,"
            "geq=lum='if(gt(lum(X,Y),170)*lt(abs(cb(X,Y)-128),40)*"
            "lt(abs(cr(X,Y)-128),40),255,0)':cb=128:cr=128,format=gray"
        )
        max_frames = math.ceil(window_duration * _WATERMARK_SCAN_FPS) + 1
        command = [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{window_start:.3f}",
            "-i",
            str(source_path),
            "-vf",
            mask_filter,
            "-an",
            "-frames:v",
            str(max_frames),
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
            timeout_message="source watermark timing analysis timed out",
        )
        if process.returncode != 0:
            raise RuntimeError("source watermark timing analysis failed")
        if len(stdout) > max_frames * _WATERMARK_SCAN_WIDTH * _WATERMARK_SCAN_HEIGHT:
            raise RuntimeError("source watermark timing analysis exceeded its frame bound")
        regions = await asyncio.to_thread(
            self._watermark_regions_from_mask_bytes,
            stdout,
            duration_seconds=window_duration,
        )
        if not window_start:
            return regions
        return tuple(
            _WatermarkCleanupRegion(
                start=region.start + window_start,
                end=region.end + window_start,
                y_position=region.y_position,
            )
            for region in regions
        )

    def _source_inpainting_grant(
        self,
        brief: CreativeBrief,
        *,
        destination_platform: Platform | None,
    ) -> RightsGrant | None:
        """Require the exact source route to have active derivative-edit rights."""

        if (
            self.settings.video_inpainting_backend
            not in {"propainter_local", "propainter_remote", "vsr_local"}
        ):
            return None
        return self._source_excision_grant(
            brief,
            destination_platform=destination_platform,
        )

    def _source_excision_grant(
        self,
        brief: CreativeBrief,
        *,
        destination_platform: Platform | None,
    ) -> RightsGrant | None:
        """Require the exact source route to have active derivative-edit rights.

        Timeline excision removes the source creator's identifying mark just as
        permanently as inpainting does, so both alterations fail closed on the
        same ledger lookup.
        """

        if destination_platform is None or not self.settings.source_rights_confirmed:
            return None
        source_account = brief.source.origin_account.casefold().lstrip("@")
        if (
            source_account not in self.settings.source_watermark_cleanup_accounts
            or source_account not in self.settings.approved_source_accounts
        ):
            return None
        return RightsLedger(self.settings.rights_ledger_path).active_grant_for(
            source_account=source_account,
            source_platform=brief.source.platform,
            destination_platform=destination_platform,
            destination_territory=self.settings.destination_territory,
        )

    def _inpainting_licence_reference(self) -> str:
        """Return the non-secret licence basis recorded with an applied repair."""

        reference = getattr(self._inpainting_adapter, "license_reference", None)
        return reference or "unrecorded"

    @staticmethod
    def _source_inpainting_regions(
        regions: tuple[_WatermarkCleanupRegion, ...],
        *,
        source_width: int,
        source_height: int,
    ) -> tuple[InpaintingRegion, ...]:
        """Map detector coordinates from the 1080x1920 contain fit to source pixels."""

        if source_width <= 0 or source_height <= 0:
            return ()
        scale = min(
            VERTICAL_WIDTH / source_width,
            VERTICAL_HEIGHT / source_height,
        )
        displayed_width = source_width * scale
        displayed_height = source_height * scale
        pad_x = (VERTICAL_WIDTH - displayed_width) / 2
        pad_y = (VERTICAL_HEIGHT - displayed_height) / 2

        mapped: list[InpaintingRegion] = []
        for region in regions:
            x_start = max(
                0,
                math.floor((_WATERMARK_SCAN_X - pad_x) / scale),
            )
            y_start = max(
                0,
                math.floor((region.y_position - pad_y) / scale),
            )
            x_end = min(
                source_width,
                math.ceil(
                    (_WATERMARK_SCAN_X + _WATERMARK_CLEANUP_WIDTH - pad_x)
                    / scale
                ),
            )
            y_end = min(
                source_height,
                math.ceil(
                    (region.y_position + _WATERMARK_CLEANUP_HEIGHT - pad_y)
                    / scale
                ),
            )
            if x_end <= x_start or y_end <= y_start:
                continue
            mapped.append(
                InpaintingRegion(
                    start_time=region.start,
                    end_time=region.end,
                    x=x_start,
                    y=y_start,
                    width=x_end - x_start,
                    height=y_end - y_start,
                )
            )
        return tuple(mapped)

    @staticmethod
    def _watermark_free_clip_plan(
        brief: CreativeBrief,
        regions: tuple[_WatermarkCleanupRegion, ...],
        *,
        source_duration_seconds: float,
    ) -> tuple[VideoEditClip, ...]:
        """Fill the target duration from clean chronological source windows."""

        if not regions:
            return tuple(brief.clips)
        if not any(
            clip.start_time < region.end and clip.end_time > region.start
            for clip in brief.clips
            for region in regions
        ):
            return tuple(brief.clips)

        target_duration = min(
            MAX_TARGET_RENDER_SECONDS,
            sum(clip.duration_seconds for clip in brief.clips),
        )
        analysis = brief.source.media_analysis
        approved_start = (
            analysis.recommended_start_time if analysis is not None else 0.0
        )
        approved_end = (
            analysis.recommended_end_time
            if analysis is not None
            else source_duration_seconds
        )
        window_start = max(
            approved_start,
            min(clip.start_time for clip in brief.clips),
        )
        window_end = max(
            window_start,
            min(
                approved_end,
                source_duration_seconds - _WATERMARK_SOURCE_END_GUARD_SECONDS,
            ),
        )
        clean_windows: list[tuple[float, float]] = []
        cursor = window_start
        for region in regions:
            if region.end <= window_start or region.start >= window_end:
                continue
            if region.start - cursor >= 0.75:
                clean_windows.append((cursor, min(region.start, window_end)))
            cursor = max(cursor, region.end)
        if window_end - cursor >= 0.75:
            clean_windows.append((cursor, window_end))

        planned: list[VideoEditClip] = []
        remaining = target_duration
        for start, end in clean_windows:
            if remaining < 0.75:
                break
            selected_end = min(end, start + remaining)
            if selected_end - start < 0.75:
                continue
            planned.append(
                VideoEditClip(
                    start_time=round(start, 3),
                    end_time=round(selected_end, 3),
                    overlay_text=None,
                    role=VideoEditRole.PRIMARY,
                    playback_rate=1.0,
                )
            )
            remaining -= selected_end - start

        planned_duration = sum(clip.duration_seconds for clip in planned)
        if planned_duration < MIN_TARGET_RENDER_SECONDS:
            raise RuntimeError(
                "approved source window does not contain enough watermark-free "
                "footage for a short"
            )
        if planned_duration > MAX_TARGET_RENDER_SECONDS:
            raise RuntimeError("watermark-free clip plan exceeds the render limit")
        if any(
            clip.start_time < approved_start - SOURCE_END_TOLERANCE_SECONDS
            or clip.end_time > approved_end + SOURCE_END_TOLERANCE_SECONDS
            for clip in planned
        ):
            raise RuntimeError(
                "watermark-free clip plan escaped the approved source window"
            )
        return tuple(planned)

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
                        _WATERMARK_SCAN_Y + median_seed_y - 35,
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
        # A frame is only ever accepted when its bright-pixel total falls in
        # this band, so counting it in C first skips the interpreted integral
        # image for the overwhelming majority of frames.
        bright_total = bytes(frame).translate(_WATERMARK_BRIGHT_TABLE).count(1)
        if not (
            _WATERMARK_MIN_BRIGHT_PIXELS
            <= bright_total
            <= _WATERMARK_MAX_BRIGHT_PIXELS
        ):
            return None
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
    def _watermark_excision_filter_graph(
        regions: tuple[_WatermarkCleanupRegion, ...],
        *,
        duration_seconds: float,
    ) -> str:
        """Build an A/V concat graph that keeps only watermark-free windows."""

        keep_intervals: list[tuple[float, float]] = []
        cursor = 0.0
        for region in regions:
            if region.start - cursor >= 0.05:
                keep_intervals.append((cursor, region.start))
            cursor = max(cursor, region.end)
        if duration_seconds - cursor >= 0.05:
            keep_intervals.append((cursor, duration_seconds))

        kept_duration = sum(end - start for start, end in keep_intervals)
        if kept_duration < MIN_TARGET_RENDER_SECONDS:
            raise RuntimeError(
                "removing detected source marks would make the render too short"
            )
        if not keep_intervals or kept_duration >= duration_seconds - 0.05:
            raise RuntimeError("detected source-mark windows could not be excised")

        segment_count = len(keep_intervals)
        filters = [
            f"[0:v]split={segment_count}"
            + "".join(f"[video_source_{index}]" for index in range(segment_count)),
            f"[0:a]asplit={segment_count}"
            + "".join(f"[audio_source_{index}]" for index in range(segment_count)),
        ]
        concat_inputs: list[str] = []
        for index, (start, end) in enumerate(keep_intervals):
            filters.extend(
                [
                    f"[video_source_{index}]trim=start={start:.3f}:end={end:.3f},"
                    f"setpts=PTS-STARTPTS[video_{index}]",
                    f"[audio_source_{index}]atrim=start={start:.3f}:end={end:.3f},"
                    f"asetpts=PTS-STARTPTS[audio_{index}]",
                ]
            )
            concat_inputs.extend([f"[video_{index}]", f"[audio_{index}]"])
        filters.append(
            "".join(concat_inputs)
            + f"concat=n={segment_count}:v=1:a=1[outv][outa]"
        )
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

    def _delivery_video_bitrate(self, duration_seconds: float) -> int:
        """Return the video bitrate that keeps a muxed review file deliverable."""

        target_total_bps = int(
            self.settings.telegram_max_video_bytes
            * 8
            * 0.88
            / max(duration_seconds, 1.0)
        )
        return max(500_000, target_total_bps - 256_000)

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
        video_bitrate = self._delivery_video_bitrate(duration_seconds)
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
        clips: tuple[VideoEditClip, ...] | None = None,
    ) -> dict[str, Any]:
        """Translate a CreativeBrief into AlcarazEdit composition input props."""

        resolved_clips = clips or tuple(brief.clips)
        clean_footage = feedback_prefers_clean_footage(self.settings)
        burn_hook_text = self.settings.render_burn_hook_text and not clean_footage
        editorial_edit = any(
            clip.role == VideoEditRole.REPLAY for clip in resolved_clips
        )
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
                for clip in resolved_clips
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
