"""Tests for the rights-gated canary initializer."""

from __future__ import annotations

from argparse import Namespace
import pytest

import initialize_canary_environment as initializer


def _args(**overrides: object) -> Namespace:
    values = {
        "licensor": "Actual Rights Holder",
        "evidence_reference": "license-2026-001",
        "valid_from": "2026-07-19",
        "valid_until": "2027-07-19",
        "territory": "global",
        "confirm_rights": True,
        "enable_live_publisher": False,
        "dry_run": False,
    }
    values.update(overrides)
    return Namespace(**values)


def test_enable_live_publisher_can_be_parsed_without_rights_arguments() -> None:
    args = initializer._parse_args(["--enable-live-publisher"])

    assert args.confirm_rights is False
    assert args.enable_live_publisher is True
    assert args.territory == "worldwide"


def test_permission_inputs_normalize_codebase_values() -> None:
    permission = initializer._normalized_permission_inputs(_args())

    assert permission["territory"] == "worldwide"
    assert permission["valid_from"] == "2026-07-19T00:00:00+00:00"
    assert permission["valid_until"] == "2027-07-20T00:00:00+00:00"


def test_placeholder_rights_are_rejected() -> None:
    with pytest.raises(initializer.InitializationError, match="real permission"):
        initializer._normalized_permission_inputs(
            _args(licensor="Legitimate Licensor")
        )


def test_env_updates_are_atomic_and_deduplicate_target_keys(tmp_path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "KEEP_ME=1\nAPPROVED_SOURCE_ACCOUNTS=old\nAPPROVED_SOURCE_ACCOUNTS=duplicate\n",
        encoding="utf-8",
    )

    initializer._update_env_file(
        env_path,
        {
            "APPROVED_SOURCE_ACCOUNTS": "example_creator_a,example_creator_b",
            "SOURCE_RIGHTS_CONFIRMED": "true",
        },
    )

    assert env_path.read_text(encoding="utf-8") == (
        "KEEP_ME=1\nAPPROVED_SOURCE_ACCOUNTS=example_creator_a,example_creator_b\n"
        "SOURCE_RIGHTS_CONFIRMED=true\n"
    )
    assert env_path.stat().st_mode & 0o777 == 0o600


def test_matching_grant_requires_all_reuse_permissions() -> None:
    permission = initializer._normalized_permission_inputs(_args())
    grant = {
        "source_account": "example_creator_a",
        "source_platform": "youtube_shorts",
        "destination_platforms": ["tiktok"],
        "licensor": permission["licensor"],
        "evidence_reference": permission["evidence_reference"],
        "valid_from": permission["valid_from"],
        "valid_until": permission["valid_until"],
        "territories": ["worldwide"],
        "derivative_edits_allowed": True,
        "commercial_use_allowed": True,
        "audio_cleared": True,
        "graphics_cleared": True,
        "revoked_at": None,
    }

    assert initializer._grant_matches(
        grant,
        account="example_creator_a",
        permission=permission,
    )
    grant["audio_cleared"] = False
    assert not initializer._grant_matches(
        grant,
        account="example_creator_a",
        permission=permission,
    )


def test_seed_rights_invokes_manage_rights_for_both_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    permission = initializer._normalized_permission_inputs(_args())
    calls: list[list[str]] = []

    def fake_run(arguments, *, quiet=False):
        if arguments[:2] == ["list", "--active-only"]:
            return []
        calls.append(list(arguments))
        return {}

    monkeypatch.setattr(initializer, "_run_manage_rights", fake_run)
    initializer._seed_rights(permission)

    assert [call[call.index("--source-account") + 1] for call in calls] == [
        "example_creator_a",
        "example_creator_b",
    ]
    assert all(
        call[call.index("--source-platform") + 1] == "youtube_shorts"
        and call[call.index("--destination-platform") + 1] == "tiktok"
        for call in calls
    )


def test_phase_two_requires_existing_rights_and_preserves_private_flags(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "APPROVED_SOURCE_ACCOUNTS=example_creator_a,example_creator_b\n"
        "SOURCE_RIGHTS_CONFIRMED=true\n"
        "DESTINATION_TERRITORY=worldwide\n"
        "TIKTOK_PRIVACY_LEVEL=SELF_ONLY\n"
        "ALLOW_PUBLIC_POSTS=false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(initializer, "ENV_PATH", env_path)
    monkeypatch.setattr(
        initializer,
        "_run_manage_rights",
        lambda _arguments, quiet=False: [
            {
                "source_account": account,
                "source_platform": "youtube_shorts",
                "destination_platforms": ["tiktok"],
                "territories": ["worldwide"],
                "revoked_at": None,
                "derivative_edits_allowed": True,
                "commercial_use_allowed": True,
                "audio_cleared": True,
                "graphics_cleared": True,
            }
            for account in initializer.CANARY_ACCOUNTS
        ],
    )

    args = _args(confirm_rights=False, enable_live_publisher=True)
    initializer.initialize(args)
    values = initializer._read_env_values(env_path)

    assert values["MOCK_PUBLISHER"] == "false"
    assert values["TIKTOK_PUBLISH_ENABLED"] == "true"
    assert values["TIKTOK_PRIVACY_LEVEL"] == "SELF_ONLY"
    assert values["ALLOW_PUBLIC_POSTS"] == "false"


def test_interrupted_env_write_leaves_no_temporary_credentials(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("KEEP_ME=1\n", encoding="utf-8")
    real_fsync = initializer.os.fsync

    def interrupted_fsync(fileno: int) -> None:
        real_fsync(fileno)
        raise KeyboardInterrupt

    monkeypatch.setattr(initializer.os, "fsync", interrupted_fsync)

    with pytest.raises(KeyboardInterrupt):
        initializer._update_env_file(env_path, {"TELEGRAM_BOT_TOKEN": "123:secret"})

    assert env_path.read_text(encoding="utf-8") == "KEEP_ME=1\n"
    assert [entry.name for entry in tmp_path.iterdir()] == [".env"]


def test_quiet_rights_lookup_never_prints_the_ledger_payload(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    class Completed:
        returncode = 0
        stdout = '[{"licensor": "Private Licensor"}]'
        stderr = ""

    monkeypatch.setattr(
        initializer.subprocess,
        "run",
        lambda *_args, **_kwargs: Completed(),
    )
    quiet = initializer._run_manage_rights(["list", "--active-only"], quiet=True)
    assert "Private Licensor" not in capsys.readouterr().out

    loud = initializer._run_manage_rights(["list", "--active-only"])
    assert "Private Licensor" in capsys.readouterr().out
    assert quiet == loud
