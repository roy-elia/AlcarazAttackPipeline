"""Operator-recorded voice-over for the voiced edit format.

The operator records the voice; nothing here synthesizes speech. This module
prepares the recording (a 16 kHz mono file for whisper.cpp and a cleaned
48 kHz file for the mix), times each spoken word with whisper.cpp, scores the
transcript against the approved script, and produces caption words for
``VoicedEdit``. When the recording does not match the script closely enough,
the captions fall back to the approved script's words, spread over the spoken
span, so a mishearing never reaches the screen.

All subprocesses run shell-free with an allowlisted environment.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from models import MAX_VOICE_WORD_CHARS, StrictSchema, VoiceWord
from services.reviewer_feedback import sanitize_feedback_text
from services.subprocess_security import minimal_subprocess_environment, resolve_executable

if TYPE_CHECKING:
    from config import Settings

SUPPORTED_VOICE_SUFFIXES = frozenset({".ogg", ".opus", ".m4a", ".wav"})
WHISPER_SAMPLE_RATE = 16_000
MIX_SAMPLE_RATE = 48_000
# High-pass the rumble, take a light pass of broadband noise off, then level to
# a voice-over loudness that sits above source audio ducked under it.
MIX_FILTER = "highpass=f=80,afftdn=nf=-25,loudnorm=I=-16:TP=-1.5:LRA=11"
MAX_CAPTION_WORD_LENGTH = MAX_VOICE_WORD_CHARS
# Below this the recording is not a reading of the approved script at all
# (a wrong take, or another clip's script): refuse rather than caption it.
SCRIPT_MATCH_FLOOR = 0.25
MAX_VOICE_SECONDS = 60.0
FFMPEG_TIMEOUT_SECONDS = 120
WHISPER_TIMEOUT_SECONDS = 300
_NON_SPEECH = re.compile(r"^[\[(♪*].*[\])♪*]$|^♪+$")
_PUNCTUATION_ONLY = re.compile(r"^[^\w]+$")
_NORMALIZE = re.compile(r"[^a-z0-9']+")


class VoiceoverError(RuntimeError):
    """The voice-over cannot be prepared or timed; the edit must not use it."""


class VoiceoverUnavailable(VoiceoverError):
    """Voice-over is switched off or whisper.cpp is not configured."""


class PreparedVoice(StrictSchema):
    whisper_wav: Path
    mix_wav: Path


class VoiceoverTiming(StrictSchema):
    transcript: list[VoiceWord]
    captions: list[VoiceWord]
    script_match: float = Field(ge=0, le=1)
    caption_source: Literal["transcript", "script"]

    def caption_props(self) -> list[dict[str, Any]]:
        """``captionWords`` for ``VoicedEdit``."""
        return [
            {"word": w.word, "startSec": round(w.start_sec, 3), "endSec": round(w.end_sec, 3)}
            for w in self.captions
        ]


# ------------------------------------------------------------------ subprocess
def _run(command: Sequence[str], timeout: int) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(  # noqa: S603 - argument list, no shell
            list(command),
            capture_output=True,
            check=True,
            env=minimal_subprocess_environment("media"),
            timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        raise VoiceoverError(f"{Path(command[0]).name} exited with {exc.returncode}") from exc
    except subprocess.TimeoutExpired as exc:
        raise VoiceoverError(f"{Path(command[0]).name} timed out") from exc


def prepare_voice(source: Path, out_dir: Path, ffmpeg_bin: str = "ffmpeg") -> PreparedVoice:
    """Convert an operator recording into the whisper input and the mix file."""
    if source.suffix.lower() not in SUPPORTED_VOICE_SUFFIXES:
        raise VoiceoverError(f"unsupported voice file type: {source.suffix or '(none)'}")
    if not source.is_file():
        raise VoiceoverError("voice file not found")
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = resolve_executable(ffmpeg_bin)
    whisper_wav = out_dir / "voice-16k.wav"
    mix_wav = out_dir / "voice-mix.wav"
    common = [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(source), "-t", str(MAX_VOICE_SECONDS), "-vn"]
    _run(
        [*common, "-ac", "1", "-ar", str(WHISPER_SAMPLE_RATE), "-c:a", "pcm_s16le", str(whisper_wav)],
        FFMPEG_TIMEOUT_SECONDS,
    )
    _run(
        [*common, "-af", MIX_FILTER, "-ac", "1", "-ar", str(MIX_SAMPLE_RATE), "-c:a", "pcm_s16le", str(mix_wav)],
        FFMPEG_TIMEOUT_SECONDS,
    )
    return PreparedVoice(whisper_wav=whisper_wav, mix_wav=mix_wav)


def run_whisper(wav: Path, out_dir: Path, whisper_bin: str, model_path: Path) -> dict[str, Any]:
    """Word-level whisper.cpp transcription, returned as its parsed JSON."""
    if not model_path.is_file():
        raise VoiceoverUnavailable("whisper model file not found")
    base = out_dir / "voice-words"
    _run(
        [
            resolve_executable(whisper_bin),
            "-m", str(model_path),
            "-f", str(wav),
            "-l", "en",
            "-np",
            "-ml", "1",  # one word per segment
            "-sow",  # split on words, not sub-word tokens
            "-oj",
            "-of", str(base),
        ],
        WHISPER_TIMEOUT_SECONDS,
    )
    try:
        return json.loads(base.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VoiceoverError("whisper produced no readable JSON") from exc


# --------------------------------------------------------------------- parsing
def parse_whisper_words(data: dict[str, Any]) -> list[VoiceWord]:
    """Typed words from whisper.cpp ``-ml 1 -sow -oj`` output.

    Drops blank and non-speech segments ("[MUSIC]", "(laughs)", "♪"), and folds
    punctuation-only segments onto the word before them.
    """
    words: list[VoiceWord] = []
    for segment in data.get("transcription", []):
        text = str(segment.get("text", "")).strip()
        offsets = segment.get("offsets") or {}
        if not text or _NON_SPEECH.match(text):
            continue
        start = float(offsets.get("from", 0)) / 1000
        end = float(offsets.get("to", 0)) / 1000
        if _PUNCTUATION_ONLY.match(text):
            if words:
                last = words[-1]
                merged = (last.word + text)[:MAX_CAPTION_WORD_LENGTH]
                words[-1] = VoiceWord(word=merged, start_sec=last.start_sec, end_sec=max(last.end_sec, end))
            continue
        if end <= start:
            end = start + 0.05
        words.append(VoiceWord(word=text[:MAX_CAPTION_WORD_LENGTH], start_sec=start, end_sec=end))
    return words


def normalize_word(word: str) -> str:
    return _NORMALIZE.sub("", word.lower())


def script_words(script: str) -> list[str]:
    clean = sanitize_feedback_text(script, max_length=4000)
    return [w[:MAX_CAPTION_WORD_LENGTH] for w in clean.split() if normalize_word(w)]


def _common_words(spoken: Sequence[str], script: Sequence[str]) -> tuple[int, int, int]:
    """(longest common word subsequence, spoken words, script words), normalised."""
    a = [w for w in (normalize_word(x) for x in spoken) if w]
    b = [w for w in (normalize_word(x) for x in script) if w]
    if not a or not b:
        return 0, len(a), len(b)
    previous = [0] * (len(b) + 1)
    for x in a:
        current = [0] * (len(b) + 1)
        for j, y in enumerate(b, start=1):
            current[j] = previous[j - 1] + 1 if x == y else max(previous[j], current[j - 1])
        previous = current
    return previous[-1], len(a), len(b)


def script_match(spoken: Sequence[str], script: Sequence[str]) -> float:
    """Alignment score in [0, 1]: twice the longest common word subsequence over both lengths."""
    common, n_spoken, n_script = _common_words(spoken, script)
    if not n_spoken or not n_script:
        return 0.0
    return 2 * common / (n_spoken + n_script)


def script_coverage(spoken: Sequence[str], script: Sequence[str]) -> float:
    """Share of the script's words the recording was heard saying, in order."""
    common, _n_spoken, n_script = _common_words(spoken, script)
    return common / n_script if n_script else 0.0


