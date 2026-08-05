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
import re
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


# The only source codec the renderer is trusted to decode frame-for-frame.
# Remotion draws frames through Chromium, whose HEVC support depends on the
# host's decoders and degrades by holding the last decoded frame rather than by
# failing: a 32s HEVC source rendered to a video that froze for 12 seconds in
# the middle while ffmpeg read the same file cleanly end to end. A silently
# frozen render is worse than a slow one, so anything that is not H.264 is
# re-encoded before it reaches the renderer.
_RENDERABLE_SOURCE_CODEC = "h264"

# --- Scan geometry --------------------------------------------------------
# Every scan crops the same rectangle out of the normalised 1080x1920 vertical
# fit, so a template captured from one source resolution matches a clip of any
# other resolution without rescaling the template itself.
_WATERMARK_SCAN_X = 380
_WATERMARK_SCAN_Y = 1400
_WATERMARK_SCAN_WIDTH = 330
_WATERMARK_SCAN_HEIGHT = 260
_WATERMARK_SCAN_FPS = 4
_WATERMARK_FRAME_PIXELS = _WATERMARK_SCAN_WIDTH * _WATERMARK_SCAN_HEIGHT
_WATERMARK_LEAD_SECONDS = 2.0
_WATERMARK_TAIL_SECONDS = 3.25
_WATERMARK_SOURCE_END_GUARD_SECONDS = 2.5
_WATERMARK_CLEANUP_WIDTH = 330
_WATERMARK_CLEANUP_HEIGHT = 160
# Headroom kept above the matched template so the cleanup box also covers the
# mark's soft edges and any drop shadow the mask threshold discarded.
_WATERMARK_CLEANUP_TOP_PADDING = 35

# --- Mask prefilter -------------------------------------------------------
# ffmpeg reduces each scan frame to one byte per pixel before Python ever sees
# it, so the detector never decodes real video.  Two channels are kept:
#   * neutral   - bright, low-chroma pixels (white/grey wordmarks and text);
#   * saturated - mid-bright, strongly coloured pixels, so a magenta/red/green
#     bar survives instead of being erased by a neutral-only threshold.
# Capture and matching share this filter, which is what makes a stored template
# pixel-consistent with a live scan.
_WATERMARK_MASK_LUMA_MIN = 170
_WATERMARK_MASK_NEUTRAL_CHROMA_MAX = 40
_WATERMARK_MASK_SATURATED_LUMA_MIN = 60
# Chroma distance a pixel needs before the saturated channel keeps it.  This
# has to clear painted court surfaces by a real margin: a typical hard-court
# blue sits near |cr-128| = 52 as stored in a limited-range yuv420p source,
# while the reference magenta bar peaks above 100.
_WATERMARK_MASK_SATURATED_CHROMA_MIN = 75
_WATERMARK_MASK_TABLE = bytes(1 if value > 127 else 0 for value in range(256))

