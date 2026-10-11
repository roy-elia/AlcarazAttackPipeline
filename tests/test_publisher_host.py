"""The one-host publisher guard that stops a restored copy publishing beside the original."""

from __future__ import annotations

import json
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

import manage_publisher_host
import supervisor
from backup_private_state import discover_state_files
from config import Settings
from services import publisher_host
from services.preflight import PreflightService
from services.publisher_host import (
    PublisherHostError,
    PublisherHostRecord,
    claim,
    current_host_id,
    read_record,
    record_host_at_start,
    release,
    verify_publisher_host,
    write_record,
)


LAPTOP_ID = "a" * 32
CLOUD_ID = "b" * 32
# Captured at import, before the autouse conftest fixture stubs the identity.
_REAL_MACHINE_IDENTIFIER = publisher_host._machine_identifier


def _be(monkeypatch: pytest.MonkeyPatch, machine_id: str | None) -> None:
    monkeypatch.setattr(publisher_host, "_machine_identifier", lambda: machine_id)


def _settings(record: Path, **overrides: object) -> Settings:
    return Settings(
        mock_mode=True,
        publisher_host_record_path=record,
        _env_file=None,
        **overrides,
    )


def test_host_id_is_a_digest_not_the_raw_machine_id(monkeypatch) -> None:
    _be(monkeypatch, LAPTOP_ID)
    laptop = current_host_id()
    _be(monkeypatch, CLOUD_ID)

    assert len(laptop) == 32
    assert LAPTOP_ID not in laptop
    assert current_host_id() != laptop


def test_undeterminable_host_fails_closed(monkeypatch, tmp_path) -> None:
    _be(monkeypatch, None)

    with pytest.raises(PublisherHostError, match="could not be determined"):
        verify_publisher_host(_settings(tmp_path / "host.json"))
    assert record_host_at_start(tmp_path / "host.json") is not None
    assert not (tmp_path / "host.json").exists()


def test_linux_identity_reads_machine_id(monkeypatch, tmp_path) -> None:
    machine_id = tmp_path / "machine-id"
    machine_id.write_text(f"{CLOUD_ID}\n")
    monkeypatch.setattr(publisher_host.sys, "platform", "linux")
    monkeypatch.setattr(
        publisher_host,
        "_LINUX_MACHINE_ID_PATHS",
        (tmp_path / "missing", machine_id),
    )

    assert _REAL_MACHINE_IDENTIFIER() == CLOUD_ID


def test_linux_identity_rejects_malformed_machine_id(monkeypatch, tmp_path) -> None:
    machine_id = tmp_path / "machine-id"
    machine_id.write_text("not-a-machine-id\n")
    monkeypatch.setattr(publisher_host.sys, "platform", "linux")
    monkeypatch.setattr(publisher_host, "_LINUX_MACHINE_ID_PATHS", (machine_id,))

    assert _REAL_MACHINE_IDENTIFIER() is None