#: A take must be heard saying at least this share of the script, and last at
#: least this share of the script's estimated reading time. The match score
#: alone is symmetric, so a two-second fragment of a long script scored 0.37
#: and was accepted, with the whole script's captions squeezed into it.
MIN_SCRIPT_COVERAGE = 0.5
MIN_TAKE_DURATION_RATIO = 0.6
READING_WORDS_PER_SECOND = 2.5


def _sanitize_word(word: str) -> str:
    return sanitize_feedback_text(word, max_length=MAX_CAPTION_WORD_LENGTH).replace(" ", "")


def script_timed_words(script: Sequence[str], spoken: Sequence[VoiceWord]) -> list[VoiceWord]:
    """Spread the script's words over the spoken span, weighted by word length."""
    if not spoken:
        raise VoiceoverError("no speech found in the recording")
    start, end = spoken[0].start_sec, spoken[-1].end_sec
    weights = [len(w) + 1 for w in script]
    total = sum(weights)
    out: list[VoiceWord] = []
    cursor = start
    for word, weight in zip(script, weights):
        duration = (end - start) * weight / total
        out.append(VoiceWord(word=word, start_sec=cursor, end_sec=cursor + max(duration, 0.01)))
        cursor += duration
    return out


def caption_words(
    spoken: Sequence[VoiceWord],
    approved_script: str,
    threshold: float,
) -> tuple[list[VoiceWord], float, Literal["transcript", "script"]]:
    """Caption words, the script match score, and which source the captions came from."""
    script = script_words(approved_script)
    heard = [w.word for w in spoken]
    match = script_match(heard, script)
    if match < SCRIPT_MATCH_FLOOR:
        raise VoiceoverError(
            f"recording does not read the approved script (match {match:.2f} < {SCRIPT_MATCH_FLOOR})"
        )
    coverage = script_coverage(heard, script)
    if coverage < MIN_SCRIPT_COVERAGE:
        raise VoiceoverError(
            f"the recording reads only part of the script ({coverage:.0%} of its words)"
        )
    if spoken and script:
        span = spoken[-1].end_sec - spoken[0].start_sec
        expected = len(script) / READING_WORDS_PER_SECOND
        if span < MIN_TAKE_DURATION_RATIO * expected:
            raise VoiceoverError(
                f"the recording is too short for the script ({span:.1f}s, about "
                f"{expected:.0f}s expected)"
            )
    if match >= threshold:
        captions = []
        for w in spoken:
            clean = _sanitize_word(w.word)
            if clean:
                captions.append(VoiceWord(word=clean, start_sec=w.start_sec, end_sec=w.end_sec))
        return captions, match, "transcript"
    if match < SCRIPT_MATCH_FLOOR:
        raise VoiceoverError(
            f"recording does not read the approved script (match {match:.2f} < {SCRIPT_MATCH_FLOOR})"
        )
    return script_timed_words(script, spoken), match, "script"


