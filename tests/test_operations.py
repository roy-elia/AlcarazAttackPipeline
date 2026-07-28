"""Tests for the isolated queue canary and loopback operations surface."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import operations
import services.operations_status as operations_status
from config import Settings
from models import PipelineStage, Platform
from services.audit import AuditService
from services.operations_status import OperationsStatusService
from services.source_registry import SourceRegistry


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        mock_mode=True,
        audit_runs_dir=tmp_path / "runs",
        candidate_queue_path=tmp_path / "runs" / "candidate_queue.sqlite",
        source_registry_path=tmp_path / "runs" / "source_registry.sqlite",
        youtube_oauth_health_path=tmp_path / "runs" / "oauth_health.sqlite",
        oauth_token_store_path=tmp_path / "runs" / ".secrets" / "tokens.json",
        _env_file=None,
    )


def test_queue_canary_is_isolated_from_configured_production_path(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    result = operations.run_queue_canary(settings)

    assert result["passed"] is True
    assert result["checks"] == [
        "depth",
        "fifo",
        "terminal_states",
        "production_isolation",
    ]
    assert not settings.candidate_queue_path.exists()


def test_status_projection_excludes_private_identifiers(
    tmp_path: Path,
    monkeypatch,
) -> None:
    settings = _settings(tmp_path)
    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(
        operations_status,
        "inspect_status",
        lambda label: {
            "installed": True,
            "loaded": True,
            "healthy": True,
            "state": "running",
            "pid": 123,
            "plist": "/private/secret/path",
        },
    )

    snapshot = OperationsStatusService(
        settings,
        runs_dir=tmp_path / "runs",
    ).snapshot()
    serialized = json.dumps(snapshot)

    assert snapshot["agent"] == {
        "installed": True,
        "loaded": True,
        "healthy": True,
        "state": "running",
    }
    assert "pid" not in serialized
    assert "/private/secret/path" not in serialized
    assert "source_key" not in serialized
    assert "content_sha256" not in serialized


def test_status_projects_allowlisted_latest_discovery_failure_codes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    settings = _settings(tmp_path)
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    AuditService(settings, runs_dir=runs_dir).record_event(
        "private-thread",
        "pipeline_completed",
        stage=PipelineStage.FAILED.value,
        state={
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                "Filtered 3 candidates below 50,000 views.",
                "Rejected source secret-source-id: local vision did not confirm "
                "one coherent moment in the high-edit source.",
            ],
        },
    )
    monkeypatch.setattr(
        operations_status,
        "inspect_status",
        lambda label: {
            "installed": True,
            "loaded": True,
            "healthy": True,
            "state": "running",
        },
    )

    snapshot = OperationsStatusService(
        settings,
        runs_dir=runs_dir,
    ).snapshot()
    serialized = json.dumps(snapshot)

    assert snapshot["discovery"]["latest_failure_reason_codes"] == [
        "view_floor",
        "high_edit_incoherent",
    ]
    assert "discovery_view_floor" in snapshot["alerts"]
    assert "secret-source-id" not in serialized


def test_status_excludes_disabled_sources_from_active_health_counts(
    tmp_path: Path,
    monkeypatch,
) -> None:
    settings = _settings(tmp_path)
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    registry = SourceRegistry(settings, runs_dir=runs_dir)
    registry.register_many(
        ["healthy", "retired"],
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
    )
    registry.record_success(
        "healthy",
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        candidate_count=3,
        tennis_candidate_count=2,
        max_view_count=100_000,
    )
    registry.record_failure(
        "retired",
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        error_type="profile_empty",
    )
    registry.set_enabled(
        "retired",
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        enabled=False,
    )
    monkeypatch.setattr(
        operations_status,
        "inspect_status",
        lambda label: {
            "installed": True,
            "loaded": True,
            "healthy": True,
            "state": "running",
        },
    )

    source_health = OperationsStatusService(
        settings,
        runs_dir=runs_dir,
    ).snapshot()["source_health"]

    assert source_health == {
        "total": 2,
        "enabled_total": 1,
        "disabled": 1,
        "counts": {"healthy": 1},
    }


def test_http_surface_rejects_untrusted_host_and_sets_security_headers() -> None:
    class FakeStatus:
        def snapshot(self) -> dict[str, object]:
            return {"overall_state": "healthy"}

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        operations._handler(FakeStatus(), port=0),  # type: ignore[arg-type]
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/healthz"
        with urllib.request.urlopen(url, timeout=2) as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert response.headers["X-Frame-Options"] == "DENY"
            assert response.headers.get("Access-Control-Allow-Origin") is None

        request = urllib.request.Request(url, headers={"Host": "attacker.example"})
        try:
            urllib.request.urlopen(request, timeout=2)
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        else:
            raise AssertionError("untrusted Host header was accepted")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
