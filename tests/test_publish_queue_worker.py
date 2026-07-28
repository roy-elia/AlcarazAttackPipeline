"""Tests for publication-window dispatch of approved candidates."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from config import Settings
from models import Platform

import publish_queue_worker


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        mock_mode=True,
        candidate_queue_enabled=True,
        candidate_queue_path=tmp_path / "candidate_queue.sqlite",
        scheduler_posting_window_enabled=True,
        scheduler_timezone="Asia/Nicosia",
        scheduler_posting_window_start="17:00",
        scheduler_posting_window_end="20:00",
        _env_file=None,
    )


def test_dispatcher_does_nothing_before_publication_window(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    monkeypatch.setattr(
        publish_queue_worker,
        "get_settings",
        lambda: _settings(tmp_path),
    )

    result = publish_queue_worker.main(
        ["--destination", "youtube_shorts", "--runs-dir", str(runs_dir)],
        now=datetime(2026, 7, 26, 10, 0, tzinfo=timezone.utc),
        runner=lambda command, timeout, grace: 99,
    )

    assert result == 0


def test_dispatcher_claims_and_resumes_exact_queued_thread(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    checkpoint = tmp_path / "checkpoints.sqlite"
    candidate = SimpleNamespace(
        candidate_id="a" * 64,
        thread_id="thread-queued",
        checkpoint_db=checkpoint,
        runs_dir=runs_dir,
        state="publishing",
    )
    observed: dict[str, object] = {}

    class FakeLedger:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def successful_publish_count(self, **_kwargs) -> int:
            return 0

    class FakeQueue:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def prune_expired(self, **_kwargs) -> int:
            return 0

        def claim_next(self, destination: Platform, **_kwargs):
            observed["destination"] = destination
            return candidate

        def get_for_thread(self, thread_id: str):
            observed["thread_id"] = thread_id
            return SimpleNamespace(state="published")

        def mark_failed(self, *_args, **_kwargs) -> None:
            raise AssertionError("successful dispatch marked the candidate failed")

    def runner(command, timeout: float, grace: float) -> int:
        observed["command"] = tuple(command)
        observed["timeout"] = timeout
        observed["grace"] = grace
        return 0

    monkeypatch.setattr(
        publish_queue_worker,
        "get_settings",
        lambda: _settings(tmp_path),
    )
    monkeypatch.setattr(publish_queue_worker, "PublishLedger", FakeLedger)
    monkeypatch.setattr(publish_queue_worker, "CandidateQueue", FakeQueue)

    result = publish_queue_worker.main(
        [
            "--destination",
            "youtube_shorts",
            "--runs-dir",
            str(runs_dir),
            "--timeout",
            "120",
        ],
        now=datetime(2026, 7, 26, 15, 30, tzinfo=timezone.utc),
        runner=runner,
    )

    command = observed["command"]
    assert result == 0
    assert observed["destination"] == Platform.YOUTUBE_SHORTS
    assert command[1] == str(publish_queue_worker.APPROVAL_WORKER)
    assert command[command.index("--thread-id") + 1] == "thread-queued"
    assert "--resume-queued" in command

