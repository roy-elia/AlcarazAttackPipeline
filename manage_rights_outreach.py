"""Manage licensing outreach; never writes publication rights grants."""

from __future__ import annotations

import argparse
import json
from datetime import datetime

from config import get_settings
from services.rights_outreach import RightsOutreach, RightsOutreachLedger


def _timestamp(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("--source-account", required=True)
    add.add_argument("--organization", required=True)
    add.add_argument("--contact-email", required=True)
    add.add_argument("--follow-up-at")
    update = commands.add_parser("update")
    update.add_argument("outreach_id")
    update.add_argument("--status", required=True, choices=("drafted", "sent", "replied", "closed"))
    update.add_argument("--restrictions")
    update.add_argument("--evidence-reference")
    update.add_argument("--follow-up-at")
    update.add_argument("--permission-expires-at")
    commands.add_parser("list")
    commands.add_parser("summary")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ledger = RightsOutreachLedger(get_settings().rights_outreach_ledger_path)
    if args.command == "add":
        result: object = ledger.add(
            RightsOutreach(
                source_account=args.source_account,
                organization=args.organization,
                contact_email=args.contact_email,
                follow_up_at=_timestamp(args.follow_up_at),
            )
        ).model_dump(mode="json")
    elif args.command == "update":
        result = ledger.update(
            args.outreach_id,
            status=args.status,
            restrictions=args.restrictions,
            evidence_reference=args.evidence_reference,
            follow_up_at=_timestamp(args.follow_up_at),
            permission_expires_at=_timestamp(args.permission_expires_at),
        ).model_dump(mode="json")
    elif args.command == "list":
        result = [item.model_dump(mode="json") for item in ledger.list()]
    else:
        result = ledger.summary()
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
