"""Private storage, processing and retention for reviewer voice notes.

A voice note arrives as a Telegram reply to a review. It is stored once, named
by its SHA-256, inside a private application directory (0700, files 0600, no
symlinks), prepared and timed by ``services.voiceover``, and turned into a
``VoiceTake`` bound to both the recording and the approved script. Raw notes
and prepared audio are deleted after ``voiceover_retention_days``; backups
never collect them (they hold media, not pipeline state).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from models import VoiceoverScript, VoiceTake
from services.checkpoint_security import (
    ensure_dedicated_storage_directory,
    ensure_private_subdirectory,
    open_private_file,
    secure_private_file,
)
from services.voiceover import VoiceoverError, time_voiceover_from_settings

if TYPE_CHECKING:
    from config import Settings

VOICE_CATEGORY = "voice"
TAKE_CATEGORY = "voice-take"
#: Telegram's Bot API serves files up to 20 MB through getFile.
MAX_VOICE_NOTE_BYTES = 20 * 1024 * 1024
VOICE_SUFFIXES = {
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}
DEFAULT_VOICE_SUFFIX = ".ogg"  # Telegram voice notes are OGG/Opus


def voice_store(settings: Settings) -> Path:
    """The private voice-note directory, created on first use."""
    return ensure_dedicated_storage_directory(
        settings.voiceover_storage_root.expanduser(), VOICE_CATEGORY
    )


def suffix_for_mime(mime_type: str | None) -> str:
    return VOICE_SUFFIXES.get((mime_type or "").lower(), DEFAULT_VOICE_SUFFIX)


def store_voice_note(data: bytes, suffix: str, settings: Settings) -> tuple[Path, str]:
    """Write a note privately under its SHA-256 name; an identical note is stored once."""
    if not data:
        raise VoiceoverError("voice note is empty")
    if len(data) > MAX_VOICE_NOTE_BYTES:
        raise VoiceoverError("voice note is larger than 20 MB")
    if suffix not in set(VOICE_SUFFIXES.values()):
        raise VoiceoverError("unsupported voice note type")
    sha = hashlib.sha256(data).hexdigest()
    path = voice_store(settings) / f"{sha}{suffix}"
    try:
        fd = open_private_file(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, category=VOICE_CATEGORY)
    except FileExistsError:
        secure_private_file(path, category=VOICE_CATEGORY)
        return path, sha
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
    finally:
        os.close(fd)
    return path, sha


def take_directory(voice_sha256: str, settings: Settings) -> Path:
    """Private per-take folder for the prepared whisper and mix audio."""
    return ensure_private_subdirectory(
        voice_store(settings),
        voice_sha256,
        parent_category=VOICE_CATEGORY,
        category=TAKE_CATEGORY,
    )


def mix_path(voice_sha256: str, settings: Settings) -> Path:
    """The cleaned 48 kHz voice track the renderer mixes in."""
    return voice_store(settings) / voice_sha256 / "voice-mix.wav"


def process_voice_note(
    note_path: Path,
    voice_sha256: str,
    script: VoiceoverScript,
    settings: Settings,
) -> VoiceTake:
    """Prepare and time a stored note against the approved script. Raises VoiceoverError."""
    out_dir = take_directory(voice_sha256, settings)
    prepared, timing = time_voiceover_from_settings(note_path, script.text, out_dir, settings)
    for produced in (prepared.whisper_wav, prepared.mix_wav):
        secure_private_file(produced, category=TAKE_CATEGORY)
    duration = timing.transcript[-1].end_sec if timing.transcript else 0.0
    if duration <= 0:
        raise VoiceoverError("no speech found in the recording")
    return VoiceTake(
        voice_sha256=voice_sha256,
        script_sha256=script.sha256,
        duration_sec=round(min(duration, 60.0), 3),
        words=timing.captions,
        match_score=timing.script_match,
        caption_source=timing.caption_source,
    )


def cleanup_voice_notes(settings: Settings, *, now: float | None = None) -> int:
    """Delete notes and take folders older than the retention window. Returns the count removed."""
    root = settings.voiceover_storage_root.expanduser()
    store = root / f".alcaraz-attack-pipeline-{VOICE_CATEGORY}"
    if not store.is_dir() or store.is_symlink():
        return 0
    cutoff = (now if now is not None else time.time()) - settings.voiceover_retention_days * 86_400
    removed = 0
    for entry in store.iterdir():
        if entry.name.startswith(".") or entry.is_symlink():
            continue  # the ownership marker, or something that is not ours
        try:
            if entry.lstat().st_mtime >= cutoff:
                continue
        except FileNotFoundError:
            continue
        if entry.is_dir():
            shutil.rmtree(entry)
            removed += 1
        elif entry.is_file() and entry.suffix in set(VOICE_SUFFIXES.values()):
            entry.unlink()
            removed += 1
    return removed


def voice_note_maintenance(settings: Settings) -> dict[str, int]:
    """Startup maintenance entry: nothing at all unless a voice store exists."""

    store = settings.voiceover_storage_root.expanduser() / f".alcaraz-attack-pipeline-{VOICE_CATEGORY}"
    if not store.is_dir() or store.is_symlink():
        return {}
    return {"expired_voice_notes": cleanup_voice_notes(settings)}
