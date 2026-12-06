from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from services import voiceover as vo


def seg(text: str, start_ms: int, end_ms: int) -> dict[str, object]:
    return {"offsets": {"from": start_ms, "to": end_ms}, "text": text}


WHISPER_JSON = {
    "transcription": [
        seg("", 0, 220),
        seg(" Four", 220, 480),
        seg(" all", 480, 700),
        seg(" in", 700, 800),
        seg(" the", 800, 900),
        seg(" second", 900, 1300),
        seg(" set", 1300, 1600),
        seg(".", 1600, 1650),
        seg(" [MUSIC]", 1700, 2500),
        seg(" Watch", 2600, 2900),
        seg(" this", 2900, 3200),
        seg(" ♪", 3200, 3300),
    ]
}
SCRIPT = "Four all in the second set. Watch this."


def test_parse_drops_non_speech_and_folds_punctuation() -> None:
    words = vo.parse_whisper_words(WHISPER_JSON)
    assert [w.word for w in words] == ["Four", "all", "in", "the", "second", "set.", "Watch", "this"]
    assert words[0].start_sec == pytest.approx(0.22)
    assert words[5].end_sec == pytest.approx(1.65)


def test_voice_word_must_end_after_start() -> None:
    with pytest.raises(ValidationError):
        vo.VoiceWord(word="x", start_sec=1.0, end_sec=1.0)


def test_voice_word_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        vo.VoiceWord(word="x", start_sec=0, end_sec=1, extra=True)  # type: ignore[call-arg]


def test_script_match_scores_alignment() -> None:
    assert vo.script_match(["four", "all"], ["Four", "all."]) == 1.0
    assert vo.script_match(["a", "b", "c", "d"], ["a", "x", "c", "y"]) == pytest.approx(0.5)
    assert vo.script_match([], ["a"]) == 0.0


def test_matching_recording_captions_use_transcript_timing() -> None:
    words = vo.parse_whisper_words(WHISPER_JSON)
    captions, match, origin = vo.caption_words(words, SCRIPT, threshold=0.6)
    assert origin == "transcript"
    assert match > 0.9
    assert captions[0].word == "Four"
    assert captions[0].start_sec == pytest.approx(0.22)


def test_mismatched_recording_falls_back_to_script_words() -> None:
    misheard = [
        vo.VoiceWord(word=w, start_sec=i * 0.3, end_sec=i * 0.3 + 0.25)
        for i, w in enumerate("for all lien the second sat what this".split())
    ]
    captions, match, origin = vo.caption_words(misheard, SCRIPT, threshold=0.6)
    assert origin == "script"
    assert match < 0.6
    assert [c.word for c in captions] == SCRIPT.split()
    assert captions[0].start_sec == pytest.approx(0.0)
    assert captions[-1].end_sec == pytest.approx(misheard[-1].end_sec)
    assert all(b.start_sec >= a.end_sec - 1e-9 for a, b in zip(captions, captions[1:]))


def test_caption_words_are_sanitized_and_bounded() -> None:
    words = [
        vo.VoiceWord(word="Bearer", start_sec=0, end_sec=0.3),
        vo.VoiceWord(word="abc\x07def", start_sec=0.3, end_sec=0.7),
    ]
    captions, _, origin = vo.caption_words(words, "Bearer abcdef", threshold=0.0)
    assert origin == "transcript"
    assert all(len(c.word) <= vo.MAX_CAPTION_WORD_LENGTH for c in captions)
    assert all("\x07" not in c.word for c in captions)


def test_long_script_words_are_truncated() -> None:
    assert all(len(w) <= vo.MAX_CAPTION_WORD_LENGTH for w in vo.script_words("x" * 80 + " ok"))


def test_no_speech_fails_closed() -> None:
    with pytest.raises(vo.VoiceoverError):
        vo.script_timed_words(["a"], [])


def test_caption_props_are_camel_case() -> None:
    timing = vo.VoiceoverTiming(
        transcript=[],
        captions=[vo.VoiceWord(word="Hi", start_sec=0.1, end_sec=0.4)],
        script_match=1.0,
        caption_source="transcript",
    )
    assert timing.caption_props() == [{"word": "Hi", "startSec": 0.1, "endSec": 0.4}]