def time_voiceover(
    source: Path,
    approved_script: str,
    out_dir: Path,
    *,
    enabled: bool,
    ffmpeg_bin: str,
    whisper_bin: str,
    model_path: Path | None,
    threshold: float,
) -> tuple[PreparedVoice, VoiceoverTiming]:
    """Prepare, transcribe and caption one recording. Fails closed when switched off or unconfigured."""
    if not enabled:
        raise VoiceoverUnavailable("voice-over is switched off")
    if model_path is None:
        raise VoiceoverUnavailable("no whisper model is configured")
    prepared = prepare_voice(source, out_dir, ffmpeg_bin)
    spoken = parse_whisper_words(run_whisper(prepared.whisper_wav, out_dir, whisper_bin, model_path))
    captions, match, origin = caption_words(spoken, approved_script, threshold)
    return prepared, VoiceoverTiming(
        transcript=spoken,
        captions=captions,
        script_match=round(match, 4),
        caption_source=origin,
    )


def time_voiceover_from_settings(
    source: Path,
    approved_script: str,
    out_dir: Path,
    settings: Settings,
) -> tuple[PreparedVoice, VoiceoverTiming]:
    """``time_voiceover`` with executables, model and threshold taken from settings."""
    return time_voiceover(
        source,
        approved_script,
        out_dir,
        enabled=settings.voiceover_enabled,
        ffmpeg_bin=settings.ffmpeg_bin,
        whisper_bin=settings.whisper_cli_bin,
        model_path=settings.whisper_model_path,
        threshold=settings.voiceover_script_match_threshold,
    )
