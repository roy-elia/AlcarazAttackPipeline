"""Follow-cam crop track for the voiced edit format.

Reads a source as small greyscale frames, finds where the motion is in each
frame, and turns that into a smoothed horizontal crop centre the Remotion
``VoicedEdit`` composition can follow. Where the motion is too spread out, too
small or too large to trust (a camera pan, a cut, a still frame), the track
marks the span ``letterbox`` so the renderer shows the whole frame instead of
guessing.

Pure Python on purpose: the runtime venv has no numpy, and at 160 pixels wide
and 10 samples a second a 40-second clip is a few million byte comparisons.
ffmpeg runs shell-free with an allowlisted environment.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from services.subprocess_security import minimal_subprocess_environment, resolve_executable

TRACK_VERSION = 2
BAND_ASPECT = 4 / 5  # width / height of the picture band in the 1080x1920 frame

DEFAULT_SAMPLE_FPS = 10.0
DEFAULT_ANALYSIS_WIDTH = 160
DIFF_THRESHOLD = 18  # grey levels; below this a pixel change is noise
ROI_TOP_FRACTION = 0.12  # crowd and sponsor boards above this are not play
MAX_SHIFT = 8  # analysis pixels of camera pan compensated per sample
PAN_NOISE_FLOOR = 1.5  # mean grey-level change of the column profile below which the camera is still
PAN_MIN_IMPROVEMENT = 0.6  # a shift must cut the profile mismatch to this share to count as a pan
MIN_MOTION_MASS = 0.0015  # fraction of pixels moving; less is a still frame
MAX_MOTION_MASS = 0.22  # more is a cut, flash or uncompensated pan
UNTRUSTED_FRAME_CONFIDENCE = 0.2
SMOOTHING_SECONDS = 0.3
DEAD_ZONE = 0.04  # fraction of source width the centre may drift before the crop moves
MAX_PAN_PER_SECOND = 0.8  # fraction of source width
MAX_PAN_ACCEL = 2.4  # fraction of source width per second squared; eases pans in and out
PAN_GAIN = 4.0  # per second: how hard the crop chases the eased target
INITIAL_WINDOW_SECONDS = 1.0  # the opening crop is the median of this much trusted motion
DEFAULT_CENTRE_Y = 0.57  # broadcast tennis: the near player is below the middle
SLOW_MO_WINDOW_SECONDS = 1.5
SLOW_MO_EDGE_SECONDS = 2.0  # never suggest slow motion this close to either end
FULL_COVERAGE = 0.95
NET_LINE_FRACTION = 0.45  # rows above this (and below the crowd) are the far half of the court
PLAYER_BOX = 0.12  # half-width of a player's box, as a fraction of frame width
PLAYER_MIN_POINTS = 0.0006  # moving share of the half's area needed to see a player at all
PLAYER_MIN_SHARE = 0.5  # share of the half's motion that must sit in one box
PLAYER_SMOOTHING_SECONDS = 0.3
PLAYER_HOLD_SECONDS = 0.3  # keep the last position this long through misses, then give up  # a sample counts as "everything in frame" at this share of motion
SPAN_WINDOW_SECONDS = 1.5
LETTERBOX_BELOW = 0.3
MIN_SPAN_SECONDS = 1.0
KEYFRAME_STRIDE = 2
FFMPEG_TIMEOUT_SECONDS = 300


class SourceInfo(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    duration_sec: float = Field(ge=0)


class CropKeyframe(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    t: float = Field(ge=0, description="Source time in seconds.")
    cx: float = Field(ge=0, le=1, description="Crop centre, fraction of source width.")
    cy: float = Field(ge=0, le=1, description="Crop centre, fraction of source height.")
    letterbox: bool
    confidence: float = Field(ge=0, le=1)


class TimeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)


class PlayerPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class PlayerKeyframe(BaseModel):
    """Coarse player positions; None means unsure, so the renderer hides that player's tag."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    t: float = Field(ge=0)
    near: PlayerPoint | None
    far: PlayerPoint | None


