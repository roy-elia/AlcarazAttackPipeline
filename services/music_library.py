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
from collections.abc import Sequence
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
        return self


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


def analyse_track(path: Path, ffmpeg_bin: str = "ffmpeg") -> tuple[float, list[float], float]:
    """(bpm, beat times in seconds, duration in seconds) for a music file."""
    envelope = decode_envelope(path, ffmpeg_bin)
    onset = onset_strength(envelope)
    bpm = estimate_tempo(onset)
    return round(bpm, 2), beat_times(onset, bpm), len(envelope) / ENVELOPE_RATE