# --- Per-account template matching ----------------------------------------
# Detection asks "is this THAT creator's wordmark?", never "is this an
# overlay?".  Broadcast furniture - scoreboards, sponsor boards, painted court
# text - cannot answer yes by construction, because it does not have the shape
# of the stored mark, and camera motion is irrelevant because the comparison is
# positional and per-frame.
#
# Templates are operator-supplied and live outside the repository, under
# ``Settings.source_watermark_template_dir``, one file per source account.  No
# template means no detection: the scan is skipped entirely and nothing is ever
# edited.
_WATERMARK_TEMPLATE_SUFFIX = ".wmtemplate.pgm"
_WATERMARK_TEMPLATE_PREVIEW_SUFFIX = ".wmtemplate.preview.png"
_WATERMARK_TEMPLATE_HANDLE_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
# Variant label for a second mark belonging to the same account, as in
# ``<handle>@<variant>.wmtemplate.pgm``.
_WATERMARK_TEMPLATE_VARIANT_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
# Matching metric is intersection over union between the stored mark mask and
# the live frame mask inside the mark's own bounding box.  Bare overlap would
# let a large bright scoreboard "contain" a small wordmark and score 1.0; IoU
# charges for every lit pixel the mark does not explain, so a region several
# times the mark's size can never clear the bar.
#
# Measured on the reference clip: the fully-formed mark scores 0.82-0.94, the
# half-drawn animation frames on either side of it score 0.32-0.38, a frame
# flashed to full white scores 0.28, and every watermark-free frame scores
# below 0.06.  0.60 sits above all of those and below the mark's core.
_WATERMARK_TEMPLATE_MIN_IOU = 0.60
# A solid template would defeat IoU: for a window that is lit everywhere, IoU
# equals the template's own fill density, so a template denser than the
# threshold would match any saturated rectangle.  Templates are rejected above
# this density, which is strictly below _WATERMARK_TEMPLATE_MIN_IOU, so a
# flooded window can never satisfy the metric.
_WATERMARK_TEMPLATE_MAX_FILL_DENSITY = 0.45
# Population bounds. Too few pixels is not a distinctive shape; too many means
# the capture swallowed background instead of isolating the mark.
_WATERMARK_TEMPLATE_MIN_PIXELS = 300
_WATERMARK_TEMPLATE_MAX_PIXELS = 30_000
# Positional search window, in normalised 1080x1920 pixels, applied in both x
# and y.  It absorbs encoder wobble and a creator nudging the mark slightly
# between uploads without letting the match wander onto unrelated geometry.
_WATERMARK_TEMPLATE_SEARCH_RADIUS = 5
# Temporal rule. The mark animates - it fades and pulses in and out - so its
# first and last frames match weakly. Only the strong core has to clear the
# IoU bar, and it has to do so for this many consecutive scan frames
# (0.75s at _WATERMARK_SCAN_FPS) before the existing LEAD/TAIL padding is
# applied around it.
_WATERMARK_TEMPLATE_MIN_RUN_FRAMES = 3
# Upper bound on an accepted run. A mark that matches for longer than this is
# treated as permanently composited and left alone: excising it would consume
# the whole clip, and the shape match - not the duration - is what makes the
# detection safe in the first place.
_WATERMARK_TEMPLATE_MAX_RUN_SECONDS = 8.0
# Boundary growth. The core run only contains frames where the mark is fully
# drawn; its fade-in and fade-out frames match too weakly to clear
# _WATERMARK_TEMPLATE_MIN_IOU, so the repaired window has to reach past the
# core or the mark's ghost survives at both ends.
#
# Growth walks outward from a confirmed core one scan frame at a time and stops
# at the first frame below this score, which tracks the mark's actual fade
# instead of assuming a fixed duration.  A fixed pad cannot do that job: the
# measured mark on the reference clip is visible for 2.25s while the previous
# 2.0s/3.25s pad repaired 6.0s, so 3.75s of clean footage was rewritten for
# nothing - visibly, because inpainting a region with no mark in it still
# alters the footage.
#
# This threshold sits below the highest score clean footage reaches (0.36
# measured), which is safe *only* because growth can never create a region.  It
# widens a window that a 3-frame core at 0.60 already justified; a clip with no
# core is never grown, so the weaker bar is never load-bearing on its own.
_WATERMARK_TEMPLATE_FADE_IOU = 0.25
# Hard cap on growth per side, so a faint long-lived partial match cannot drag
# the repaired window across the clip.
_WATERMARK_TEMPLATE_MAX_FADE_SECONDS = 2.0
# Slack added outside the grown window for the mark's soft edges and for the
# sub-frame boundary the 4fps scan cannot resolve.  Two scan periods.
_WATERMARK_TEMPLATE_BOUNDARY_PAD_SECONDS = 2 / _WATERMARK_SCAN_FPS


@dataclass(frozen=True, slots=True)
class _WatermarkCleanupRegion:
    """A bounded rendered-time cleanup window and its detected top edge."""

    start: float
    end: float
    y_position: int


@dataclass(frozen=True, slots=True)
class _WatermarkTemplate:
    """One creator's mark, stored as a binary mask in the normalised scan crop.

    ``rows`` holds exactly ``height`` rows of ``width`` bytes, each byte 0 or 1,
    covering the mark's tight bounding box at ``(x, y)`` inside the scan crop.
    """

    account: str
    x: int
    y: int
    width: int
    height: int
    population: int
    rows: tuple[bytes, ...]

    @property
    def fill_density(self) -> float:
        """Return the fraction of the bounding box the mark actually occupies."""

        return self.population / (self.width * self.height)


