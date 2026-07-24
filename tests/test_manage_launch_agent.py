"""Hermetic tests for the macOS LaunchAgent manager."""

from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

import manage_launch_agent as launch_agent


def _spec(**updates: object) -> launch_agent.LaunchAgentSpec:
    values: dict[str, object] = {
        "label": "com.example.pipeline.youtube-to-tiktok",
        "route": "youtube_to_tiktok",
        "accounts": ("account_one", "account_two"),
        "discovery_mode": "profiles",
        "interval_seconds": 3600,
        "jitter_seconds": 300,
    }
    values.update(updates)
    return launch_agent.LaunchAgentSpec(**values)


def test_plist_is_shell_free_private_and_contains_no_credentials(
    tmp_path: Path,
) -> None:
    payload = launch_agent.build_plist(_spec(), home_dir=tmp_path)
    arguments = payload["ProgramArguments"]
    serialized = plistlib.dumps(payload).decode("utf-8")

    assert arguments[0] == str(launch_agent.PYTHON_BIN)
    assert arguments[1:3] == [
        "-u",
        str(launch_agent.SUPERVISOR_SCRIPT.resolve()),
    ]
    assert "--route" in arguments
    assert "youtube_to_tiktok" in arguments
    assert arguments[arguments.index("--discovery-mode") + 1] == "profiles"
    assert payload["KeepAlive"] is True
    assert payload["RunAtLoad"] is True
    assert payload["Umask"] == 0o077
    assert payload["WorkingDirectory"] == str(launch_agent.PROJECT_DIR)
    assert "TOKEN" not in serialized
    assert "SECRET" not in serialized
    assert ".env" not in serialized


def test_preflight_command_is_bounded_to_requested_route() -> None:
    command = launch_agent.preflight_command(_spec())

    assert command[:2] == [
        str(launch_agent.PYTHON_BIN),
        str(launch_agent.PIPELINE_SCRIPT.resolve()),
    ]
    assert command[-1] == "--preflight-only"
    assert command[command.index("--route") + 1] == "youtube_to_tiktok"
    assert command[command.index("--accounts") + 1 : -1] == [
        "account_one",
        "account_two",
    ]


def test_tiktok_search_service_uses_bounded_search_without_fake_accounts() -> None:
    spec = _spec(
        label="com.example.pipeline.tiktok-to-youtube",
        route="tiktok_to_youtube",
        accounts=(),
        discovery_mode="search",
    )

    arguments = launch_agent.build_program_arguments(spec)
    preflight = launch_agent.preflight_command(spec)

    assert arguments[arguments.index("--discovery-mode") + 1] == "search"
    assert "--accounts" not in arguments
    assert preflight[preflight.index("--discovery-mode") + 1] == "search"
    assert "--accounts" not in preflight


def test_spec_rejects_unsafe_or_overactive_values() -> None:
    with pytest.raises(launch_agent.LaunchAgentError, match="label"):
        _spec(label="../../unsafe").validate()
    with pytest.raises(launch_agent.LaunchAgentError, match="account"):
        _spec(accounts=("valid", "bad;account")).validate()
    with pytest.raises(launch_agent.LaunchAgentError, match="cannot include"):
        _spec(
            route="tiktok_to_youtube",
            discovery_mode="search",
            accounts=("not-used",),
        ).validate()
    with pytest.raises(launch_agent.LaunchAgentError, match="only for"):
        _spec(discovery_mode="search", accounts=()).validate()
    with pytest.raises(launch_agent.LaunchAgentError, match="at least 300"):
        _spec(interval_seconds=30).validate()
    with pytest.raises(launch_agent.LaunchAgentError, match="below the interval"):
        _spec(jitter_seconds=3600).validate()


def test_private_plist_writer_rejects_symlink_and_uses_0600(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "agent.plist"
    launch_agent._write_plist(destination, launch_agent.build_plist(_spec()))

    assert destination.stat().st_mode & 0o777 == 0o600
    assert plistlib.loads(destination.read_bytes())["Label"] == _spec().label

    outside = tmp_path / "outside.plist"
    outside.write_text("preserve", encoding="utf-8")
    destination.unlink()
    destination.symlink_to(outside)
    with pytest.raises(launch_agent.LaunchAgentError, match="symlink"):
        launch_agent._write_plist(destination, launch_agent.build_plist(_spec()))
    assert outside.read_text(encoding="utf-8") == "preserve"


def test_launchctl_status_parser_extracts_health_fields() -> None:
    parsed = launch_agent._parse_launchctl_output(
        """
        state = running
        pid = 4242
        last exit code = 21
        """
    )

    assert parsed == {
        "state": "running",
        "pid": 4242,
        "last_exit_code": 21,
    }
