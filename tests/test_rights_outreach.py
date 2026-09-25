from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services.rights_outreach import RightsOutreach, RightsOutreachLedger


def test_outreach_workflow_never_creates_a_rights_grant(tmp_path) -> None:
    ledger = RightsOutreachLedger(tmp_path / "rights_outreach.sqlite")
    now = datetime.now(timezone.utc)
    drafted = ledger.add(
        RightsOutreach(
            source_account="@ExampleCreator",
            organization="Example Media",
            contact_email="rights@example.com",
            follow_up_at=now - timedelta(days=1),
        )
    )

    assert ledger.summary(now=now)["follow_ups_due"] == 1
    replied = ledger.update(
        drafted.outreach_id,
        status="replied",
        restrictions="Credit required; no source audio.",
        evidence_reference="NordPass: licensing/example-media/2026-09",
        permission_expires_at=now + timedelta(days=20),
    )

    assert replied.status == "replied"
    closed = ledger.update(drafted.outreach_id, status="closed")
    assert closed.restrictions == "Credit required; no source audio."
    assert closed.evidence_reference == "NordPass: licensing/example-media/2026-09"
    assert ledger.summary(now=now) == {
        "total": 1,
        "counts": {"drafted": 0, "sent": 0, "replied": 0, "closed": 1},
        "follow_ups_due": 0,
        "expiring_30d": 1,
    }