@dataclass(frozen=True, slots=True)
class _WatermarkMatchPlan:
    """Precomputed shifted-template and window bitmaps for one template.

    Each candidate offset contributes two full-crop bitmaps: the template
    itself, and the solid rectangle it occupies.  Both are built once per scan
    so the per-frame cost is a pair of big-integer AND/popcount pairs per
    offset, with no Python-level pixel loop anywhere.
    """

    offsets: tuple[tuple[int, int], ...]
    templates: tuple[int, ...]
    windows: tuple[int, ...]
    probe: int
    population: int
    minimum_intersection: int
    fade_minimum_intersection: int


def _watermark_mask_filter(*, fit_vertical: bool) -> str:
    """Build the ffmpeg prefilter that reduces a scan crop to a 1-bit mask.

    ``fit_vertical`` mirrors the render-time 1080x1920 contain fit so that
    source-time scans, rendered-time scans and template capture all agree on
    where the scan crop lands.
    """

    neutral = (
        f"gt(lum(X,Y),{_WATERMARK_MASK_LUMA_MIN})"
        f"*lt(abs(cb(X,Y)-128),{_WATERMARK_MASK_NEUTRAL_CHROMA_MAX})"
        f"*lt(abs(cr(X,Y)-128),{_WATERMARK_MASK_NEUTRAL_CHROMA_MAX})"
    )
    saturated = (
        f"gt(lum(X,Y),{_WATERMARK_MASK_SATURATED_LUMA_MIN})"
        "*gt(max(abs(cb(X,Y)-128),abs(cr(X,Y)-128)),"
        f"{_WATERMARK_MASK_SATURATED_CHROMA_MIN})"
    )
    # Decimate before scaling: a full-length source would otherwise be rescaled
    # at its native frame rate only to have most frames discarded, which alone
    # can exhaust the analysis timeout.
    fit = (
        (
            f"scale={VERTICAL_WIDTH}:{VERTICAL_HEIGHT}:"
            "force_original_aspect_ratio=decrease,"
            f"pad={VERTICAL_WIDTH}:{VERTICAL_HEIGHT}:(ow-iw)/2:(oh-ih)/2:black,"
        )
        if fit_vertical
        else ""
    )
    return (
        f"fps={_WATERMARK_SCAN_FPS},"
        f"{fit}"
        f"crop={_WATERMARK_SCAN_WIDTH}:{_WATERMARK_SCAN_HEIGHT}:"
        f"{_WATERMARK_SCAN_X}:{_WATERMARK_SCAN_Y},"
        "format=yuv444p,"
        f"geq=lum='if({neutral}+{saturated},255,0)':cb=128:cr=128,format=gray"
    )


def normalize_watermark_template_handle(account: str) -> str | None:
    """Return the filesystem-safe template handle for a source account.

    Normalisation matches ``Settings.source_watermark_cleanup_accounts`` so the
    allowlist and the template directory are keyed identically.  Anything that
    is not a plain handle - a path separator, a traversal segment, an empty
    string - returns ``None`` rather than a sanitised guess.
    """

    handle = account.strip().casefold().lstrip("@")
    if not _WATERMARK_TEMPLATE_HANDLE_PATTERN.fullmatch(handle):
        return None
    return handle


def encode_watermark_template_pgm(mask: bytes) -> bytes:
    """Serialise a scan-crop mask as a binary PGM (P5) template file."""

    if len(mask) != _WATERMARK_FRAME_PIXELS:
        raise ValueError("watermark template mask has the wrong pixel count")
    header = (
        f"P5\n{_WATERMARK_SCAN_WIDTH} {_WATERMARK_SCAN_HEIGHT}\n255\n"
    ).encode("ascii")
    return header + bytes(255 if value else 0 for value in mask)