def test_macos_identity_reads_platform_uuid_without_a_shell(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(command)
        assert "shell" not in kwargs
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=b'  "IOPlatformUUID" = "12345678-ABCD-ABCD-ABCD-1234567890AB"\n',
        )

    monkeypatch.setattr(publisher_host.sys, "platform", "darwin")
    monkeypatch.setattr(publisher_host.subprocess, "run", fake_run)

    assert _REAL_MACHINE_IDENTIFIER() == "12345678-ABCD-ABCD-ABCD-1234567890AB"
    assert calls == [["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]]


def test_unknown_platform_has_no_identity(monkeypatch) -> None:
    monkeypatch.setattr(publisher_host.sys, "platform", "win32")

    assert _REAL_MACHINE_IDENTIFIER() is None


def test_start_claims_a_missing_record_as_a_private_file(monkeypatch, tmp_path) -> None:
    _be(monkeypatch, LAPTOP_ID)
    path = tmp_path / "runs" / "publisher-host.json"

    assert record_host_at_start(path) is None

    record = read_record(path)
    assert record.status == "active"
    assert record.host_id == current_host_id()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert LAPTOP_ID not in path.read_text()
    assert verify_publisher_host(_settings(path)) is False


def test_start_never_overwrites_another_hosts_record(monkeypatch, tmp_path) -> None:
    path = tmp_path / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    claim(path)
    before = path.read_bytes()
    _be(monkeypatch, CLOUD_ID)

    warning = record_host_at_start(path)

    assert warning is not None and "not the recorded publisher" in warning
    assert path.read_bytes() == before
    with pytest.raises(PublisherHostError, match="another machine"):
        verify_publisher_host(_settings(path))


def test_start_never_repairs_an_unreadable_record(monkeypatch, tmp_path) -> None:
    _be(monkeypatch, LAPTOP_ID)
    path = tmp_path / "publisher-host.json"
    path.write_text("{not json")

    assert "unreadable" in (record_host_at_start(path) or "")
    assert path.read_text() == "{not json"
    with pytest.raises(PublisherHostError, match="unreadable"):
        verify_publisher_host(_settings(path))


def test_missing_record_refuses_publishing(monkeypatch, tmp_path) -> None:
    _be(monkeypatch, LAPTOP_ID)

    with pytest.raises(PublisherHostError, match="missing"):
        verify_publisher_host(_settings(tmp_path / "publisher-host.json"))


def test_symlinked_record_is_refused(monkeypatch, tmp_path) -> None:
    _be(monkeypatch, LAPTOP_ID)
    target = tmp_path / "real.json"
    claim(target)
    link = tmp_path / "publisher-host.json"
    link.symlink_to(target)

    with pytest.raises(PublisherHostError, match="not a regular file"):
        verify_publisher_host(_settings(link))
    with pytest.raises(PublisherHostError):
        write_record(link, read_record(target))


def test_active_record_must_name_a_host() -> None:
    with pytest.raises(ValueError):
        PublisherHostRecord(
            status="active",
            host_id=None,
            hostname="laptop",
            recorded_at=datetime.now(timezone.utc),
        )


def test_cutover_release_then_claim_moves_publishing(monkeypatch, tmp_path) -> None:
    laptop_path = tmp_path / "laptop" / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    claim(laptop_path)

    released = release(laptop_path)
    assert released.status == "released"
    with pytest.raises(PublisherHostError, match="released"):
        verify_publisher_host(_settings(laptop_path))
    # A restarted laptop supervisor must not quietly take it back.
    assert record_host_at_start(laptop_path) is not None
    assert read_record(laptop_path).status == "released"

    # The released record travels in the backup to the cloud host.
    cloud_path = tmp_path / "cloud" / "publisher-host.json"
    cloud_path.parent.mkdir()
    cloud_path.write_bytes(laptop_path.read_bytes())
    _be(monkeypatch, CLOUD_ID)
    with pytest.raises(PublisherHostError, match="released"):
        verify_publisher_host(_settings(cloud_path))

    claim(cloud_path)

    assert verify_publisher_host(_settings(cloud_path)) is False


def test_claim_from_another_active_host_requires_force(monkeypatch, tmp_path) -> None:
    path = tmp_path / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    claim(path)
    _be(monkeypatch, CLOUD_ID)

    with pytest.raises(PublisherHostError, match="--force"):
        claim(path)

    claim(path, force=True)
    assert verify_publisher_host(_settings(path)) is False


def test_release_requires_ownership(monkeypatch, tmp_path) -> None:
    path = tmp_path / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    claim(path)
    _be(monkeypatch, CLOUD_ID)

    with pytest.raises(PublisherHostError, match="does not own"):
        release(path)


def test_override_covers_only_another_named_host(monkeypatch, tmp_path) -> None:
    path = tmp_path / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    claim(path)
    _be(monkeypatch, CLOUD_ID)

    assert verify_publisher_host(
        _settings(path, publisher_host_guard_override=True)
    ) is True
    with pytest.raises(PublisherHostError, match="missing"):
        verify_publisher_host(
            _settings(tmp_path / "absent.json", publisher_host_guard_override=True)
        )
    _be(monkeypatch, None)
    with pytest.raises(PublisherHostError, match="could not be determined"):
        verify_publisher_host(_settings(path, publisher_host_guard_override=True))


def test_override_defaults_off() -> None:
    assert Settings(_env_file=None).publisher_host_guard_override is False


def test_preflight_refuses_a_restored_copy(monkeypatch, tmp_path) -> None:
    path = tmp_path / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    claim(path)
    _be(monkeypatch, CLOUD_ID)
    preflight = PreflightService(settings=_settings(path))

    with pytest.raises(ValueError, match="publisher-host guard: the recorded publisher"):
        preflight._validate_publisher_host()


def test_preflight_claims_a_missing_record_for_this_host(monkeypatch, tmp_path) -> None:
    path = tmp_path / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    preflight = PreflightService(settings=_settings(path))

    assert preflight._validate_publisher_host() == "this machine is the recorded publisher"
    assert read_record(path).host_id == current_host_id()


def test_supervisor_start_reports_but_does_not_overwrite(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    path = tmp_path / "publisher-host.json"
    _be(monkeypatch, LAPTOP_ID)
    claim(path)
    before = path.read_bytes()
    _be(monkeypatch, CLOUD_ID)

    supervisor._record_publisher_host(path)

    assert "not the recorded publisher" in capsys.readouterr().err
    assert path.read_bytes() == before


def test_backup_carries_the_publisher_host_record(monkeypatch, tmp_path) -> None:
    _be(monkeypatch, LAPTOP_ID)
    record = tmp_path / "runs" / "publisher-host.json"
    claim(record)

    assert record in discover_state_files(tmp_path)


def test_cli_release_and_status(monkeypatch, tmp_path, capsys) -> None:
    path = tmp_path / "publisher-host.json"
    monkeypatch.setenv("PUBLISHER_HOST_RECORD_PATH", str(path))
    monkeypatch.setattr(
        manage_publisher_host,
        "get_settings",
        lambda: Settings(_env_file=None),
    )
    _be(monkeypatch, LAPTOP_ID)

    assert manage_publisher_host.main(["status"]) == 1
    assert "missing" in json.loads(capsys.readouterr().out)["error"]
    assert manage_publisher_host.main(["claim"]) == 0
    assert json.loads(capsys.readouterr().out)["this_machine_publishes"] is True
    assert manage_publisher_host.main(["release"]) == 0
    released = json.loads(capsys.readouterr().out)
    assert released["status"] == "released"
    assert released["this_machine_publishes"] is False


def test_cli_force_is_only_for_claim(monkeypatch) -> None:
    with pytest.raises(SystemExit):
        manage_publisher_host.main(["release", "--force"])