class CropTrack(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = TRACK_VERSION
    source: SourceInfo
    zoom: float = Field(ge=1, le=3)
    sample_fps: float = Field(gt=0)
    confidence: float = Field(ge=0, le=1)
    follow_fraction: float = Field(ge=0, le=1, description="Share of keyframes not letterboxed.")
    coverage: float = Field(
        ge=0, le=1, description="Mean share of moving pixels inside the crop, over trusted follow samples."
    )
    full_coverage_share: float = Field(
        ge=0, le=1, description="Share of trusted follow samples with nearly all motion inside the crop."
    )
    motion_peak: TimeWindow | None = Field(
        default=None, description="Followed window with the most motion: a slow-motion candidate."
    )
    keyframes: list[CropKeyframe]
    players: list[PlayerKeyframe] = Field(default_factory=list)

    def to_remotion(self) -> dict[str, object]:
        """Camel-cased props for ``VoicedEdit``'s ``cropTrack``."""
        return {
            "zoom": self.zoom,
            "keyframes": [
                {"t": k.t, "cx": k.cx, "cy": k.cy, "letterbox": k.letterbox}
                for k in self.keyframes
            ],
            "players": [
                {
                    "t": p.t,
                    "near": p.near.model_dump() if p.near else None,
                    "far": p.far.model_dump() if p.far else None,
                }
                for p in self.players
            ],
        }


# --------------------------------------------------------------------- geometry
def crop_width_fraction(src_width: int, src_height: int, zoom: float) -> float:
    """Width of the 4:5 crop window as a fraction of the source width."""
    if src_width / src_height > BAND_ASPECT:
        cover_width = src_height * BAND_ASPECT
    else:
        cover_width = float(src_width)
    return min(1.0, cover_width / zoom / src_width)


def crop_height_fraction(src_width: int, src_height: int, zoom: float) -> float:
    """Height of the 4:5 crop window as a fraction of the source height."""
    width_px = crop_width_fraction(src_width, src_height, zoom) * src_width
    return min(1.0, width_px / BAND_ASPECT / src_height)


def clamp_centre(cx: float, width_fraction: float) -> float:
    half = width_fraction / 2
    return min(1 - half, max(half, cx))


# --------------------------------------------------------------------- analysis
def column_profile(frame: bytes, width: int, height: int) -> list[float]:
    sums = [0] * width
    for y in range(height):
        row = frame[y * width : (y + 1) * width]
        for x, value in enumerate(row):
            sums[x] += value
    return [s / height for s in sums]


def estimate_shift(prev_profile: Sequence[float], profile: Sequence[float], max_shift: int = MAX_SHIFT) -> int:
    """Horizontal camera pan between two frames, in analysis pixels.

    Positive means content moved right: ``profile[x] ~= prev_profile[x - shift]``.
    """
    width = len(profile)
    still_cost = sum(abs(a - b) for a, b in zip(profile, prev_profile)) / width
    # A player moving against a plain court barely changes the column profile;
    # only a pan moves all of it. Below this floor, assume the camera held still,
    # otherwise the subject's own motion would be "compensated" away.
    if still_cost < PAN_NOISE_FLOOR:
        return 0
    best_shift, best_cost = 0, math.inf
    for shift in range(-max_shift, max_shift + 1):
        lo, hi = max(0, shift), min(width, width + shift)
        if hi - lo < width // 2:
            continue
        cost = sum(abs(profile[x] - prev_profile[x - shift]) for x in range(lo, hi)) / (hi - lo)
        # Prefer no shift on ties so a static camera is not read as a pan.
        if cost < best_cost - 1e-9 or (abs(cost - best_cost) <= 1e-9 and abs(shift) < abs(best_shift)):
            best_shift, best_cost = shift, cost
    return best_shift if best_cost < still_cost * PAN_MIN_IMPROVEMENT else 0


def moving_pixels(
    prev: bytes,
    cur: bytes,
    width: int,
    height: int,
    shift: int = 0,
    threshold: int = DIFF_THRESHOLD,
) -> tuple[list[tuple[int, int]], int]:
    """Pixels that changed between two frames after pan compensation, and the area examined.

    Rows above ``ROI_TOP_FRACTION`` are ignored, since broadcast tennis puts the crowd there.
    """
    points: list[tuple[int, int]] = []
    lo, hi = max(0, shift), min(width, width + shift)
    top = int(height * ROI_TOP_FRACTION)
    for y in range(top, height):
        base = y * width
        for x in range(lo, hi):
            if abs(cur[base + x] - prev[base + x - shift]) > threshold:
                points.append((x, y))
    return points, max(0, (hi - lo) * (height - top))


def sample_from_pixels(
    points: Sequence[tuple[int, int]],
    counted: int,
    width: int,
    width_fraction: float,
) -> tuple[float | None, float]:
    """Return (best crop centre as a fraction of width, confidence) for one sample.

    The centre is where a crop window ``width_fraction`` wide holds the most
    moving pixels. Confidence is how much better that window does than chance:
    0 when motion is spread evenly (the window holds its own share), 1 when the
    window holds all of it.
    """
    mass = len(points)
    if counted <= 0 or mass == 0:
        return None, 0.0
    columns = [0] * width
    for x, _y in points:
        columns[x] += 1
    mass_fraction = mass / counted
    window = max(1, min(width, round(width_fraction * width)))
    mean = sum(x * c for x, c in enumerate(columns)) / mass
    best_start, best_mass = 0, -1
    running = sum(columns[:window])
    for start in range(0, width - window + 1):
        if start > 0:
            running += columns[start + window - 1] - columns[start - 1]
        centre = start + window / 2
        if running > best_mass or (
            running == best_mass and abs(centre - mean) < abs(best_start + window / 2 - mean)
        ):
            best_start, best_mass = start, running
    contained = best_mass / mass
    share = window / width
    confidence = 1.0 if share >= 1 else max(0.0, min(1.0, (contained - share) / (1 - share)))
    if not MIN_MOTION_MASS <= mass_fraction <= MAX_MOTION_MASS:
        confidence = 0.0
    return (best_start + window / 2) / width, confidence


def motion_sample(
    prev: bytes,
    cur: bytes,
    width: int,
    height: int,
    shift: int = 0,
    width_fraction: float = 0.5,
    threshold: int = DIFF_THRESHOLD,
) -> tuple[float | None, float]:
    """``sample_from_pixels`` for one frame pair."""
    points, counted = moving_pixels(prev, cur, width, height, shift, threshold)
    return sample_from_pixels(points, counted, width, width_fraction)


def window_coverage(
    points: Sequence[tuple[int, int]],
    width: int,
    height: int,
    cx: float,
    cy: float,
    width_fraction: float,
    height_fraction: float,
) -> float:
    """Share of moving pixels that fall inside the crop window centred on (cx, cy)."""
    if not points:
        return 1.0
    half_w = width_fraction / 2
    half_h = height_fraction / 2
    cy = min(1 - half_h, max(half_h, cy))
    x0, x1 = (cx - half_w) * width, (cx + half_w) * width
    y0, y1 = (cy - half_h) * height, (cy + half_h) * height
    inside = sum(1 for x, y in points if x0 <= x + 0.5 <= x1 and y0 <= y + 0.5 <= y1)
    return inside / len(points)


def peak_motion_window(
    masses: Sequence[float],
    eligible: Sequence[bool],
    sample_fps: float,
    length_sec: float = SLOW_MO_WINDOW_SECONDS,
    edge_sec: float = SLOW_MO_EDGE_SECONDS,
) -> TimeWindow | None:
    """The ``length_sec`` window, wholly eligible and clear of both ends, with the most motion.

    Motion is the share of pixels moving after pan compensation, so a burst
    (a swing, a sprint, a lunge) scores higher than steady play.
    """
    n = len(masses)
    size = max(1, round(length_sec * sample_fps))
    edge = round(edge_sec * sample_fps)
    best: tuple[float, int] | None = None
    for start in range(edge, n - edge - size + 1):
        window = range(start, start + size)
        if not all(eligible[i] for i in window):
            continue
        total = sum(masses[i] for i in window)
        if best is None or total > best[0]:
            best = (total, start)
    if best is None:
        return None
    start = best[1]
    return TimeWindow(
        start_sec=round(start / sample_fps, 3),
        end_sec=round((start + size) / sample_fps, 3),
    )


def player_position(
    points: Sequence[tuple[int, int]],
    width: int,
    height: int,
    y_start: int,
    y_end: int,
) -> tuple[float, float] | None:
    """Where one player is in rows [y_start, y_end), or None when the motion does not say.

    Takes the median of the half's moving pixels, keeps those within a
    player-sized box of it, and accepts the result only if enough motion is
    there and most of the half's motion sits in that one box. Scattered motion
    (two people, crowd, line flicker) is reported as unsure, not guessed at.
    """
    half = [(x, y) for x, y in points if y_start <= y < y_end]
    area = width * max(1, y_end - y_start)
    if len(half) < max(3, PLAYER_MIN_POINTS * area):
        return None
    xs = sorted(x for x, _ in half)
    ys = sorted(y for _, y in half)
    mx, my = xs[len(xs) // 2], ys[len(ys) // 2]
    box_w = PLAYER_BOX * width
    box_h = box_w * 1.6
    inside = [(x, y) for x, y in half if abs(x - mx) <= box_w and abs(y - my) <= box_h]
    if len(inside) / len(half) < PLAYER_MIN_SHARE:
        return None
    cx = (sum(x for x, _ in inside) / len(inside) + 0.5) / width
    cy = (sum(y for _, y in inside) / len(inside) + 0.5) / height
    return cx, cy


def track_players(
    pixels: Sequence[Sequence[tuple[int, int]]],
    width: int,
    height: int,
    sample_fps: float,
    net_line: float = NET_LINE_FRACTION,
) -> list[tuple[tuple[float, float] | None, tuple[float, float] | None]]:
    """Smoothed (near, far) positions per sample; None after a short hold with no reading."""
    top = int(height * ROI_TOP_FRACTION)
    split = int(height * net_line)
    alpha = min(1.0, 1 / sample_fps / PLAYER_SMOOTHING_SECONDS)
    hold = max(1, round(PLAYER_HOLD_SECONDS * sample_fps))
    state: dict[str, tuple[float, float] | None] = {"near": None, "far": None}
    misses = {"near": hold + 1, "far": hold + 1}
    out: list[tuple[tuple[float, float] | None, tuple[float, float] | None]] = []
    for points in pixels:
        readings = {
            "near": player_position(points, width, height, split, height),
            "far": player_position(points, width, height, top, split),
        }
        for side, reading in readings.items():
            if reading is None:
                misses[side] += 1
                if misses[side] > hold:
                    state[side] = None
                continue
            previous = state[side] if misses[side] <= hold else None
            if previous is None:
                state[side] = reading
            else:
                state[side] = (
                    previous[0] + alpha * (reading[0] - previous[0]),
                    previous[1] + alpha * (reading[1] - previous[1]),
                )
            misses[side] = 0
        out.append((state["near"], state["far"]))
    return out


def initial_centre(
    raw: Sequence[float | None],
    confidences: Sequence[float],
    sample_fps: float,
) -> float:
    """Median trusted centre over the opening second, so the first frame is already on the play."""
    trusted = [
        (i, c)
        for i, (c, conf) in enumerate(zip(raw, confidences))
        if c is not None and conf >= UNTRUSTED_FRAME_CONFIDENCE
    ]
    if not trusted:
        return 0.5
    limit = trusted[0][0] + max(1, round(INITIAL_WINDOW_SECONDS * sample_fps))
    opening = sorted(c for i, c in trusted if i < limit)
    mid = len(opening) // 2
    return opening[mid] if len(opening) % 2 else (opening[mid - 1] + opening[mid]) / 2


def smooth_centres(
    raw: Sequence[float | None],
    confidences: Sequence[float],
    sample_fps: float,
    width_fraction: float,
) -> list[float]:
    """Ease toward trusted centres with a dead zone, a speed cap and an acceleration cap.

    The crop behaves like a camera operator: it ignores small drift, starts and
    stops a pan smoothly, and never moves faster than ``MAX_PAN_PER_SECOND``.
    """
    dt = 1 / sample_fps
    alpha = min(1.0, dt / SMOOTHING_SECONDS)
    max_dv = MAX_PAN_ACCEL * dt
    eased = initial_centre(raw, confidences, sample_fps)
    position = clamp_centre(eased, width_fraction)
    velocity = 0.0
    out: list[float] = []
    for value, confidence in zip(raw, confidences):
        if value is not None and confidence >= UNTRUSTED_FRAME_CONFIDENCE:
            eased += alpha * (value - eased)
        delta = eased - position
        desired = 0.0 if abs(delta) <= DEAD_ZONE else PAN_GAIN * (delta - math.copysign(DEAD_ZONE, delta))
        desired = max(-MAX_PAN_PER_SECOND, min(MAX_PAN_PER_SECOND, desired))
        velocity += max(-max_dv, min(max_dv, desired - velocity))
        position += velocity * dt
        clamped = clamp_centre(position, width_fraction)
        if clamped != position:
            position, velocity = clamped, 0.0
        out.append(position)
    return out


def letterbox_spans(confidences: Sequence[float], sample_fps: float) -> list[bool]:
    """True where a rolling confidence says the crop cannot be trusted."""
    n = len(confidences)
    if n == 0:
        return []
    half = max(1, round(SPAN_WINDOW_SECONDS * sample_fps / 2))
    rolling = []
    for i in range(n):
        window = confidences[max(0, i - half) : min(n, i + half + 1)]
        rolling.append(sum(window) / len(window))
    flags = [value < LETTERBOX_BELOW for value in rolling]
    # Fold runs shorter than MIN_SPAN_SECONDS into their neighbours so the
    # picture does not flick between modes.
    min_run = max(1, round(MIN_SPAN_SECONDS * sample_fps))
    runs: list[list[int]] = []  # [flag, start, length]
    for i, flag in enumerate(flags):
        if runs and runs[-1][0] == flag:
            runs[-1][2] += 1
        else:
            runs.append([flag, i, 1])
    if len(runs) > 1:
        for run in runs:
            if run[2] < min_run:
                run[0] = not run[0]
        flags = []
        for flag, _start, length in runs:
            flags.extend([bool(flag)] * length)
    return flags


def build_track(
    frames: Sequence[bytes],
    width: int,
    height: int,
    source: SourceInfo,
    sample_fps: float = DEFAULT_SAMPLE_FPS,
    zoom: float = 1.0,
    centre_y: float = DEFAULT_CENTRE_Y,
) -> CropTrack:
    """Turn greyscale analysis frames into a crop track."""
    width_fraction = crop_width_fraction(source.width, source.height, zoom)
    height_fraction = crop_height_fraction(source.width, source.height, zoom)
    raw: list[float | None] = []
    confidences: list[float] = []
    pixels: list[list[tuple[int, int]]] = []
    masses: list[float] = []
    prev_profile: list[float] | None = None
    for index, frame in enumerate(frames):
        if len(frame) != width * height:
            raise ValueError(f"frame {index} has {len(frame)} bytes, expected {width * height}")
        profile = column_profile(frame, width, height)
        if index == 0 or prev_profile is None:
            raw.append(None)
            confidences.append(0.0)
            pixels.append([])
            masses.append(0.0)
        else:
            shift = estimate_shift(prev_profile, profile)
            points, counted = moving_pixels(frames[index - 1], frame, width, height, shift)
            centroid, confidence = sample_from_pixels(points, counted, width, width_fraction)
            raw.append(centroid)
            confidences.append(confidence)
            pixels.append(points)
            masses.append(len(points) / counted if counted else 0.0)
        prev_profile = profile
    if len(confidences) > 1:
        confidences[0] = confidences[1]  # the first frame has no pair; borrow its neighbour's
    centres = smooth_centres(raw, confidences, sample_fps, width_fraction)
    boxed = letterbox_spans(confidences, sample_fps)
    # With no horizontal room the crop cannot follow anything: report it as letterbox.
    no_room = width_fraction >= 0.999
    coverages = [
        window_coverage(pixels[i], width, height, centres[i], centre_y, width_fraction, height_fraction)
        for i in range(len(frames))
        if confidences[i] >= UNTRUSTED_FRAME_CONFIDENCE and not boxed[i] and not no_room and pixels[i]
    ]
    keyframes = []
    indices = list(range(0, len(frames), KEYFRAME_STRIDE))
    if frames and indices[-1] != len(frames) - 1:
        indices.append(len(frames) - 1)
    for i in indices:
        keyframes.append(
            CropKeyframe(
                t=round(i / sample_fps, 3),
                cx=round(centres[i], 4),
                cy=round(centre_y, 4),
                letterbox=boxed[i] or no_room,
                confidence=round(confidences[i], 3),
            )
        )
    overall = sum(confidences) / len(confidences) if confidences else 0.0
    eligible = [
        not boxed[i] and not no_room and confidences[i] >= UNTRUSTED_FRAME_CONFIDENCE
        and MIN_MOTION_MASS <= masses[i] <= MAX_MOTION_MASS
        for i in range(len(frames))
    ]
    peak = peak_motion_window(masses, eligible, sample_fps)
    player_states = track_players(pixels, width, height, sample_fps)

    def point(value: tuple[float, float] | None) -> PlayerPoint | None:
        if value is None:
            return None
        return PlayerPoint(x=round(min(1.0, max(0.0, value[0])), 4), y=round(min(1.0, max(0.0, value[1])), 4))

    players = [
        PlayerKeyframe(
            t=round(i / sample_fps, 3),
            near=None if boxed[i] else point(player_states[i][0]),
            far=None if boxed[i] else point(player_states[i][1]),
        )
        for i in indices
    ]
    follow = sum(1 for k in keyframes if not k.letterbox) / len(keyframes) if keyframes else 0.0
    return CropTrack(
        source=source,
        zoom=zoom,
        sample_fps=sample_fps,
        confidence=round(overall, 3),
        follow_fraction=round(follow, 3),
        coverage=round(sum(coverages) / len(coverages), 3) if coverages else 0.0,
        full_coverage_share=(
            round(sum(1 for c in coverages if c >= FULL_COVERAGE) / len(coverages), 3) if coverages else 0.0
        ),
        motion_peak=peak,
        keyframes=keyframes,
        players=players,
    )


# --------------------------------------------------------------------- ffmpeg
def probe_source(path: Path, ffprobe: str = "ffprobe") -> SourceInfo:
    command = [
        resolve_executable(ffprobe),
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json",
        str(path),
    ]
    result = subprocess.run(  # noqa: S603 - argument list, no shell
        command,
        capture_output=True,
        check=True,
        env=minimal_subprocess_environment("media"),
        timeout=60,
    )
    data = json.loads(result.stdout)
    stream = data["streams"][0]
    return SourceInfo(
        width=int(stream["width"]),
        height=int(stream["height"]),
        duration_sec=float(data["format"]["duration"]),
    )


def analysis_size(source: SourceInfo, width: int = DEFAULT_ANALYSIS_WIDTH) -> tuple[int, int]:
    height = max(2, round(width * source.height / source.width / 2) * 2)
    return width, height


def read_grey_frames(
    path: Path,
    width: int,
    height: int,
    sample_fps: float = DEFAULT_SAMPLE_FPS,
    ffmpeg: str = "ffmpeg",
) -> list[bytes]:
    command = [
        resolve_executable(ffmpeg),
        "-v", "error",
        "-nostdin",
        "-i", str(path),
        "-an",
        "-vf", f"fps={sample_fps},scale={width}:{height}:flags=area,format=gray",
        "-f", "rawvideo",
        "-",
    ]
    result = subprocess.run(  # noqa: S603 - argument list, no shell
        command,
        capture_output=True,
        check=True,
        env=minimal_subprocess_environment("media"),
        timeout=FFMPEG_TIMEOUT_SECONDS,
    )
    size = width * height
    data = result.stdout
    return [data[i : i + size] for i in range(0, len(data) - size + 1, size)]


def track_file(
    path: Path,
    zoom: float = 1.0,
    sample_fps: float = DEFAULT_SAMPLE_FPS,
    centre_y: float = DEFAULT_CENTRE_Y,
) -> CropTrack:
    source = probe_source(path)
    width, height = analysis_size(source)
    frames = read_grey_frames(path, width, height, sample_fps)
    return build_track(frames, width, height, source, sample_fps=sample_fps, zoom=zoom, centre_y=centre_y)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute a follow-cam crop track for a source video.")
    parser.add_argument("source", type=Path)
    parser.add_argument("--zoom", type=float, default=1.0, help="Punch-in beyond the 4:5 cover crop (1.0-3.0).")
    parser.add_argument("--fps", type=float, default=DEFAULT_SAMPLE_FPS, help="Analysis samples per second.")
    parser.add_argument("--centre-y", type=float, default=DEFAULT_CENTRE_Y, help="Vertical crop centre (0-1).")
    parser.add_argument("--out", type=Path, help="Write the full track JSON here.")
    parser.add_argument("--remotion-out", type=Path, help="Write the cropTrack prop JSON here.")
    args = parser.parse_args(argv)
    if not 1.0 <= args.zoom <= 3.0:
        parser.error("--zoom must be between 1.0 and 3.0")
    if not 0.0 <= args.centre_y <= 1.0:
        parser.error("--centre-y must be between 0 and 1")
    track = track_file(args.source, zoom=args.zoom, sample_fps=args.fps, centre_y=args.centre_y)
    if args.out:
        args.out.write_text(track.model_dump_json(indent=2))
    if args.remotion_out:
        args.remotion_out.write_text(json.dumps(track.to_remotion()))
    print(
        json.dumps(
            {
                "confidence": track.confidence,
                "follow_fraction": track.follow_fraction,
                "coverage": track.coverage,
                "full_coverage_share": track.full_coverage_share,
                "motion_peak": track.motion_peak.model_dump() if track.motion_peak else None,
                "keyframes": len(track.keyframes),
                "crop_width_fraction": round(
                    crop_width_fraction(track.source.width, track.source.height, track.zoom), 4
                ),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
