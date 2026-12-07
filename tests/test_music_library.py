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


# ------------------------------------------------------------- drops/choice
from datetime import datetime, timedelta, timezone  # noqa: E402

NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


def _envelope_with_drop(drop_at: float, seconds: float = 20.0) -> list[float]:
    rate = ml.ENVELOPE_RATE
    return [100.0 if i / rate < drop_at else 900.0 for i in range(int(seconds * rate))]


def test_detect_drops_finds_the_energy_jump() -> None:
    drops = ml.detect_drops(_envelope_with_drop(8.0))
    assert len(drops) == 1
    assert drops[0] == pytest.approx(8.0, abs=0.15)


def test_detect_drops_ignores_steady_music() -> None:
    assert ml.detect_drops([500.0] * 2000) == []


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_drop_found_in_a_generated_build_and_drop(tmp_path: Path) -> None:
    track = tmp_path / "drop.wav"
    # Quiet clicks for 6 s, then loud bass bursts: a crude build and drop.
    expr = (
        "if(lt(t\\,6)\\,0.05\\,0.8)*sin(2*PI*110*t)*lt(mod(t\\,0.5)\\,0.2)"
    )
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
         f"aevalsrc={expr}:s=8000:d=14", str(track)],
        check=True,
        timeout=60,
    )
    drops = ml.analyse_drops(track)
    assert drops and drops[0] == pytest.approx(6.0, abs=0.3)


def _track(track_id: str, *, bpm: float = 120, drops: list[float] | None = None,
           duration: float = 120, title: str | None = None) -> ml.MusicTrack:
    return ml.MusicTrack(
        **track_dict(
            track_id=f"t-{track_id}",
            file=f"t-{track_id}.wav",
            sha256=hashlib.sha256(track_id.encode()).hexdigest(),
            bpm=bpm,
            duration_sec=duration,
            beat_times_sec=[round(i * 60 / bpm, 3) for i in range(int(duration * bpm / 60))],
            drop_times_sec=drops if drops is not None else [40.0],
            title=title,
        )
    )


def _choose(tracks, **overrides):
    kwargs = dict(
        edit_duration_sec=37.0,
        key_moment_sec=17.1,
        cut_interval_sec=None,
        now=NOW,
        last_used={},
        rotation_days=7,
        blocklist=[],
    )
    kwargs.update(overrides)
    return ml.choose_track(tracks, **kwargs)


def test_choice_lands_the_drop_on_the_key_moment() -> None:
    choice = _choose([_track("a", drops=[40.0])])
    assert choice is not None
    assert choice.start_offset_sec == pytest.approx(40.0 - 17.1)
    assert choice.drop_sec == 40.0


def test_choice_skips_drops_that_cannot_land_or_tracks_too_short() -> None:
    # Drop at 5 s cannot sit at 17.1 s into the edit; a 30 s track cannot cover 37 s.
    assert _choose([_track("early", drops=[5.0]), _track("short", duration=30, drops=[20.0])]) is None
    later = _choose([_track("two", drops=[5.0, 50.0])])
    assert later is not None and later.drop_sec == 50.0


def test_choice_prefers_the_tempo_that_fits_the_cut_rhythm() -> None:
    # Cuts every 2 s: 120 BPM puts 4 beats per cut exactly; 97 BPM fits nothing.
    choice = _choose([_track("slow", bpm=97), _track("fit", bpm=120)], cut_interval_sec=2.0)
    assert choice is not None and choice.track.track_id == "t-fit"
    assert ml.tempo_error(120, 2.0) == pytest.approx(0.0)


def test_rotation_skips_a_song_used_within_the_window() -> None:
    a, b = _track("a", bpm=120), _track("b", bpm=126)
    recent = {a.sha256: NOW - timedelta(days=2)}
    choice = _choose([a, b], last_used=recent)
    assert choice is not None and choice.track.track_id == "t-b"
    old = {a.sha256: NOW - timedelta(days=9)}
    assert _choose([a, b], last_used=old).track.track_id == "t-a"


def test_blocklist_by_digest_id_or_title() -> None:
    a = _track("a", title="Blocked Song")
    assert _choose([a], blocklist=[a.sha256]) is None
    assert _choose([a], blocklist=["T-A"]) is None
    assert _choose([a], blocklist=["blocked song"]) is None
    assert _choose([a], blocklist=["something else"]) is not None


def test_output_beats_are_on_the_edit_timeline_with_the_drop_strong() -> None:
    choice = _choose([_track("a", drops=[40.0])])
    beats = ml.output_beats(choice, 37.0)
    assert all(0 <= b["timeSec"] <= 37.0 for b in beats)
    drop_beat = min(beats, key=lambda b: abs(b["timeSec"] - 17.1))
    assert drop_beat["timeSec"] == pytest.approx(17.1, abs=0.01)
    assert drop_beat["strength"] == 1.0


def test_track_label_and_drop_bounds() -> None:
    assert _track("x", title="Song").label() == "Song"
    with pytest.raises(ValidationError):
        _track("x", drops=[500.0])


def test_usage_ledger_is_private_and_round_trips(tmp_path: Path) -> None:
    import os
    import stat
    from datetime import datetime, timezone

    path = tmp_path / "runs" / "music_usage.json"
    path.parent.mkdir()
    assert ml.load_usage(path) == {}
    when = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    ml.record_usage(path, "a" * 64, when)
    ml.record_usage(path, "b" * 64, when)
    assert ml.load_usage(path) == {"a" * 64: when, "b" * 64: when}
    stored = ml._usage_file(path)
    assert stored != path and stat.S_IMODE(os.stat(stored).st_mode) == 0o600
    with pytest.raises(ml.MusicLibraryError):
        ml.record_usage(path, "not-a-digest", when)


def test_unreadable_usage_ledger_counts_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "runs" / "music_usage.json"
    path.parent.mkdir()
    ml._usage_file(path).write_text("{not json")
    assert ml.load_usage(path) == {}
