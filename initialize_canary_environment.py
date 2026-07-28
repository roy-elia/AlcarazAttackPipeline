#!/usr/bin/env python3
"""Safely initialize the private TikTok canary configuration.

This utility deliberately requires the operator to provide real permission
details. It never treats placeholder text as evidence and never enables public
posting. Rights records are created through the existing ``manage_rights.py``
CLI, then the local ``.env`` file is updated only after those commands succeed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Sequence


PROJECT_ROOT = Path(__file__).resolve().parent
ENV_PATH = PROJECT_ROOT / ".env"
MANAGE_RIGHTS_PATH = PROJECT_ROOT / "manage_rights.py"
CANARY_ACCOUNTS = ("example_creator_a", "example_creator_b")
ENV_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
PLACEHOLDER_VALUES = frozenset(
    {
        "legitimate licensor",
        "verified verification reference",
        "replace me",
        "placeholder",
        "test",
    }
)


class InitializationError(RuntimeError):
    """Raised when canary initialization cannot complete safely."""


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Initialize rights-gated TikTok canary settings for AEP accounts."
    )
    parser.add_argument(
        "--licensor",
        required=False,
        help="Actual person or organization that granted reuse permission.",
    )
    parser.add_argument(
        "--evidence-reference",
        required=False,
        help="Non-secret reference to the actual license, agreement, or permission record.",
    )
    parser.add_argument(
        "--valid-from",
        required=False,
        help="ISO-8601 start date or timestamp. Date-only values use UTC midnight.",
    )
    parser.add_argument(
        "--valid-until",
        required=False,
        help=(
            "ISO-8601 end date or timestamp. A date-only value includes the full "
            "UTC end date."
        ),
    )
    parser.add_argument(
        "--territory",
        default="worldwide",
        help="Rights territory, such as worldwide or cyprus. 'global' maps to worldwide.",
    )
    parser.add_argument(
        "--confirm-rights",
        action="store_true",
        help="Attest that the supplied permission details are genuine and current.",
    )
    parser.add_argument(
        "--enable-live-publisher",
        action="store_true",
        help="Also set MOCK_MODE=false and MOCK_PUBLISHER=false after ledger success.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and print the planned changes without writing anything.",
    )
    return parser.parse_args(argv)


def _non_placeholder(value: str, label: str) -> str:
    normalized = " ".join(value.split())
    if not normalized or normalized.casefold() in PLACEHOLDER_VALUES:
        raise InitializationError(f"{label} must contain real permission details")
    return normalized


def _parse_permission_timestamp(raw: str, *, end_date_is_inclusive: bool) -> datetime:
    value = raw.strip()
    if not value:
        raise InitializationError("permission timestamps must not be blank")
    try:
        if len(value) == 10:
            parsed_date = date.fromisoformat(value)
            if end_date_is_inclusive:
                parsed_date += timedelta(days=1)
            return datetime.combine(parsed_date, time.min, tzinfo=timezone.utc)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InitializationError(f"invalid permission timestamp: {raw!r}") from exc
    if parsed.tzinfo is None:
        raise InitializationError("timestamp values must include a timezone")
    return parsed.astimezone(timezone.utc)


def _normalized_permission_inputs(args: argparse.Namespace) -> dict[str, str]:
    if not args.confirm_rights:
        raise InitializationError(
            "refusing to seed rights without --confirm-rights and real permission details"
        )
    missing = [
        name
        for name in ("licensor", "evidence_reference", "valid_from", "valid_until")
        if not getattr(args, name, None)
    ]
    if missing:
        raise InitializationError(
            "--confirm-rights requires: "
            + ", ".join(f"--{name.replace('_', '-')}" for name in missing)
        )
    licensor = _non_placeholder(args.licensor, "--licensor")
    evidence_reference = _non_placeholder(
        args.evidence_reference,
        "--evidence-reference",
    )
    valid_from = _parse_permission_timestamp(
        args.valid_from,
        end_date_is_inclusive=False,
    )
    valid_until = _parse_permission_timestamp(
        args.valid_until,
        end_date_is_inclusive=True,
    )
    if valid_until <= valid_from:
        raise InitializationError("--valid-until must be after --valid-from")
    territory = args.territory.strip().casefold()
    if territory == "global":
        territory = "worldwide"
    if not territory:
        raise InitializationError("--territory must not be blank")
    return {
        "licensor": licensor,
        "evidence_reference": evidence_reference,
        "valid_from": valid_from.isoformat(),
        "valid_until": valid_until.isoformat(),
        "territory": territory,
    }


def _manage_rights_command(arguments: Sequence[str]) -> list[str]:
    if not MANAGE_RIGHTS_PATH.is_file():
        raise InitializationError(f"missing rights utility: {MANAGE_RIGHTS_PATH}")
    return [sys.executable, str(MANAGE_RIGHTS_PATH), *arguments]


def _run_manage_rights(arguments: Sequence[str], *, quiet: bool = False) -> Any:
    """Run the existing rights CLI without echoing evidence or ledger payloads."""

    command = _manage_rights_command(arguments)
    completed = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise InitializationError(
            f"manage_rights.py failed with exit code {completed.returncode}"
        )
    if not quiet:
        print(f"[ok] manage_rights.py {' '.join(arguments[:2])}")
        if completed.stdout.strip():
            # Quiet callers read the ledger payload; they must not print it.
            print(f"[manage_rights stdout]\n{completed.stdout.rstrip()}")
    if completed.stderr.strip():
        print(f"[manage_rights stderr]\n{completed.stderr.rstrip()}")
    try:
        return json.loads(completed.stdout) if completed.stdout.strip() else None
    except json.JSONDecodeError as exc:
        raise InitializationError("manage_rights.py returned invalid JSON") from exc


def _grant_matches(
    grant: dict[str, Any],
    *,
    account: str,
    permission: dict[str, str],
) -> bool:
    destination_platforms = grant.get("destination_platforms") or []
    territories = grant.get("territories") or []
    try:
        valid_from = datetime.fromisoformat(
            str(grant.get("valid_from", "")).replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        valid_until = datetime.fromisoformat(
            str(grant.get("valid_until", "")).replace("Z", "+00:00")
        ).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return False
    return (
        str(grant.get("source_account", "")).casefold().lstrip("@") == account
        and grant.get("source_platform") == "youtube_shorts"
        and "tiktok" in destination_platforms
        and permission["licensor"] == grant.get("licensor")
        and permission["evidence_reference"] == grant.get("evidence_reference")
        and valid_from == datetime.fromisoformat(permission["valid_from"])
        and valid_until == datetime.fromisoformat(permission["valid_until"])
        and permission["territory"] in territories
        and grant.get("derivative_edits_allowed") is True
        and grant.get("commercial_use_allowed") is True
        and grant.get("audio_cleared") is True
        and grant.get("graphics_cleared") is True
        and grant.get("revoked_at") is None
    )


def _seed_rights(permission: dict[str, str]) -> None:
    existing = _run_manage_rights(["list", "--active-only"], quiet=True) or []
    if not isinstance(existing, list):
        raise InitializationError("active rights listing must be a JSON list")
    for account in CANARY_ACCOUNTS:
        if any(
            isinstance(grant, dict)
            and _grant_matches(grant, account=account, permission=permission)
            for grant in existing
        ):
            print(f"[ok] active rights grant already matches {account}; skipped duplicate")
            continue
        _run_manage_rights(
            [
                "add",
                "--source-account",
                account,
                "--source-platform",
                "youtube_shorts",
                "--destination-platform",
                "tiktok",
                "--licensor",
                permission["licensor"],
                "--evidence-reference",
                permission["evidence_reference"],
                "--valid-from",
                permission["valid_from"],
                "--valid-until",
                permission["valid_until"],
                "--territory",
                permission["territory"],
                "--derivative-edits-allowed",
                "--commercial-use-allowed",
                "--audio-cleared",
                "--graphics-cleared",
            ]
        )
        print(f"[ok] seeded active rights grant for {account}")


def _read_env_values(path: Path) -> dict[str, str]:
    """Read simple KEY=value entries without exposing their values to logs."""

    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = ENV_ASSIGNMENT.match(line)
        if match is None:
            continue
        key, raw_value = line.split("=", 1)
        values[key] = raw_value.strip().strip("\"'")
    return values


def _grant_is_publishable(grant: dict[str, Any], *, territory: str) -> bool:
    territories = {str(item).casefold() for item in grant.get("territories") or []}
    normalized_territory = territory.casefold()
    if normalized_territory == "global":
        normalized_territory = "worldwide"
    return (
        grant.get("source_platform") == "youtube_shorts"
        and "tiktok" in (grant.get("destination_platforms") or [])
        and grant.get("revoked_at") is None
        and ("worldwide" in territories or normalized_territory in territories)
        and grant.get("derivative_edits_allowed") is True
        and grant.get("commercial_use_allowed") is True
        and grant.get("audio_cleared") is True
        and grant.get("graphics_cleared") is True
    )


def _verify_live_transition(path: Path) -> None:
    """Require existing operator approvals and active rights before phase two."""

    values = _read_env_values(path)
    approved_accounts = {
        account.strip().casefold().lstrip("@")
        for account in values.get("APPROVED_SOURCE_ACCOUNTS", "").split(",")
        if account.strip()
    }
    missing_accounts = set(CANARY_ACCOUNTS) - approved_accounts
    if missing_accounts:
        raise InitializationError(
            "phase two requires APPROVED_SOURCE_ACCOUNTS for both canary accounts"
        )
    if values.get("SOURCE_RIGHTS_CONFIRMED", "").casefold() != "true":
        raise InitializationError(
            "phase two requires SOURCE_RIGHTS_CONFIRMED=true after rights seeding"
        )
    grants = _run_manage_rights(["list", "--active-only"], quiet=True) or []
    territory = values.get("DESTINATION_TERRITORY", "worldwide")
    covered_accounts = {
        str(grant.get("source_account", "")).casefold().lstrip("@")
        for grant in grants
        if isinstance(grant, dict)
        and _grant_is_publishable(grant, territory=territory)
    }
    if not set(CANARY_ACCOUNTS).issubset(covered_accounts):
        raise InitializationError(
            "phase two requires active, fully-cleared YouTube-to-TikTok grants "
            "for both canary accounts"
        )
    print("[ok] verified existing approvals and active rights for phase two")


def _update_env_file(path: Path, updates: dict[str, str]) -> None:
    """Update keys atomically while preserving unrelated .env content."""

    if path.is_symlink():
        raise InitializationError(".env must not be a symlink")
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = original.splitlines()
    output: list[str] = []
    written: set[str] = set()
    for line in lines:
        match = ENV_ASSIGNMENT.match(line)
        key = match.group(1) if match else None
        if key not in updates:
            output.append(line)
            continue
        if key in written:
            continue
        output.append(f"{key}={updates[key]}")
        written.add(key)
    for key, value in updates.items():
        if key not in written:
            output.append(f"{key}={value}")
    content = "\n".join(output).rstrip() + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        # An interrupt here would otherwise strand a world-readable-by-accident
        # temporary file holding real credentials next to .env.
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise
    try:
        os.replace(temporary_path, path)
        path.chmod(0o600)
    finally:
        temporary_path.unlink(missing_ok=True)
    for key, value in updates.items():
        print(f"[env] set {key}={value}")


def initialize(args: argparse.Namespace) -> None:
    if not args.confirm_rights and not args.enable_live_publisher:
        raise InitializationError(
            "choose at least one phase: --confirm-rights or --enable-live-publisher"
        )

    if args.dry_run:
        if args.confirm_rights:
            _normalized_permission_inputs(args)
            print(f"[dry-run] would seed rights for: {', '.join(CANARY_ACCOUNTS)}")
            print("[dry-run] would set private mocked staging flags")
        if args.enable_live_publisher:
            print("[dry-run] would verify grants and enable the private publisher")
        return

    if args.confirm_rights:
        permission = _normalized_permission_inputs(args)
        _seed_rights(permission)
        _update_env_file(
            ENV_PATH,
            {
                "MOCK_MODE": "true",
                "MOCK_TELEGRAM": "false",
                "MOCK_PUBLISHER": "true",
                "TIKTOK_PUBLISH_ENABLED": "false",
                "TIKTOK_PRIVACY_LEVEL": "SELF_ONLY",
                "ALLOW_PUBLIC_POSTS": "false",
                "APPROVED_SOURCE_ACCOUNTS": ",".join(CANARY_ACCOUNTS),
                "SOURCE_RIGHTS_CONFIRMED": "true",
            },
        )
        print(f"[ok] phase one staging configuration written to {ENV_PATH}")

    if args.enable_live_publisher:
        _verify_live_transition(ENV_PATH)
        _update_env_file(
            ENV_PATH,
            {
                "MOCK_PUBLISHER": "false",
                "TIKTOK_PUBLISH_ENABLED": "true",
                "TIKTOK_PRIVACY_LEVEL": "SELF_ONLY",
                "ALLOW_PUBLIC_POSTS": "false",
            },
        )
        print(f"[ok] phase two private publisher configuration written to {ENV_PATH}")


def main(argv: Sequence[str] | None = None) -> int:
    try:
        initialize(_parse_args(argv))
    except (InitializationError, OSError, subprocess.SubprocessError) as exc:
        print(f"[error] canary initialization stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