def decode_watermark_template_pgm(payload: bytes) -> bytes:
    """Return the scan-crop mask bytes (0 or 1) held in a binary PGM template."""

    if not payload.startswith(b"P5"):
        raise RuntimeError("watermark template is not a binary PGM file")
    fields: list[int] = []
    cursor = 2
    while len(fields) < 3:
        while cursor < len(payload) and payload[cursor : cursor + 1].isspace():
            cursor += 1
        if cursor < len(payload) and payload[cursor : cursor + 1] == b"#":
            while cursor < len(payload) and payload[cursor : cursor + 1] != b"\n":
                cursor += 1
            continue
        start = cursor
        while cursor < len(payload) and not payload[cursor : cursor + 1].isspace():
            cursor += 1
        token = payload[start:cursor]
        if not token.isdigit():
            raise RuntimeError("watermark template has a malformed PGM header")
        fields.append(int(token))
    width, height, maximum = fields
    if (
        width != _WATERMARK_SCAN_WIDTH
        or height != _WATERMARK_SCAN_HEIGHT
        or maximum != 255
    ):
        raise RuntimeError(
            "watermark template was not captured in the normalised scan crop"
        )
    pixels = payload[cursor + 1 :]
    if len(pixels) != _WATERMARK_FRAME_PIXELS:
        raise RuntimeError("watermark template has a truncated pixel payload")
    return pixels.translate(_WATERMARK_MASK_TABLE)


def build_watermark_template(account: str, mask: bytes) -> _WatermarkTemplate:
    """Validate a scan-crop mask and reduce it to a matchable template.

    The population and density bounds are what stop a useless or dangerous
    template from ever reaching the matcher: a nearly empty mask has no shape
    to match, and a mask denser than ``_WATERMARK_TEMPLATE_MAX_FILL_DENSITY``
    would let a flooded window clear the IoU threshold on brightness alone.
    """

    if len(mask) != _WATERMARK_FRAME_PIXELS:
        raise RuntimeError("watermark template mask has the wrong pixel count")
    rows = [
        mask[offset : offset + _WATERMARK_SCAN_WIDTH]
        for offset in range(0, _WATERMARK_FRAME_PIXELS, _WATERMARK_SCAN_WIDTH)
    ]
    lit_rows = [index for index, row in enumerate(rows) if any(row)]
    if not lit_rows:
        raise RuntimeError("watermark template mask is empty")
    top = lit_rows[0]
    bottom = lit_rows[-1]
    left = min(row.index(1) for row in rows[top : bottom + 1] if any(row))
    right = max(
        len(row) - 1 - row[::-1].index(1)
        for row in rows[top : bottom + 1]
        if any(row)
    )
    width = right - left + 1
    height = bottom - top + 1
    cropped = tuple(row[left : right + 1] for row in rows[top : bottom + 1])
    population = sum(sum(row) for row in cropped)
    if not (
        _WATERMARK_TEMPLATE_MIN_PIXELS
        <= population
        <= _WATERMARK_TEMPLATE_MAX_PIXELS
    ):
        raise RuntimeError(
            "watermark template population is outside the supported range"
        )
    template = _WatermarkTemplate(
        account=account,
        x=left,
        y=top,
        width=width,
        height=height,
        population=population,
        rows=cropped,
    )
    if template.fill_density > _WATERMARK_TEMPLATE_MAX_FILL_DENSITY:
        raise RuntimeError(
            "watermark template is too solid to distinguish from a lit rectangle"
        )
    return template


def _watermark_rectangle_bits(
    *,
    x: int,
    y: int,
    rows: tuple[bytes, ...],
) -> int:
    """Place ``rows`` at ``(x, y)`` inside an otherwise empty scan-crop bitmap."""

    buffer = bytearray(_WATERMARK_FRAME_PIXELS)
    for index, row in enumerate(rows):
        offset = (y + index) * _WATERMARK_SCAN_WIDTH + x
        buffer[offset : offset + len(row)] = row
    return int.from_bytes(bytes(buffer), "big")


