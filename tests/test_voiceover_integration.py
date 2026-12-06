"""Voice-over wiring (option B): a voice note replying to a review re-renders the voiced cut.

Everything sits behind ``voiceover_enabled``; the first group of tests proves
that with it off, every touched seam does exactly what it did before.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

import approval_worker
import graph as pipeline_graph
from backup_private_state import discover_state_files
from config import Settings
from models import (
    CreativeBrief,
    PipelineState,
    Platform,
    SourceVideoAsset,
    VideoEditClip,
    VoiceoverScript,
    VoiceTake,
    VoiceWord,
)
from services import voice_notes
from services.brief_revision import plan_revision
from services.renderer import (
    VideoRenderService,
    VoicedRenderRequest,
    _unvoiced_span,
    verify_voice_over_music,
    verify_voice_present,
)
from services.reviewer_feedback import FeedbackCategory, TelegramReviewOutcome
from services.telegram import (
    TELEGRAM_FILE_DOWNLOAD_LIMIT,
    HumanApprovalService,
    TelegramFileTooLarge,
    voice_attachment,
)

SCRIPT_TEXT = (
    "Djokovic and Alcaraz at the Olympics, and every ball comes back because neither "
    "will give the other a short ball."
)
SCRIPT = VoiceoverScript.build(SCRIPT_TEXT, "stakes", ["player:djokovic"], 24.0)
OTHER_SCRIPT = VoiceoverScript.build(SCRIPT_TEXT + " Again.", "stakes", ["player:djokovic"], 24.0)
HAS_FFMPEG = shutil.which("ffmpeg") is not None


def _take(script: VoiceoverScript = SCRIPT, sha: str = "a" * 64) -> VoiceTake:
    return VoiceTake(
        voice_sha256=sha,
        script_sha256=script.sha256,
        duration_sec=5.0,
        words=[
            VoiceWord(word="Djokovic", start_sec=0.2, end_sec=0.7),
            VoiceWord(word="and", start_sec=0.7, end_sec=0.9),
        ],
        match_score=0.9,
        caption_source="transcript",
    )


def _state(**updates: Any) -> PipelineState:
    source = SourceVideoAsset(
        platform=Platform.TIKTOK,
        origin_account="example_creator_b_0",
        video_url="https://www.tiktok.com/@example_creator_b_0/video/7564008762403589398",
        source_id="7564008762403589398",
        view_count=100,
        comment_count=10,
        save_count=5,
        audio_id="a",
        raw_transcript="A long baseline rally.",
    )
    brief = CreativeBrief(
        source=source,
        hook_text="The longest rally of the match",
        clips=[VideoEditClip(start_time=0, end_time=30, overlay_text=None)],
        fact_checks=[],
    )
    state = PipelineState(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        target_accounts=["example_creator_b_0"],
        active_brief=brief,
    )
    return state.model_copy(update=updates)


def _flags(enabled: bool, tmp_path: Path | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        voiceover_enabled=enabled,
        voiceover_storage_root=tmp_path or Path("/nonexistent"),
        voiceover_retention_days=30,
        revision_max_rounds=2,
    )


@pytest.fixture
def voice_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    flags = _flags(True, tmp_path)
    monkeypatch.setattr(pipeline_graph, "get_settings", lambda: flags)
    return flags


@pytest.fixture
def voice_off(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    flags = _flags(False)
    monkeypatch.setattr(pipeline_graph, "get_settings", lambda: flags)
    return flags


# ------------------------------------------------------------ off = unchanged
@pytest.mark.asyncio
async def test_off_strategy_adds_nothing(voice_off: SimpleNamespace) -> None:
    update = {"active_brief": _state().active_brief.model_dump(mode="json", exclude_computed_fields=True)}
    assert await pipeline_graph._voiceover_script_update(_state(), update) == {}


def test_off_review_payload_render_and_worker_options_add_nothing(
    voice_off: SimpleNamespace,
) -> None:
    state = _state(voiceover_script=SCRIPT, voice_take=_take())
    assert pipeline_graph._voiceover_interrupt_fields(state) == {}
    assert pipeline_graph._voiced_render_kwargs(state, voice_off) == {}
    payload = {"voiceover_script": SCRIPT.model_dump(mode="json")}
    assert approval_worker._voiceover_review_options(voice_off, payload) == {}


def test_off_approval_response_without_take_is_unchanged(voice_off: SimpleNamespace) -> None:
    assert (
        pipeline_graph._approval_response_voice_take(
            {"approved": True}, _state(), approved=True, reason=None
        )
        is None
    )


def test_off_maintenance_reports_nothing_without_a_store(tmp_path: Path) -> None:
    assert voice_notes.voice_note_maintenance(_flags(False, tmp_path)) == {}


# ------------------------------------------------------------------ on: graph
@pytest.mark.asyncio
async def test_on_strategy_writes_script_and_drops_old_take(
    voice_on: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agents.voiceover_writer as writer

    async def fake_write(state: PipelineState, *, settings: Any) -> VoiceoverScript:
        assert state.active_brief is not None
        return SCRIPT

    monkeypatch.setattr(writer, "write_voiceover_script", fake_write)
    update = {"active_brief": _state().active_brief.model_dump(mode="json", exclude_computed_fields=True)}
    out = await pipeline_graph._voiceover_script_update(_state(voice_take=_take()), update)
    assert out["voiceover_script"]["sha256"] == SCRIPT.sha256
    assert out["voice_take"] is None


@pytest.mark.asyncio
async def test_on_writer_failure_falls_back_to_plain(
    voice_on: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agents.voiceover_writer as writer

    async def boom(state: PipelineState, *, settings: Any) -> VoiceoverScript:
        raise RuntimeError("model down")

    monkeypatch.setattr(writer, "write_voiceover_script", boom)
    update = {"active_brief": _state().active_brief.model_dump(mode="json", exclude_computed_fields=True)}
    assert await pipeline_graph._voiceover_script_update(_state(), update) == {
        "voiceover_script": None,
        "voice_take": None,
    }


def test_on_review_offers_script_only_until_a_take_exists(voice_on: SimpleNamespace) -> None:
    offered = pipeline_graph._voiceover_interrupt_fields(_state(voiceover_script=SCRIPT))
    assert offered["voiceover_script"]["sha256"] == SCRIPT.sha256
    with_take = _state(voiceover_script=SCRIPT, voice_take=_take())
    # A voiced review offers the change buttons instead of the script.
    assert "voiceover_script" not in pipeline_graph._voiceover_interrupt_fields(with_take)


def test_on_valid_take_is_accepted_as_voiceover_request(voice_on: SimpleNamespace) -> None:
    take = _take()
    accepted = pipeline_graph._approval_response_voice_take(
        {"voice_take": take.model_dump(mode="json")},
        _state(voiceover_script=SCRIPT),
        approved=False,
        reason="voiceover",
    )
    assert accepted == take


@pytest.mark.parametrize(
    ("approved", "reason", "script", "take_script", "message"),
    [
        (True, "voiceover", SCRIPT, SCRIPT, "only accompany"),
        (False, "too_long", SCRIPT, SCRIPT, "only accompany"),
        (False, "voiceover", None, SCRIPT, "no voice-over script"),
        (False, "voiceover", SCRIPT, OTHER_SCRIPT, "different script"),
    ],
)
def test_on_bad_take_is_refused(
    voice_on: SimpleNamespace,
    approved: bool,
    reason: str,
    script: VoiceoverScript | None,
    take_script: VoiceoverScript,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        pipeline_graph._approval_response_voice_take(
            {"voice_take": _take(take_script).model_dump(mode="json")},
            _state(voiceover_script=script),
            approved=approved,
            reason=reason,
        )


def test_voiceover_reason_without_take_is_refused(voice_on: SimpleNamespace) -> None:
    with pytest.raises(ValueError, match="must carry"):
        pipeline_graph._approval_response_voice_take(
            {}, _state(voiceover_script=SCRIPT), approved=False, reason="voiceover"
        )


def test_take_with_feature_off_is_refused(voice_off: SimpleNamespace) -> None:
    with pytest.raises(ValueError, match="no voice-over script"):
        pipeline_graph._approval_response_voice_take(
            {"voice_take": _take().model_dump(mode="json")},
            _state(voiceover_script=SCRIPT),
            approved=False,
            reason="voiceover",
        )


def test_voiceover_revision_rerenders_same_brief_and_costs_a_render() -> None:
    plan = plan_revision(_state().active_brief, FeedbackCategory.VOICEOVER, feedback=None)
    assert plan.route == "render" and plan.brief is None and not plan.discards_source
    assert approval_worker._will_render(FeedbackCategory.VOICEOVER)


def test_voiced_render_only_for_a_take_of_the_current_script(voice_on: SimpleNamespace) -> None:
    kwargs = pipeline_graph._voiced_render_kwargs(
        _state(voiceover_script=SCRIPT, voice_take=_take()), voice_on
    )
    request = kwargs["voiced"]
    assert isinstance(request, VoicedRenderRequest)
    assert request.voice_mix_path.name == "voice-mix.wav"
    stale = _state(voiceover_script=OTHER_SCRIPT, voice_take=_take(SCRIPT))
    assert pipeline_graph._voiced_render_kwargs(stale, voice_on) == {}


# --------------------------------------------------------- review outcome
def test_outcome_with_take_must_be_a_voiceover_rejection() -> None:
    ok = TelegramReviewOutcome(approved=False, reason=FeedbackCategory.VOICEOVER, voice_take=_take())
    assert ok.voice_take is not None
    with pytest.raises(ValidationError):
        TelegramReviewOutcome(approved=True, voice_take=_take())
    with pytest.raises(ValidationError):
        TelegramReviewOutcome(approved=False, reason=FeedbackCategory.VOICEOVER)


def test_resume_carries_take_only_when_the_render_goes_ahead() -> None:
    review = TelegramReviewOutcome(
        approved=False, reason=FeedbackCategory.VOICEOVER, voice_take=_take()
    )
    carried = approval_worker._voice_take_resume_value(review, FeedbackCategory.VOICEOVER)
    assert carried["voice_take"]["voice_sha256"] == "a" * 64
    # Budget dropped the reason: no render, so no take either.
    assert approval_worker._voice_take_resume_value(review, None) == {}


def test_worker_offers_voice_only_for_an_intact_script(tmp_path: Path) -> None:
    flags = _flags(True, tmp_path)
    payload = {"voiceover_script": SCRIPT.model_dump(mode="json")}
    options = approval_worker._voiceover_review_options(flags, payload)
    assert options["voiceover_script"] == SCRIPT_TEXT
    assert callable(options["voice_handler"])
    tampered = {"voiceover_script": {**SCRIPT.model_dump(mode="json"), "text": "Something else."}}
    assert approval_worker._voiceover_review_options(flags, tampered) == {}
    assert approval_worker._voiceover_review_options(flags, {}) == {}


# ---------------------------------------------------------------- telegram
def _tg_settings(tmp_path: Path) -> Settings:
    return Settings(
        mock_mode=False,
        mock_telegram=False,
        mock_publisher=True,
        telegram_bot_token="123:secret",
        telegram_chat_id="-100999",
        telegram_allowed_user_ids={42},
        render_output_dir=tmp_path,
        telegram_poll_lock_path=tmp_path / "poll.lock",
        telegram_review_registry_path=tmp_path / "telegram_reviews.sqlite",
        telegram_approval_timeout_seconds=5,
        _env_file=None,
    )


def _voice_message(*, reply_to: int, user: int = 42, chat: int = -100999, size: int = 1000) -> dict:
    return {
        "chat": {"id": chat},
        "from": {"id": user},
        "reply_to_message": {"message_id": reply_to},
        "voice": {"file_id": "VOICE1", "file_size": size, "mime_type": "audio/ogg"},
    }


class _Cursor:
    def cursor(self) -> int | None:
        return None

    def advance_cursor(self, _offset: int) -> None:
        return None


def _wired_service(
    tmp_path: Path, updates: list[dict], monkeypatch: pytest.MonkeyPatch
) -> tuple[HumanApprovalService, list[str]]:
    service = HumanApprovalService(settings=_tg_settings(tmp_path))
    batches = [updates]
    sent: list[str] = []

    async def get_updates(offset: int | None, timeout: int) -> list[dict]:
        if batches:
            return batches.pop(0)
        raise TimeoutError("no more updates")

    async def download(message: dict) -> tuple[bytes, str]:
        return b"voice-bytes", ".ogg"

    async def send_text(text: str, **_kwargs: Any) -> dict:
        sent.append(text)
        return {"message_id": 999}

    async def discard(_message_id: int) -> None:
        return None

    monkeypatch.setattr(service, "_get_updates", get_updates)
    monkeypatch.setattr(service, "_download_voice_note", download)
    monkeypatch.setattr(service, "_send_text", send_text)
    monkeypatch.setattr(service, "_discard_review_keyboard", discard)
    monkeypatch.setattr(service, "_updates_cursor", lambda: _Cursor())
    return service, sent


@pytest.mark.asyncio
async def test_voice_reply_to_the_prompt_ends_the_review_with_a_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    updates = [{"update_id": 1, "message": _voice_message(reply_to=77)}]
    service, _sent = _wired_service(tmp_path, updates, monkeypatch)
    handled: list[bytes] = []

    async def handler(data: bytes, suffix: str) -> VoiceTake:
        handled.append(data)
        return _take()

    outcome = await service._wait_for_review(
        "abc", details_message_id=10, voice_prompt_id=77, voice_handler=handler
    )
    assert handled == [b"voice-bytes"]
    assert outcome.reason is FeedbackCategory.VOICEOVER and not outcome.approved
    assert outcome.voice_take == _take()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        _voice_message(reply_to=10),  # a reply to the video, not the voice prompt
        _voice_message(reply_to=77, user=7),  # someone else
        _voice_message(reply_to=77, chat=-1),  # another chat
    ],
)
async def test_other_voice_messages_are_ignored_and_never_become_feedback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: dict
) -> None:
    service, sent = _wired_service(tmp_path, [{"update_id": 1, "message": message}], monkeypatch)

    async def handler(data: bytes, suffix: str) -> VoiceTake:
        raise AssertionError("must not be called")

    with pytest.raises(TimeoutError):
        await service._wait_for_review(
            "abc", details_message_id=10, voice_prompt_id=77, voice_handler=handler
        )
    assert sent == []  # no acknowledgement, no feedback prompt


@pytest.mark.asyncio
async def test_refused_take_tells_the_reviewer_and_keeps_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.voiceover import VoiceoverError

    service, sent = _wired_service(
        tmp_path, [{"update_id": 1, "message": _voice_message(reply_to=77)}], monkeypatch
    )

    async def handler(data: bytes, suffix: str) -> VoiceTake:
        raise VoiceoverError("recording does not read the approved script (match 0.10 < 0.25)")

    with pytest.raises(TimeoutError):
        await service._wait_for_review(
            "abc", details_message_id=10, voice_prompt_id=77, voice_handler=handler
        )
    assert len(sent) == 1 and "does not read the approved script" in sent[0]
    assert "secret" not in sent[0]


@pytest.mark.asyncio
async def test_voice_prompt_is_only_sent_when_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, sent = _wired_service(tmp_path, [], monkeypatch)
    assert await service._send_voice_prompt(SCRIPT_TEXT, details_message_id=10, enabled=False) is None
    assert await service._send_voice_prompt(None, details_message_id=10, enabled=True) is None
    assert sent == []
    assert await service._send_voice_prompt(SCRIPT_TEXT, details_message_id=10, enabled=True) == 999
    assert SCRIPT_TEXT in sent[0] and "Approving now publishes the plain edit" in sent[0]


def _download_service(tmp_path: Path, handler: Any) -> HumanApprovalService:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return HumanApprovalService(settings=_tg_settings(tmp_path), client=client)


@pytest.mark.asyncio
async def test_download_refuses_declared_oversize_before_any_request(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made")

    service = _download_service(tmp_path, handler)
    with pytest.raises(TelegramFileTooLarge):
        await service._download_voice_note(
            _voice_message(reply_to=77, size=TELEGRAM_FILE_DOWNLOAD_LIMIT + 1)
        )


@pytest.mark.asyncio
async def test_download_fetches_via_getfile_and_checks_size(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/file_1.oga", "file_size": 5}})
        assert request.url.path.endswith("/file/bot123:secret/voice/file_1.oga")
        return httpx.Response(200, content=b"hello")

    service = _download_service(tmp_path, handler)
    data, suffix = await service._download_voice_note(_voice_message(reply_to=77))
    assert (data, suffix) == (b"hello", ".ogg")


@pytest.mark.asyncio
async def test_download_refuses_a_traversal_file_path(tmp_path: Path) -> None:
    from services.telegram import VoiceNoteRefused

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": {"file_path": "../etc/passwd"}})

    service = _download_service(tmp_path, handler)
    with pytest.raises(VoiceNoteRefused):
        await service._download_voice_note(_voice_message(reply_to=77))


def test_voice_attachment_detection() -> None:
    assert voice_attachment({"voice": {"file_id": "x"}}) is not None
    assert voice_attachment({"audio": {"file_id": "x"}}) is not None
    assert voice_attachment({"text": "hi"}) is None


# ------------------------------------------------------------ feedback worker
@pytest.mark.asyncio
async def test_feedback_worker_skips_voice_notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import feedback_worker
    from services.telegram_review_registry import TelegramReviewRegistry

    settings = _tg_settings(tmp_path)
    registry = TelegramReviewRegistry.from_settings(settings)
    service = HumanApprovalService(settings=settings)

    async def get_updates(offset: int | None, timeout: int) -> list[dict]:
        return [{"update_id": 41, "message": {**_voice_message(reply_to=10), "caption": "/retry x"}}]

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("voice notes must not reach commands or feedback")

    monkeypatch.setattr(service, "_get_updates", get_updates)
    monkeypatch.setattr(feedback_worker, "command_reply_for_update", never)
    monkeypatch.setattr(feedback_worker, "feedback_from_update", never)
    recorded = await feedback_worker.poll_once(settings=settings, service=service, registry=registry)
    assert recorded == 0
    assert registry.cursor() == 42


# --------------------------------------------------------- storage/retention
def test_store_voice_note_is_private_and_named_by_digest(tmp_path: Path) -> None:
    settings = _flags(True, tmp_path)
    path, sha = voice_notes.store_voice_note(b"take-one", ".ogg", settings)
    assert path.name == f"{sha}.ogg"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    again, sha_again = voice_notes.store_voice_note(b"take-one", ".ogg", settings)
    assert (again, sha_again) == (path, sha)


def test_store_voice_note_refuses_oversize_and_odd_types(tmp_path: Path) -> None:
    from services.voiceover import VoiceoverError

    settings = _flags(True, tmp_path)
    with pytest.raises(VoiceoverError):
        voice_notes.store_voice_note(b"x" * (voice_notes.MAX_VOICE_NOTE_BYTES + 1), ".ogg", settings)
    with pytest.raises(VoiceoverError):
        voice_notes.store_voice_note(b"x", ".exe", settings)


def test_cleanup_removes_only_expired_notes_and_takes(tmp_path: Path) -> None:
    settings = _flags(True, tmp_path)
    old_path, old_sha = voice_notes.store_voice_note(b"old", ".ogg", settings)
    new_path, _ = voice_notes.store_voice_note(b"new", ".ogg", settings)
    take_dir = voice_notes.take_directory(old_sha, settings)
    long_ago = time.time() - 40 * 86_400
    os.utime(old_path, (long_ago, long_ago))
    os.utime(take_dir, (long_ago, long_ago))
    assert voice_notes.cleanup_voice_notes(settings) == 2
    assert not old_path.exists() and not take_dir.exists()
    assert new_path.exists()
    assert voice_notes.voice_note_maintenance(settings) == {"expired_voice_notes": 0}


def test_backups_never_collect_the_voice_store(tmp_path: Path) -> None:
    root = tmp_path / "project"
    store = root / "runs" / ".alcaraz-attack-pipeline-voice"
    store.mkdir(parents=True)
    (store / "abc.ogg").write_bytes(b"voice")
    (store / "sneaky.sqlite").write_bytes(b"not state")
    (root / "runs" / "real.sqlite").write_bytes(b"state")
    found = {p.name for p in discover_state_files(root)}
    assert "real.sqlite" in found
    assert "sneaky.sqlite" not in found and "abc.ogg" not in found


# ---------------------------------------------------------------- renderer
class _Ledger:
    def __init__(self, grant: object | None) -> None:
        self.grant = grant

    def active_grant_for(self, **kwargs: Any) -> object | None:
        assert kwargs["watermark_removal_required"] is True
        return self.grant


def _render_service(tmp_path: Path, grant: object | None) -> VideoRenderService:
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_rights_confirmed=True,
        approved_source_accounts=["example_creator_b_0"],
        _env_file=None,
    )
    service = VideoRenderService(settings=settings)
    service.rights_ledger = _Ledger(grant)  # type: ignore[attr-defined]
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", [None, object()])
async def test_voiced_props_letterbox_unless_grant_allows_reframing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grant: object | None
) -> None:
    import services.follow_crop as follow_crop

    class Track:
        motion_peak = None

        def to_remotion(self) -> dict:
            return {"zoom": 1.15, "keyframes": [], "players": []}

    monkeypatch.setattr(follow_crop, "track_file", lambda *_a, **_k: Track())
    service = _render_service(tmp_path, grant)
    mix = tmp_path / "voice-mix.wav"
    mix.write_bytes(b"RIFF")
    work = tmp_path / "work"
    work.mkdir()
    brief = _state().active_brief
    props, music_sha, notes = await service._voiced_props(
        brief,
        VoicedRenderRequest(script=SCRIPT, take=_take(), voice_mix_path=mix),
        tmp_path / "source.mp4",
        work,
        source_width=1080,
        source_height=1440,
        clips=tuple(brief.clips),
        destination_platform=Platform.YOUTUBE_SHORTS,
    )
    assert music_sha is None and notes == []
    assert (props["cropTrack"] is None) is (grant is None)
    assert props["voiceSrc"] == "voice.wav" and (work / "voice.wav").read_bytes() == b"RIFF"
    assert props["captionWords"][0] == {"word": "Djokovic", "startSec": 0.2, "endSec": 0.7}
    assert props["nameTags"] == [] and props["replay"] is None and props["musicSrc"] is None


def _music_service(tmp_path: Path, **overrides: Any) -> tuple[VideoRenderService, str]:
    import hashlib
    import json

    library = tmp_path / "music"
    library.mkdir()
    (library / "drop-one.wav").write_bytes(b"track-bytes")
    sha = hashlib.sha256(b"track-bytes").hexdigest()
    track = {
        "track_id": "drop-one",
        "file": "drop-one.wav",
        "sha256": sha,
        "licence_source": "Operator-supplied test track",
        "attribution_required": False,
        "bpm": 120,
        "duration_sec": 60,
        "beat_times_sec": [i * 0.5 for i in range(120)],
        "drop_times_sec": [20.0],
        "title": "Drop One",
        "artist": "Test Artist",
    }
    manifest = library / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "tracks": [track]}))
    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        source_rights_confirmed=True,
        approved_source_accounts=["example_creator_b_0"],
        music_library_enabled=True,
        music_library_manifest_path=manifest,
        music_usage_path=tmp_path / "usage" / "music_usage.json",
        **overrides,
        _env_file=None,
    )
    service = VideoRenderService(settings=settings)
    service.rights_ledger = _Ledger(None)  # type: ignore[attr-defined]
    return service, sha


async def _music_props(tmp_path: Path, service: VideoRenderService, monkeypatch: pytest.MonkeyPatch):
    import services.follow_crop as follow_crop
    from services.follow_crop import TimeWindow

    class Track:
        motion_peak = TimeWindow(start_sec=12.0, end_sec=13.0)

        def to_remotion(self) -> dict:
            raise AssertionError("no grant: the crop must not be used")

    monkeypatch.setattr(follow_crop, "track_file", lambda *_a, **_k: Track())
    mix = tmp_path / "voice-mix.wav"
    mix.write_bytes(b"RIFF")
    work = tmp_path / "work"
    work.mkdir()
    brief = _state().active_brief
    return work, await service._voiced_props(
        brief,
        VoicedRenderRequest(script=SCRIPT, take=_take(), voice_mix_path=mix),
        tmp_path / "source.mp4",
        work,
        source_width=1080,
        source_height=1440,
        clips=tuple(brief.clips),
        destination_platform=Platform.YOUTUBE_SHORTS,
    )


@pytest.mark.asyncio
async def test_voiced_props_place_the_track_drop_on_the_motion_peak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, sha = _music_service(tmp_path)
    work, (props, music_sha, notes) = await _music_props(tmp_path, service, monkeypatch)
    assert music_sha == sha
    assert props["cropTrack"] is None
    assert props["musicSrc"] == "music.wav" and (work / "music.wav").read_bytes() == b"track-bytes"
    # Drop at 20 s in the track lands on the 12 s motion peak: start 8 s in.
    assert props["musicStartSec"] == 8.0 and props["bpm"] == 120
    drop_beat = next(b for b in props["beats"] if b["timeSec"] == 12.0)
    assert drop_beat["strength"] == 1.0
    assert notes == ["Music: Drop One - Test Artist (120 BPM), drop placed at 12.0s."]
    # Choosing is not using: rotation only counts a render that passed its checks.
    from services.music_library import load_usage

    assert load_usage(service.settings.music_usage_path) == {}


@pytest.mark.asyncio
async def test_blocklisted_or_recent_track_leaves_the_edit_without_music(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _sha = _music_service(tmp_path, music_blocklist=["drop one"])
    _work, (props, music_sha, notes) = await _music_props(tmp_path, service, monkeypatch)
    assert props["musicSrc"] is None and music_sha is None and notes == []
    assert props["bpm"] == 120 and props["beats"]  # placeholder grid


@pytest.mark.asyncio
async def test_music_off_skips_the_tracker_without_a_reframing_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import services.follow_crop as follow_crop

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("tracker should not run")

    monkeypatch.setattr(follow_crop, "track_file", boom)
    service = _render_service(tmp_path, None)
    mix = tmp_path / "voice-mix.wav"
    mix.write_bytes(b"RIFF")
    work = tmp_path / "work"
    work.mkdir()
    brief = _state().active_brief
    props, music_sha, _notes = await service._voiced_props(
        brief,
        VoicedRenderRequest(script=SCRIPT, take=_take(), voice_mix_path=mix),
        tmp_path / "source.mp4",
        work,
        source_width=1080,
        source_height=1440,
        clips=tuple(brief.clips),
        destination_platform=Platform.YOUTUBE_SHORTS,
    )
    assert props["cropTrack"] is None and music_sha is None


def test_unvoiced_span_is_the_longer_quiet_end() -> None:
    words = [VoiceWord(word="a", start_sec=1.0, end_sec=1.5), VoiceWord(word="b", start_sec=2.0, end_sec=20.0)]
    assert _unvoiced_span(words, 30.0) == (20.0, 30.0)
    assert _unvoiced_span(words, 20.0) == (0.0, 1.0)
    assert _unvoiced_span([], 30.0) is None


@pytest.mark.asyncio
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
async def test_voice_over_music_check_fails_when_the_music_buries_the_voice(tmp_path: Path) -> None:
    settings = Settings(_env_file=None)
    ducked, buried = tmp_path / "ducked.wav", tmp_path / "buried.wav"
    # First 2 s stand for the voiced span, the last second for music alone.
    _tone(ducked, "if(lt(t\\,2)\\,0.4\\,0.1)*sin(2*PI*220*t)")
    _tone(buried, "if(lt(t\\,2)\\,0.05\\,0.5)*sin(2*PI*220*t)")
    margin = await verify_voice_over_music(ducked, (0.0, 2.0), (2.0, 3.0), settings)
    assert margin is not None and margin > 6
    with pytest.raises(ValueError, match="buries"):
        await verify_voice_over_music(buried, (0.0, 2.0), (2.0, 3.0), settings)
    assert await verify_voice_over_music(buried, (0.0, 2.0), (2.8, 3.0), settings) is None


def _tone(path: Path, expr: str) -> None:
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
         f"aevalsrc={expr}:s=16000:d=3", str(path)],
        check=True,
        timeout=60,
    )


@pytest.mark.asyncio
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
async def test_voice_present_check_passes_speech_level_and_fails_silence(tmp_path: Path) -> None:
    settings = Settings(_env_file=None)
    loud, silent = tmp_path / "loud.wav", tmp_path / "silent.wav"
    _tone(loud, "0.3*sin(2*PI*220*t)")
    _tone(silent, "0")
    assert await verify_voice_present(loud, 0.5, 2.5, settings) > -45
    with pytest.raises(ValueError, match="too quiet"):
        await verify_voice_present(silent, 0.5, 2.5, settings)


@pytest.mark.asyncio
async def test_voiceover_revision_round_keeps_brief_and_take_and_routes_to_render() -> None:
    from models import ApprovalDecision, PipelineStage

    state = _state(
        approval_status=ApprovalDecision.REJECTED,
        current_stage=PipelineStage.REJECTED,
        revision_reason=FeedbackCategory.VOICEOVER.value,
        revision_round=0,
        voiceover_script=SCRIPT,
        voice_take=_take(),
    )
    assert pipeline_graph._route_after_approval(state) == "revision"
    update = await pipeline_graph.revision_node(state)
    assert update["revision_round"] == 1  # the voiced re-render spends one round
    assert "active_brief" not in update
    revised = PipelineState.model_validate(
        {**state.model_dump(mode="json", exclude_computed_fields=True), **update}
    )
    assert pipeline_graph._route_after_revision(revised) == "render"
    assert revised.voice_take == _take()
