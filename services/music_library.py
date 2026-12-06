"""Licensed music library for the voiced edit format.

A manifest lists each track's file, its SHA-256, where the licence came from
and its tempo and beat times. Only tracks that need no on-screen attribution
are accepted, and a track is used only when its file still hashes to the
manifest's digest. Tempo and beats can be estimated here, in pure Python, from
an ffmpeg-decoded energy envelope: onset strength, autocorrelation for the
tempo, then the beat phase that lines up best with the onsets.
"""

from __future__ import annotations

import array
import hashlib
import math
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import Field, field_validator, model_validator

from models import StrictSchema
from services.subprocess_security import minimal_subprocess_environment, resolve_executable

MANIFEST_VERSION = 1
DECODE_RATE = 8_000  # Hz; plenty for an energy envelope
ENVELOPE_RATE = 100  # envelope frames per second
MIN_BPM = 70.0
MAX_BPM = 180.0
TEMPO_PRIOR_BPM = 120.0
TEMPO_PRIOR_OCTAVES = 0.9  # width of the tempo prior, in octaves
MAX_ANALYSIS_SECONDS = 180
FFMPEG_TIMEOUT_SECONDS = 120
_TRACK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class MusicLibraryError(RuntimeError):
    """A track or manifest cannot be trusted; do not use it."""