def _watermark_match_plan(template: _WatermarkTemplate) -> _WatermarkMatchPlan:
    """Precompute every candidate offset's template and window bitmap."""

    radius = _WATERMARK_TEMPLATE_SEARCH_RADIUS
    solid = tuple(b"\x01" * template.width for _ in range(template.height))
    offsets: list[tuple[int, int]] = []
    templates: list[int] = []
    windows: list[int] = []
    for delta_y in range(-radius, radius + 1):
        for delta_x in range(-radius, radius + 1):
            x = template.x + delta_x
            y = template.y + delta_y
            if x < 0 or y < 0:
                continue
            if x + template.width > _WATERMARK_SCAN_WIDTH:
                continue
            if y + template.height > _WATERMARK_SCAN_HEIGHT:
                continue
            offsets.append((delta_x, delta_y))
            templates.append(
                _watermark_rectangle_bits(x=x, y=y, rows=template.rows)
            )
            windows.append(_watermark_rectangle_bits(x=x, y=y, rows=solid))
    if not offsets:
        raise RuntimeError("watermark template does not fit the scan crop")
    probe_x = max(0, template.x - radius)
    probe_y = max(0, template.y - radius)
    probe_width = min(
        _WATERMARK_SCAN_WIDTH - probe_x,
        template.width + 2 * radius,
    )
    probe_height = min(
        _WATERMARK_SCAN_HEIGHT - probe_y,
        template.height + 2 * radius,
    )
    probe = _watermark_rectangle_bits(
        x=probe_x,
        y=probe_y,
        rows=tuple(b"\x01" * probe_width for _ in range(probe_height)),
    )
    # A frame cannot reach the IoU threshold unless the intersection alone does,
    # because the union is never smaller than the template's population.  That
    # makes a single popcount over the dilated search window a sound reject for
    # the overwhelming majority of frames.
    minimum_intersection = math.ceil(
        _WATERMARK_TEMPLATE_MIN_IOU * template.population
    )
    return _WatermarkMatchPlan(
        offsets=tuple(offsets),
        templates=tuple(templates),
        windows=tuple(windows),
        probe=probe,
        population=template.population,
        minimum_intersection=minimum_intersection,
        # Boundary growth scores a handful of frames next to an accepted core,
        # so it needs the same sound reject at its own lower threshold.
        fade_minimum_intersection=math.ceil(
            _WATERMARK_TEMPLATE_FADE_IOU * template.population
        ),
    )


def _watermark_frame_bits(payload: bytes, frame_index: int) -> int:
    """Read one scan frame out of the mask payload as a bitmap integer."""

    offset = frame_index * _WATERMARK_FRAME_PIXELS
    return int.from_bytes(
        payload[offset : offset + _WATERMARK_FRAME_PIXELS].translate(
            _WATERMARK_MASK_TABLE
        ),
        "big",
    )


