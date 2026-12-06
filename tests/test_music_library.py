from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from services import music_library as ml

HAS_FFMPEG = shutil.which("ffmpeg") is not None


def track_dict(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "track_id": "hype-one",
        "file": "hype-one.wav",
        "sha256": "0" * 64,
        "licence_source": "Purchased licence, receipt kept by the operator",
        "attribution_required": False,
        "bpm": 120,
        "duration_sec": 10,
        "beat_times_sec": [0.0, 0.5, 1.0],
    }
    base.update(overrides)
    return base


def test_track_requiring_attribution_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ml.MusicTrack(**track_dict(attribution_required=True))


@pytest.mark.parametrize("name", ["../x.wav", "/abs/x.wav", "sub/x.wav", ".."])
def test_track_file_must_be_a_plain_name(name: str) -> None:
    with pytest.raises(ValidationError):
        ml.MusicTrack(**track_dict(file=name))


def test_track_fields_are_strict() -> None:
    with pytest.raises(ValidationError):
        ml.MusicTrack(**track_dict(sha256="xyz"))
    with pytest.raises(ValidationError):
        ml.MusicTrack(**track_dict(beat_times_sec=[1.0, 0.5]))
    with pytest.raises(ValidationError):
        ml.MusicTrack(**track_dict(beat_times_sec=[11.0]))
    with pytest.raises(ValidationError):
        ml.MusicTrack(**track_dict(unexpected=1))


def test_manifest_rejects_duplicate_ids_and_unknown_version() -> None:
    with pytest.raises(ValidationError):
        ml.MusicManifest(tracks=[ml.MusicTrack(**track_dict()), ml.MusicTrack(**track_dict())])
    with pytest.raises(ValidationError):
        ml.MusicManifest(version=2, tracks=[])


def test_verified_track_path_checks_digest(tmp_path: Path) -> None:
    audio = tmp_path / "hype-one.wav"
    audio.write_bytes(b"music")
    good = hashlib.sha256(b"music").hexdigest()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "tracks": [track_dict(sha256=good)]}))
    loaded = ml.load_manifest(manifest)
    assert ml.verified_track_path(loaded.tracks[0], manifest) == audio.resolve()
    audio.write_bytes(b"swapped")
    with pytest.raises(ml.MusicLibraryError, match="digest"):
        ml.verified_track_path(loaded.tracks[0], manifest)


def test_missing_track_file_is_refused(tmp_path: Path) -> None:
    track = ml.MusicTrack(**track_dict())
    with pytest.raises(ml.MusicLibraryError):
        ml.verified_track_path(track, tmp_path / "manifest.json")


def synthetic_onsets(bpm: float, seconds: float, phase: float = 0.12) -> list[float]:
    rate = ml.ENVELOPE_RATE
    onset = [0.0] * int(seconds * rate)
    t = phase
    while t < seconds:
        onset[int(round(t * rate))] = 1.0
        t += 60 / bpm
    return onset


@pytest.mark.parametrize("bpm", [90.0, 120.0, 150.0])
def test_tempo_from_synthetic_onsets(bpm: float) -> None:
    assert ml.estimate_tempo(synthetic_onsets(bpm, 20)) == pytest.approx(bpm, rel=0.02)


def test_beat_phase_lines_up_with_onsets() -> None:
    beats = ml.beat_times(synthetic_onsets(120, 10, phase=0.12), 120)
    assert beats[0] == pytest.approx(0.12, abs=0.011)
    assert beats[1] - beats[0] == pytest.approx(0.5, abs=0.011)


def test_short_or_flat_input_fails_closed() -> None:
    with pytest.raises(ml.MusicLibraryError):
        ml.estimate_tempo([0.0] * 50)
    with pytest.raises(ml.MusicLibraryError):
        ml.estimate_tempo([0.0] * 1000)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_click_track_tempo_and_beats_end_to_end(tmp_path: Path) -> None:
    click = tmp_path / "click.wav"
    # 1 kHz bursts of 30 ms every 0.5 s: a 120 BPM click track, no speech, no music.
    subprocess.run(  # noqa: S603
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "aevalsrc=0.8*sin(2*PI*1000*t)*lt(mod(t\\,0.5)\\,0.03):s=8000:d=12",
            str(click),
        ],
        check=True,
        timeout=60,
    )
    bpm, beats, duration = ml.analyse_track(click)
    assert bpm == pytest.approx(120, rel=0.02)
    assert duration == pytest.approx(12, abs=0.1)
    offsets = [b - round(b / 0.5) * 0.5 for b in beats]
    assert max(abs(o) for o in offsets) <= 0.03


def test_settings_fields_default_off() -> None:
    from config import Settings

    fields = Settings.model_fields
    assert fields["music_library_enabled"].default is False
    assert fields["music_library_manifest_path"].default is None
