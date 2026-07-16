"""Permission ledger tests for live-publication hard gates."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from models import Platform
from services.rights_ledger import RightsGrant, RightsLedger


def _grant(**updates: object) -> RightsGrant:
    now = datetime.now(timezone.utc)
    values: dict[str, object] = {
        "source_account": "@example_creator_a",
        "source_platform": Platform.YOUTUBE_SHORTS,
        "destination_platforms": frozenset({Platform.TIKTOK}),
        "licensor": "Authorized rights holder",
        "evidence_reference": "contract-v1 stored in password manager",
        "valid_from": now - timedelta(days=1),
        "valid_until": now + timedelta(days=30),
        "territories": frozenset({"worldwide"}),
        "derivative_edits_allowed": True,
        "commercial_use_allowed": True,
        "audio_cleared": True,
        "graphics_cleared": True,
    }
    values.update(updates)
    return RightsGrant(**values)


def test_active_grant_is_normalized_and_found(tmp_path) -> None:
    ledger = RightsLedger(tmp_path / "private" / "rights.sqlite")
    grant = ledger.add(_grant())

    found = ledger.require_active_grant(
        source_account="example_creator_a",
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        destination_territory="Cyprus",
    )

    assert found.grant_id == grant.grant_id
    assert ledger.path.stat().st_mode & 0o777 == 0o600
    assert ledger.path.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "updates",
    [
        {"derivative_edits_allowed": False},
        {"commercial_use_allowed": False},
        {"audio_cleared": False},
        {"graphics_cleared": False},
        {"valid_until": datetime.now(timezone.utc) - timedelta(seconds=1)},
    ],
)
def test_incomplete_or_expired_grant_fails_closed(tmp_path, updates) -> None:
    if "valid_until" in updates:
        updates["valid_from"] = updates["valid_until"] - timedelta(days=1)
    ledger = RightsLedger(tmp_path / "rights.sqlite")
    ledger.add(_grant(**updates))

    with pytest.raises(PermissionError, match="no active permission"):
        ledger.require_active_grant(
            source_account="example_creator_a",
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            destination_territory="cyprus",
        )


def test_revocation_is_auditable_and_blocks_use(tmp_path) -> None:
    ledger = RightsLedger(tmp_path / "rights.sqlite")
    grant = ledger.add(_grant())
    revoked = ledger.revoke(grant.grant_id)

    assert revoked.revoked_at is not None
    assert ledger.list_grants()[0].revoked_at is not None
    with pytest.raises(PermissionError):
        ledger.require_active_grant(
            source_account="example_creator_a",
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            destination_territory="cyprus",
        )


def test_wrong_route_is_not_covered(tmp_path) -> None:
    ledger = RightsLedger(tmp_path / "rights.sqlite")
    ledger.add(_grant())

    assert not ledger.has_any_active_route_grant(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        destination_territory="cyprus",
    )


def test_specific_territory_does_not_cover_another_territory(tmp_path) -> None:
    ledger = RightsLedger(tmp_path / "rights.sqlite")
    ledger.add(_grant(territories=frozenset({"Cyprus"})))

    assert ledger.active_grant_for(
        source_account="example_creator_a",
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        destination_territory=" cyprus ",
    ) is not None
    with pytest.raises(PermissionError, match="destination territory"):
        ledger.require_active_grant(
            source_account="example_creator_a",
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            destination_territory="spain",
        )


def test_destination_territory_must_be_nonempty(tmp_path) -> None:
    ledger = RightsLedger(tmp_path / "rights.sqlite")
    ledger.add(_grant())

    with pytest.raises(ValueError, match="territory must be explicit"):
        ledger.require_active_grant(
            source_account="example_creator_a",
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            destination_territory="  ",
        )


def test_grant_territories_must_be_explicit() -> None:
    values = _grant().model_dump()
    values.pop("territories")

    with pytest.raises(ValueError):
        RightsGrant(**values)


def test_ledger_uses_dedicated_leaf_without_chmodding_configured_parent(tmp_path) -> None:
    configured_parent = tmp_path / "shared-runs"
    configured_parent.mkdir(mode=0o755)
    configured_parent.chmod(0o755)

    ledger = RightsLedger(configured_parent / "rights.sqlite")

    assert configured_parent.stat().st_mode & 0o777 == 0o755
    assert ledger.path.parent != configured_parent
    assert ledger.path.parent.stat().st_mode & 0o777 == 0o700
    assert (ledger.path.parent / ".app-storage").is_file()


def test_symlink_path_is_rejected(tmp_path) -> None:
    target = tmp_path / "target.sqlite"
    target.touch()
    link = tmp_path / "rights.sqlite"
    link.symlink_to(target)

    with pytest.raises(ValueError, match="symlink"):
        RightsLedger(link)


def test_symlinked_sqlite_sidecar_is_rejected_before_connection(tmp_path) -> None:
    ledger = RightsLedger(tmp_path / "rights.sqlite")
    sidecar = ledger.path.with_name(f"{ledger.path.name}-wal")
    sidecar.symlink_to(tmp_path / "outside-wal")

    with pytest.raises(ValueError, match="symlink"):
        ledger.list_grants()