class MusicTrack(StrictSchema):
    track_id: str
    file: str = Field(min_length=1, description="File name relative to the manifest's folder.")
    sha256: str
    licence_source: str = Field(min_length=10, max_length=500)
    attribution_required: bool
    bpm: float = Field(ge=40, le=240)
    duration_sec: float = Field(gt=0)
    beat_times_sec: list[float]
    drop_times_sec: list[float] = Field(
        default_factory=list,
        max_length=32,
        description="Where the energy jumps after a build-up, strongest first.",
    )
    title: str | None = Field(default=None, max_length=120)
    artist: str | None = Field(default=None, max_length=120)

    @field_validator("track_id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _TRACK_ID.match(value):
            raise ValueError("track_id must be lowercase letters, digits and dashes")
        return value

    @field_validator("file")
    @classmethod
    def _plain_file(cls, value: str) -> str:
        path = Path(value)
        if path.is_absolute() or len(path.parts) != 1 or value in {".", ".."}:
            raise ValueError("file must be a plain file name inside the library folder")
        return value

    @field_validator("sha256")
    @classmethod
    def _digest(cls, value: str) -> str:
        if not _SHA256.match(value):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        return value

    @field_validator("attribution_required")
    @classmethod
    def _no_attribution(cls, value: bool) -> bool:
        if value:
            raise ValueError("tracks that require attribution are not accepted")
        return value

    @model_validator(mode="after")
    def _beats(self) -> MusicTrack:
        beats = self.beat_times_sec
        if any(b < 0 or b > self.duration_sec for b in beats):
            raise ValueError("beat times must fall inside the track")
        if any(b2 <= b1 for b1, b2 in zip(beats, beats[1:])):
            raise ValueError("beat times must be strictly increasing")
        if any(d < 0 or d > self.duration_sec for d in self.drop_times_sec):
            raise ValueError("drop times must fall inside the track")
        return self

    def label(self) -> str:
        """How the track is named to the reviewer."""
        if self.title and self.artist:
            return f"{self.title} - {self.artist}"
        return self.title or self.track_id


class MusicManifest(StrictSchema):
    version: int = Field(default=MANIFEST_VERSION)
    tracks: list[MusicTrack]

    @model_validator(mode="after")
    def _unique(self) -> MusicManifest:
        if self.version != MANIFEST_VERSION:
            raise ValueError(f"unsupported manifest version {self.version}")
        ids = [t.track_id for t in self.tracks]
        if len(ids) != len(set(ids)):
            raise ValueError("track ids must be unique")
        return self


def load_manifest(path: Path) -> MusicManifest:
    try:
        return MusicManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MusicLibraryError("music manifest cannot be read") from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verified_track_path(track: MusicTrack, manifest_path: Path) -> Path:
    """The track's file, only if it exists inside the library folder and matches its digest."""
    folder = manifest_path.parent.resolve()
    path = (folder / track.file).resolve()
    if path.parent != folder or path.is_symlink() or not path.is_file():
        raise MusicLibraryError(f"track {track.track_id}: file missing or outside the library")
    if sha256_file(path) != track.sha256:
        raise MusicLibraryError(f"track {track.track_id}: file does not match its manifest digest")
    return path


# ------------------------------------------------------------------- analysis
def decode_envelope(path: Path, ffmpeg_bin: str = "ffmpeg") -> list[float]:
    """RMS energy per 1/ENVELOPE_RATE s of the track's mono mixdown."""
    command = [
        resolve_executable(ffmpeg_bin),
        "-nostdin", "-v", "error",
        "-i", str(path),
        "-t", str(MAX_ANALYSIS_SECONDS),
        "-vn", "-ac", "1", "-ar", str(DECODE_RATE),
        "-f", "s16le", "-",
    ]
    try:
        result = subprocess.run(  # noqa: S603 - argument list, no shell
            command,
            capture_output=True,
            check=True,
            env=minimal_subprocess_environment("media"),
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise MusicLibraryError("ffmpeg could not decode the track") from exc
    samples = array.array("h")
    raw = result.stdout[: len(result.stdout) - len(result.stdout) % 2]
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    return energy_envelope(samples, DECODE_RATE)


def energy_envelope(samples: Sequence[int], sample_rate: int, rate: int = ENVELOPE_RATE) -> list[float]:
    hop = max(1, sample_rate // rate)
    out: list[float] = []
    for start in range(0, len(samples) - hop + 1, hop):
        frame = samples[start : start + hop]
        out.append(math.sqrt(sum(s * s for s in frame) / hop))
    return out


def onset_strength(envelope: Sequence[float]) -> list[float]:
    """Half-wave rectified rise in log energy: large where a note or hit starts."""
    logs = [math.log1p(e) for e in envelope]
    onset = [0.0] + [max(0.0, b - a) for a, b in zip(logs, logs[1:])]
    return onset


def estimate_tempo(
    onset: Sequence[float],
    rate: int = ENVELOPE_RATE,
    min_bpm: float = MIN_BPM,
    max_bpm: float = MAX_BPM,
) -> float:
    """Tempo from the autocorrelation peak of the onset strength within [min_bpm, max_bpm]."""
    n = len(onset)
    if n < rate * 2:
        raise MusicLibraryError("track too short to estimate a tempo")
    mean = sum(onset) / n
    centred = [o - mean for o in onset]
    lo = max(1, int(60 * rate / max_bpm))
    hi = min(n - 1, int(math.ceil(60 * rate / min_bpm)))

    def ac(lag: int) -> float:
        return sum(centred[i] * centred[i + lag] for i in range(n - lag)) / (n - lag)

    scores = {lag: ac(lag) for lag in range(lo - 1, hi + 2) if 0 < lag < n}
    # A lag and its double score alike on a steady beat; a mild prior centred on
    # TEMPO_PRIOR_BPM settles which octave to report, as human tapping would.
    def weighted(lag: int) -> float:
        bpm = 60 * rate / lag
        return scores[lag] * math.exp(-0.5 * (math.log2(bpm / TEMPO_PRIOR_BPM) / TEMPO_PRIOR_OCTAVES) ** 2)

    best = max(range(lo, hi + 1), key=weighted)
    if scores[best] <= 0:
        raise MusicLibraryError("no steady beat found")
    # Parabolic refinement between neighbouring lags.
    left, mid, right = scores.get(best - 1, 0.0), scores[best], scores.get(best + 1, 0.0)
    denom = left - 2 * mid + right
    shift = 0.5 * (left - right) / denom if denom else 0.0
    lag = best + max(-0.5, min(0.5, shift))
    return 60 * rate / lag


def beat_times(onset: Sequence[float], bpm: float, rate: int = ENVELOPE_RATE) -> list[float]:
    """Beat grid at `bpm`, phased to line up with the strongest onsets."""
    period = 60 * rate / bpm
    n = len(onset)
    best_phase, best_score = 0.0, -1.0
    steps = max(1, int(period))
    for p in range(steps):
        score, t = 0.0, float(p)
        while t < n:
            score += onset[int(round(t))] if int(round(t)) < n else 0.0
            t += period
        if score > best_score:
            best_phase, best_score = float(p), score
    beats: list[float] = []
    t = best_phase
    while t < n:
        beats.append(round(t / rate, 3))
        t += period
    return beats


DROP_SMOOTH_SECONDS = 0.25
DROP_BEFORE_SECONDS = 2.0
DROP_AFTER_SECONDS = 1.0
DROP_MIN_RISE = 1.8  # loudness after must be this multiple of the build-up before
DROP_MIN_GAP_SECONDS = 4.0
MAX_DROPS = 8


def detect_drops(envelope: Sequence[float], rate: int = ENVELOPE_RATE) -> list[float]:
    """Times where energy jumps after a quieter build-up, strongest first.

    Compares the mean energy of the second after each point with the two
    seconds before it; a drop is a local peak of that ratio above
    DROP_MIN_RISE. Peaks closer than DROP_MIN_GAP_SECONDS keep the stronger.
    """
    n = len(envelope)
    smooth = max(1, int(DROP_SMOOTH_SECONDS * rate))
    before = int(DROP_BEFORE_SECONDS * rate)
    after = int(DROP_AFTER_SECONDS * rate)
    if n < before + after + 1:
        return []
    prefix = [0.0]
    for value in envelope:
        prefix.append(prefix[-1] + value)

    def mean(lo: int, hi: int) -> float:
        return (prefix[hi] - prefix[lo]) / max(1, hi - lo)

    floor = max(1e-6, mean(0, n) * 0.05)
    ratios = [0.0] * n
    for i in range(before, n - after):
        ratios[i] = mean(i, i + after) / max(floor, mean(i - before, i))
    candidates: list[tuple[float, int]] = []
    for i in range(before, n - after):
        window = ratios[max(0, i - smooth) : i + smooth + 1]
        if ratios[i] >= DROP_MIN_RISE and ratios[i] == max(window):
            candidates.append((ratios[i], i))
    candidates.sort(reverse=True)
    chosen: list[int] = []
    gap = DROP_MIN_GAP_SECONDS * rate
    for _ratio, i in candidates:
        if all(abs(i - j) >= gap for j in chosen):
            chosen.append(i)
        if len(chosen) >= MAX_DROPS:
            break
    return [round(i / rate, 3) for i in chosen]


# ------------------------------------------------------------------ selection
#: Beats per cut considered when matching a track's tempo to the edit's rhythm.
_BEATS_PER_CUT = (1, 2, 4, 8)
DEFAULT_TARGET_BPM = 120.0


@dataclass(frozen=True)
class MusicChoice:
    track: MusicTrack
    #: Where in the track the edit starts, so the chosen drop lands on the key moment.
    start_offset_sec: float
    drop_sec: float
    tempo_error: float


def tempo_error(bpm: float, cut_interval_sec: float | None) -> float:
    """Relative distance from the track's tempo to the nearest beats-per-cut fit."""
    if not cut_interval_sec or cut_interval_sec <= 0:
        targets = [DEFAULT_TARGET_BPM]
    else:
        targets = [60.0 * k / cut_interval_sec for k in _BEATS_PER_CUT]
    return min(abs(bpm - t) / t for t in targets)


def is_blocked(track: MusicTrack, blocklist: Sequence[str]) -> bool:
    keys = {entry.strip().casefold() for entry in blocklist if entry.strip()}
    names = {track.sha256, track.track_id.casefold()}
    if track.title:
        names.add(track.title.casefold())
    return bool(keys & names)


def recently_used(
    track: MusicTrack,
    last_used: Mapping[str, datetime],
    now: datetime,
    rotation_days: int,
) -> bool:
    used = last_used.get(track.sha256)
    return used is not None and now - used < timedelta(days=rotation_days)


def drop_offset(
    track: MusicTrack,
    key_moment_sec: float,
    edit_duration_sec: float,
) -> tuple[float, float] | None:
    """(start offset, drop) placing the strongest usable drop on the key moment."""
    for drop in track.drop_times_sec:
        offset = drop - key_moment_sec
        if offset >= 0 and offset + edit_duration_sec <= track.duration_sec:
            return round(offset, 3), drop
    return None


def choose_track(
    tracks: Sequence[MusicTrack],
    *,
    edit_duration_sec: float,
    key_moment_sec: float,
    cut_interval_sec: float | None,
    now: datetime,
    last_used: Mapping[str, datetime],
    rotation_days: int,
    blocklist: Sequence[str],
) -> MusicChoice | None:
    """The best-fitting eligible track, or None (the edit then runs without music).

    Eligible means: not blocklisted, not used within ``rotation_days``, long
    enough for the edit, and with a drop that can land on the key moment.
    Among those, the closest tempo fit to the edit's cut rhythm wins.
    """
    best: MusicChoice | None = None
    for track in tracks:
        if is_blocked(track, blocklist) or recently_used(track, last_used, now, rotation_days):
            continue
        placed = drop_offset(track, key_moment_sec, edit_duration_sec)
        if placed is None:
            continue
        error = tempo_error(track.bpm, cut_interval_sec)
        choice = MusicChoice(track=track, start_offset_sec=placed[0], drop_sec=placed[1], tempo_error=error)
        if best is None or (error, track.track_id) < (best.tempo_error, best.track.track_id):
            best = choice
    return best


def output_beats(choice: MusicChoice, edit_duration_sec: float) -> list[dict[str, float]]:
    """The track's beats on the edit's timeline, the drop marked strongest."""
    beats = []
    for t in choice.track.beat_times_sec:
        out = t - choice.start_offset_sec
        if 0 <= out <= edit_duration_sec:
            strong = abs(t - choice.drop_sec) < 0.05
            beats.append({"timeSec": round(out, 3), "strength": 1.0 if strong else 0.5})
    # Every fourth beat from the drop is strong too, so punch-ins follow the bar.
    drop_out = choice.drop_sec - choice.start_offset_sec
    period = 60.0 / choice.track.bpm
    for beat in beats:
        bars = (beat["timeSec"] - drop_out) / (4 * period)
        if abs(bars - round(bars)) < 0.05:
            beat["strength"] = 1.0
    return beats


def analyse_track(path: Path, ffmpeg_bin: str = "ffmpeg") -> tuple[float, list[float], float]:
    """(bpm, beat times in seconds, duration in seconds) for a music file."""
    envelope = decode_envelope(path, ffmpeg_bin)
    onset = onset_strength(envelope)
    bpm = estimate_tempo(onset)
    return round(bpm, 2), beat_times(onset, bpm), len(envelope) / ENVELOPE_RATE


def analyse_drops(path: Path, ffmpeg_bin: str = "ffmpeg") -> list[float]:
    """Drop times for a music file, strongest first."""
    return detect_drops(decode_envelope(path, ffmpeg_bin))


# --------------------------------------------------------------- usage ledger
def _usage_file(path: Path) -> Path:
    from services.checkpoint_security import dedicated_storage_path, ensure_dedicated_storage_directory

    ensure_dedicated_storage_directory(path.expanduser().parent, "music")
    return dedicated_storage_path(path.expanduser(), "music")


def load_usage(path: Path) -> dict[str, datetime]:
    """Last render time per track digest; an unreadable ledger counts as empty."""
    import json

    try:
        raw = json.loads(_usage_file(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, datetime] = {}
    if isinstance(raw, dict):
        for sha, stamp in raw.items():
            try:
                if isinstance(sha, str) and _SHA256.match(sha) and isinstance(stamp, str):
                    out[sha] = datetime.fromisoformat(stamp)
            except ValueError:
                continue
    return out


def record_usage(path: Path, sha256: str, when: datetime) -> None:
    """Remember that a track was rendered, privately (0600), for rotation."""
    import json
    import os

    from services.checkpoint_security import open_private_file

    if not _SHA256.match(sha256):
        raise MusicLibraryError("usage needs a track digest")
    usage = load_usage(path)
    usage[sha256] = when
    target = _usage_file(path)
    payload = json.dumps({k: v.isoformat() for k, v in usage.items()}, sort_keys=True).encode()
    fd = open_private_file(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, category="music")
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