def _watermark_best_offset(
    frame: int,
    plan: _WatermarkMatchPlan,
    *,
    minimum_intersection: int,
) -> tuple[float, int]:
    """Score one frame against every candidate offset, best IoU wins.

    ``minimum_intersection`` is a sound reject rather than a heuristic: IoU can
    never exceed ``intersection / population`` because the union is never
    smaller than the template's own population.
    """

    best_score = 0.0
    best_delta_y = 0
    for index, (_delta_x, delta_y) in enumerate(plan.offsets):
        intersection = (frame & plan.templates[index]).bit_count()
        if intersection < minimum_intersection:
            continue
        lit = (frame & plan.windows[index]).bit_count()
        union = plan.population + lit - intersection
        score = intersection / union if union else 0.0
        if score > best_score:
            best_score = score
            best_delta_y = delta_y
    return best_score, best_delta_y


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
        transcoded_source_path = work_dir / "source.h264.mp4"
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
            if source_media.video_codec != _RENDERABLE_SOURCE_CODEC:
                original_codec = source_media.video_codec
                await self._transcode_source_for_renderer(
                    source_path,
                    transcoded_source_path,
                    source_codec=original_codec,
                )
                render_source_path = transcoded_source_path
                source_media = await probe_media_file(
                    render_source_path,
                    self.settings,
                )
                processing_notes.append(
                    f"Re-encoded the {original_codec.upper()} source to H.264 so "
                    "the renderer could decode every frame."
                )

            if self._should_clean_source_watermark(brief):
                scan_start, scan_end = self._source_scan_window(
                    brief,
                    duration_seconds=source_media.duration_seconds,
                )
                source_regions = await self._detect_source_watermark_regions(
                    source_path,
                    source_account=brief.source.origin_account,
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
            self._cleanup(
                source_path,
                inpainted_source_path,
                transcoded_source_path,
                job_path,
            )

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
            source_account=source_account,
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

        An installed template is the strongest evidence available, so it is
        accepted on its own. The scan then only ever fires on that one creator's
        stored shape, and it returns nothing at all when no template is
        installed - so "scan this account" cannot become "edit this footage".

        A vision verdict cannot stand in for that. The distinction that matters
        here is creator mark versus broadcaster mark: an ATP, WTA, Wimbledon or
        Roland Garros logo, a sponsor board and a tournament scoreboard all
        belong in the footage, and only a reposting creator's own wordmark has
        to come out. The local vision model does not draw that line - measured,
        it reports a foreign watermark for frames carrying nothing but sponsor
        boards - so gating the scan on it skipped correct removals while adding
        no protection the shape match does not already provide.

        Without a template the historical rule still applies, because
        reviewer-confirmed intervals can drive cleanup on their own.
        """

        source_account = brief.source.origin_account.casefold().lstrip("@")
        if source_account not in self.settings.source_watermark_cleanup_accounts:
            return False
        if feedback_requires_clean_source_substitution(self.settings):
            return False
        if self._watermark_template_paths(source_account):
            return True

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

    def _watermark_template_paths(self, source_account: str) -> tuple[Path, ...]:
        """Return every installed template file for a source account.

        One creator can stamp more than one mark. Measured on the reference
        creator: their YouTube uploads carry a two-line "MADE BY" wordmark with a
        coloured bar, while the same account's TikTok uploads carry a
        single-line variant with a cursor and no bar. Those are different shapes,
        so one stored mask cannot match both and each variant needs its own file.

        The primary file is ``<handle>.wmtemplate.pgm``; additional variants are
        ``<handle>@<variant>.wmtemplate.pgm``. ``@`` is the separator precisely
        because a normalised handle can never contain one, so a variant file can
        never be confused with a different account's primary.

        An empty result is the fail-closed default: with no stored mark there is
        nothing to match, so nothing is detected and no footage is edited.
        """

        handle = normalize_watermark_template_handle(source_account)
        if handle is None:
            return ()
        root = self.settings.source_watermark_template_dir.expanduser()
        if not root.is_dir() or root.is_symlink():
            return ()
        resolved_root = root.resolve()
        found: list[Path] = []
        for candidate in sorted(root.glob(f"*{_WATERMARK_TEMPLATE_SUFFIX}")):
            stem = candidate.name[: -len(_WATERMARK_TEMPLATE_SUFFIX)]
            file_handle, _, variant = stem.partition("@")
            if file_handle != handle:
                continue
            if variant and not _WATERMARK_TEMPLATE_VARIANT_PATTERN.fullmatch(variant):
                continue
            if candidate.is_symlink() or not candidate.is_file():
                continue
            # A resolved path that escapes the configured root is treated as
            # absent rather than as an error, so a stray link cannot widen the
            # scan.
            if not candidate.resolve().is_relative_to(resolved_root):
                continue
            found.append(candidate)
        return tuple(found)

    def _load_watermark_templates(
        self,
        source_account: str,
    ) -> tuple[_WatermarkTemplate, ...]:
        """Load every stored mark for a source account.

        A missing template is silent and safe. A present but unusable template
        raises: that is an installation defect the operator has to see, not a
        licence to fall back on shape-agnostic guessing.
        """

        handle = normalize_watermark_template_handle(source_account)
        paths = self._watermark_template_paths(source_account)
        if not paths:
            return ()
        assert handle is not None  # guaranteed by a non-empty path list
        return tuple(
            build_watermark_template(
                handle,
                decode_watermark_template_pgm(path.read_bytes()),
            )
            for path in paths
        )

    async def _detect_watermark_cleanup_regions(
        self,
        output_path: Path,
        *,
        source_account: str,
        duration_seconds: float,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Locate the account's stored mark in an already-rendered vertical MP4."""

        templates = self._load_watermark_templates(source_account)
        if not templates:
            return ()
        command = [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(output_path),
            "-vf",
            _watermark_mask_filter(fit_vertical=False),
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
        return self._watermark_regions_for_templates(
            stdout,
            templates=templates,
            duration_seconds=duration_seconds,
        )

    @classmethod
    def _watermark_regions_for_templates(
        cls,
        payload: bytes,
        *,
        templates: tuple[_WatermarkTemplate, ...],
        duration_seconds: float,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Match every stored variant against one decoded scan, then merge.

        The scan is decoded once and each variant is matched over it separately,
        so adding a variant costs matching time only - no extra ffmpeg pass. Each
        variant is judged on its own merits at the same threshold, which keeps a
        single variant's behaviour byte-identical to the single-template case.
        """

        regions: list[_WatermarkCleanupRegion] = []
        for template in templates:
            regions.extend(
                cls._watermark_regions_from_mask_bytes(
                    payload,
                    template=template,
                    duration_seconds=duration_seconds,
                )
            )
        if len(templates) == 1:
            return tuple(regions)
        return cls._merge_watermark_cleanup_regions(
            regions,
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
        source_account: str,
        duration_seconds: float,
        scan_start: float = 0.0,
        scan_end: float | None = None,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Detect source-time mark windows after mirroring the vertical render fit."""

        # No installed template means no detection at all: the scan is skipped
        # before ffmpeg is even launched, so an unconfigured account costs
        # nothing and can never produce a destructive edit.
        templates = self._load_watermark_templates(source_account)
        if not templates:
            return ()

        window_start = max(0.0, min(scan_start, max(0.0, duration_seconds)))
        window_end = (
            max(0.0, duration_seconds)
            if scan_end is None
            else max(window_start, min(scan_end, max(0.0, duration_seconds)))
        )
        window_duration = window_end - window_start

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
            _watermark_mask_filter(fit_vertical=True),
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
        if len(stdout) > max_frames * _WATERMARK_FRAME_PIXELS:
            raise RuntimeError("source watermark timing analysis exceeded its frame bound")
        regions = await asyncio.to_thread(
            self._watermark_regions_for_templates,
            stdout,
            templates=templates,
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
        template: _WatermarkTemplate,
        duration_seconds: float,
    ) -> tuple[_WatermarkCleanupRegion, ...]:
        """Match one account's stored mark against every scan frame.

        A frame counts as a hit when the best offset in the positional search
        window reaches ``_WATERMARK_TEMPLATE_MIN_IOU``.  Hits then have to form a
        contiguous run of at least ``_WATERMARK_TEMPLATE_MIN_RUN_FRAMES``, which
        is what separates the mark's strong core from a single lucky frame, and
        the run has to stay under ``_WATERMARK_TEMPLATE_MAX_RUN_SECONDS``.
        """

        if len(payload) % _WATERMARK_FRAME_PIXELS != 0:
            raise RuntimeError("source-watermark detector returned malformed frames")
        # An empty payload means the scan window held no frames - a source
        # shorter than one scan period, or a window starting at the last frame.
        # That is "nothing to look at", not a corrupt payload, so it must not
        # fail the render the way a truncated frame legitimately does.
        if not payload:
            return ()

        plan = _watermark_match_plan(template)
        frame_count = len(payload) // _WATERMARK_FRAME_PIXELS
        hits: dict[int, int] = {}
        for frame_index in range(frame_count):
            frame = _watermark_frame_bits(payload, frame_index)
            # One popcount over the dilated search window bounds the best
            # achievable intersection, and therefore the best achievable IoU.
            if (frame & plan.probe).bit_count() < plan.minimum_intersection:
                continue
            best_score, best_delta_y = _watermark_best_offset(
                frame,
                plan,
                minimum_intersection=plan.minimum_intersection,
            )
            if best_score >= _WATERMARK_TEMPLATE_MIN_IOU:
                hits[frame_index] = best_delta_y

        runs: list[list[int]] = []
        for frame_index in sorted(hits):
            if runs and frame_index == runs[-1][-1] + 1:
                runs[-1].append(frame_index)
            else:
                runs.append([frame_index])

        regions: list[_WatermarkCleanupRegion] = []
        for run in runs:
            if len(run) < _WATERMARK_TEMPLATE_MIN_RUN_FRAMES:
                continue
            first_frame = run[0]
            last_frame = run[-1]
            run_seconds = (last_frame - first_frame) / _WATERMARK_SCAN_FPS
            if run_seconds > _WATERMARK_TEMPLATE_MAX_RUN_SECONDS:
                continue
            # Grow the window outward over the mark's fade, then pad for the
            # sub-frame boundary. Growth needs a confirmed core to attach to, so
            # it can only widen this region - never conjure one.
            grown_first = VideoRenderService._watermark_grown_boundary(
                payload,
                plan,
                core_frame=first_frame,
                step=-1,
                frame_count=frame_count,
            )
            grown_last = VideoRenderService._watermark_grown_boundary(
                payload,
                plan,
                core_frame=last_frame,
                step=1,
                frame_count=frame_count,
            )
            start = max(
                0.0,
                grown_first / _WATERMARK_SCAN_FPS
                - _WATERMARK_TEMPLATE_BOUNDARY_PAD_SECONDS,
            )
            end = min(
                duration_seconds,
                grown_last / _WATERMARK_SCAN_FPS
                + _WATERMARK_TEMPLATE_BOUNDARY_PAD_SECONDS,
            )
            if end - start < 0.25:
                continue
            matched_offsets = sorted(hits[frame_index] for frame_index in run)
            median_delta_y = matched_offsets[len(matched_offsets) // 2]
            regions.append(
                _WatermarkCleanupRegion(
                    start=start,
                    end=end,
                    y_position=VideoRenderService._watermark_cleanup_y_position(
                        template,
                        delta_y=median_delta_y,
                    ),
                )
            )
        return VideoRenderService._merge_watermark_cleanup_regions(
            regions,
            duration_seconds=duration_seconds,
        )

    @staticmethod
    def _watermark_grown_boundary(
        payload: bytes,
        plan: _WatermarkMatchPlan,
        *,
        core_frame: int,
        step: int,
        frame_count: int,
    ) -> int:
        """Walk out from a confirmed core frame while the mark is still fading.

        Stops at the first frame scoring below ``_WATERMARK_TEMPLATE_FADE_IOU``,
        at the clip edge, or at ``_WATERMARK_TEMPLATE_MAX_FADE_SECONDS`` of
        growth, whichever comes first. Only a handful of frames are ever scored,
        so the strict per-frame pre-gate on the main pass stays intact.
        """

        limit = int(
            _WATERMARK_TEMPLATE_MAX_FADE_SECONDS * _WATERMARK_SCAN_FPS
        )
        boundary = core_frame
        for distance in range(1, limit + 1):
            candidate = core_frame + step * distance
            if candidate < 0 or candidate >= frame_count:
                break
            score, _delta_y = _watermark_best_offset(
                _watermark_frame_bits(payload, candidate),
                plan,
                minimum_intersection=plan.fade_minimum_intersection,
            )
            if score < _WATERMARK_TEMPLATE_FADE_IOU:
                break
            boundary = candidate
        return boundary

    @staticmethod
    def _watermark_cleanup_y_position(
        template: _WatermarkTemplate,
        *,
        delta_y: int,
    ) -> int:
        """Anchor the cleanup box on where the template actually matched."""

        return max(
            0,
            min(
                _WATERMARK_SCAN_Y
                + template.y
                + delta_y
                - _WATERMARK_CLEANUP_TOP_PADDING,
                VERTICAL_HEIGHT - _WATERMARK_CLEANUP_HEIGHT,
            ),
        )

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

    async def _transcode_source_for_renderer(
        self,
        source_path: Path,
        destination: Path,
        *,
        source_codec: str,
    ) -> None:
        """Re-encode a source the renderer cannot decode reliably into H.264.

        Chromium decodes HEVC and AV1 only when the host provides a decoder, and
        it fails by repeating the last decoded frame instead of erroring. That
        produced a published-quality render with a 12-second frozen stretch in
        the middle of otherwise clean footage, which no amount of downstream
        validation would have caught: the file is valid, it just stopped moving.
        """

        destination.unlink(missing_ok=True)
        command = [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source_path),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            # Keep the timeline identical: the clip plan was built against the
            # source's own timestamps, so re-timing here would move every cut.
            "-vsync",
            "cfr",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(destination),
        ]
        process = await spawn_process(command)
        await communicate_with_cleanup(
            process,
            timeout_seconds=self.settings.remotion_render_timeout_seconds,
            timeout_message=f"{source_codec} source transcode timed out",
        )
        if process.returncode != 0 or not destination.is_file():
            raise RuntimeError(
                f"could not re-encode the {source_codec} source for the renderer"
            )
        destination.chmod(0o600)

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
