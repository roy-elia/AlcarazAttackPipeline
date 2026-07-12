"""Tests for local audit artifact logging."""

from __future__ import annotations

import json
import stat

from config import Settings
from models import PipelineState, Platform
from services.audit import AuditService


def test_audit_service_writes_events_and_latest_state(tmp_path) -> None:
    settings = Settings(audit_enabled=True, audit_runs_dir=tmp_path, _env_file=None)
    service = AuditService(settings=settings)
    state = PipelineState(
        source_platform=Platform.TIKTOK,
        target_platform=Platform.YOUTUBE_SHORTS,
        target_accounts=["example_creator_e"],
    )

    service.record_event(
        thread_id="thread/with unsafe chars",
        event_type="pipeline_started",
        stage="discovery",
        payload={"hello": "world"},
        state=state,
    )

    run_dir = tmp_path / "thread_with_unsafe_chars"
    events = [
        json.loads(line)
        for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    latest_state = json.loads(
        (run_dir / "latest_state.json").read_text(encoding="utf-8")
    )

    assert events[0]["event_type"] == "pipeline_started"
    assert events[0]["payload"] == {"hello": "world"}
    assert "state_snapshot" not in events[0]
    assert latest_state["current_stage"] == "discovery"
    assert latest_state["target_accounts"] == ["example_creator_e"]
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((run_dir / "events.jsonl").stat().st_mode) == 0o600
    assert stat.S_IMODE((run_dir / "latest_state.json").stat().st_mode) == 0o600


def test_audit_service_respects_disabled_setting(tmp_path) -> None:
    settings = Settings(audit_enabled=False, audit_runs_dir=tmp_path, _env_file=None)
    service = AuditService(settings=settings)

    service.record_event(
        thread_id="disabled",
        event_type="noop",
        payload={"ignored": True},
    )

    assert not (tmp_path / "disabled").exists()


def test_audit_service_redacts_secrets_and_signed_url_queries(tmp_path) -> None:
    settings = Settings(audit_enabled=True, audit_runs_dir=tmp_path, _env_file=None)
    service = AuditService(settings=settings)
    service.record_event(
        thread_id="redaction",
        event_type="provider_error",
        payload={
            "authorization": "Bearer should-never-appear",
            "url": "https://cdn.example.com/video.mp4?signature=secret#fragment",
            "message": "bot token 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef",
        },
    )

    serialized = (tmp_path / "redaction" / "events.jsonl").read_text(
        encoding="utf-8"
    )
    event = json.loads(serialized)
    assert "should-never-appear" not in serialized
    assert "signature=secret" not in serialized
    assert "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef" not in serialized
    assert event["payload"]["authorization"] == "[redacted]"
    assert event["payload"]["url"] == "https://cdn.example.com/video.mp4"