class FakeRun:
    def __init__(self, whisper_json: dict[str, object] | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.whisper_json = whisper_json

    def __call__(self, command, **kwargs):  # noqa: ANN001, ANN003
        self.calls.append({"command": command, **kwargs})
        if self.whisper_json is not None and "-oj" in command:
            base = Path(command[command.index("-of") + 1])
            base.with_suffix(".json").write_text(json.dumps(self.whisper_json))
        return subprocess.CompletedProcess(command, 0, b"", b"")


@pytest.fixture
def fake_tools(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun(WHISPER_JSON)
    monkeypatch.setattr(vo.subprocess, "run", fake)
    monkeypatch.setattr(vo, "resolve_executable", lambda name: f"/usr/bin/{Path(name).name}")
    return fake


def test_prepare_voice_runs_two_shell_free_conversions(tmp_path: Path, fake_tools: FakeRun) -> None:
    source = tmp_path / "take.ogg"
    source.write_bytes(b"x")
    prepared = vo.prepare_voice(source, tmp_path / "out")
    assert len(fake_tools.calls) == 2
    for call in fake_tools.calls:
        assert isinstance(call["command"], list)
        assert "shell" not in call
        assert "ANTHROPIC_API_KEY" not in call["env"]
    whisper_cmd, mix_cmd = (c["command"] for c in fake_tools.calls)
    assert whisper_cmd[whisper_cmd.index("-ar") + 1] == "16000"
    assert mix_cmd[mix_cmd.index("-ar") + 1] == "48000"
    assert mix_cmd[mix_cmd.index("-af") + 1] == vo.MIX_FILTER
    assert prepared.whisper_wav.name == "voice-16k.wav"


def test_prepare_voice_rejects_unknown_type(tmp_path: Path) -> None:
    bad = tmp_path / "take.exe"
    bad.write_bytes(b"x")
    with pytest.raises(vo.VoiceoverError):
        vo.prepare_voice(bad, tmp_path)


def test_time_voiceover_end_to_end_with_fakes(tmp_path: Path, fake_tools: FakeRun) -> None:
    source = tmp_path / "take.m4a"
    source.write_bytes(b"x")
    model = tmp_path / "ggml.bin"
    model.write_bytes(b"m")
    _, timing = vo.time_voiceover(
        source, SCRIPT, tmp_path / "out",
        enabled=True, ffmpeg_bin="ffmpeg", whisper_bin="whisper-cli", model_path=model, threshold=0.6,
    )
    whisper_cmd = fake_tools.calls[-1]["command"]
    assert {"-ml", "-sow", "-oj"} <= set(whisper_cmd)
    assert timing.caption_source == "transcript"
    assert len(timing.captions) == 8


def test_time_voiceover_fails_closed_when_off_or_unconfigured(tmp_path: Path) -> None:
    kwargs = {"ffmpeg_bin": "ffmpeg", "whisper_bin": "whisper-cli", "threshold": 0.6}
    with pytest.raises(vo.VoiceoverUnavailable):
        vo.time_voiceover(tmp_path / "a.wav", SCRIPT, tmp_path, enabled=False, model_path=tmp_path, **kwargs)
    with pytest.raises(vo.VoiceoverUnavailable):
        vo.time_voiceover(tmp_path / "a.wav", SCRIPT, tmp_path, enabled=True, model_path=None, **kwargs)


def test_subprocess_failure_is_a_voiceover_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(command, **kwargs):  # noqa: ANN001, ANN003
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(vo.subprocess, "run", boom)
    monkeypatch.setattr(vo, "resolve_executable", lambda name: "/usr/bin/ffmpeg")
    source = tmp_path / "take.wav"
    source.write_bytes(b"x")
    with pytest.raises(vo.VoiceoverError):
        vo.prepare_voice(source, tmp_path / "out")


def test_settings_fields_default_off() -> None:
    from config import Settings

    fields = Settings.model_fields
    assert fields["voiceover_enabled"].default is False
    assert fields["whisper_model_path"].default is None
    assert fields["whisper_cli_bin"].default == "whisper-cli"
    assert fields["voiceover_script_match_threshold"].default == 0.6


def test_recording_of_a_different_script_is_refused() -> None:
    other = [
        vo.VoiceWord(word=w, start_sec=i * 0.3, end_sec=i * 0.3 + 0.25)
        for i, w in enumerate("ask not what your country can do".split())
    ]
    with pytest.raises(vo.VoiceoverError, match="does not read the approved script"):
        vo.caption_words(other, SCRIPT, threshold=0.6)


def test_a_fragment_of_the_script_is_refused() -> None:
    script = (
        "And so my fellow Americans, ask not what your country can do for you, "
        "ask what you can do for your country."
    )
    fragment = [
        vo.VoiceWord(word=w, start_sec=i * 0.4, end_sec=i * 0.4 + 0.35)
        for i, w in enumerate("And so my fellow Americans".split())
    ]
    # The symmetric match score alone would have let this through.
    assert vo.script_match([w.word for w in fragment], vo.script_words(script)) > vo.SCRIPT_MATCH_FLOOR
    with pytest.raises(vo.VoiceoverError, match="only part of the script"):
        vo.caption_words(fragment, script, threshold=0.6)


def test_a_rushed_take_that_is_far_too_short_is_refused() -> None:
    script = "one two three four five six seven eight nine ten"
    rushed = [
        vo.VoiceWord(word=w, start_sec=i * 0.1, end_sec=i * 0.1 + 0.08)
        for i, w in enumerate(script.split())
    ]
    with pytest.raises(vo.VoiceoverError, match="too short"):
        vo.caption_words(rushed, script, threshold=0.6)
    paced = [
        vo.VoiceWord(word=w, start_sec=i * 0.4, end_sec=i * 0.4 + 0.3)
        for i, w in enumerate(script.split())
    ]
    _captions, _match, origin = vo.caption_words(paced, script, threshold=0.6)
    assert origin == "transcript"
