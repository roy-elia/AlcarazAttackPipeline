"""CLI for managing the private source-permission ledger."""

from __future__ import annotations

import argparse
import json
from datetime import datetime

from config import get_settings
from models import Platform
from services.rights_ledger import RightsGrant, RightsLedger


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manage documented source permissions.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    add = subparsers.add_parser("add", help="Add a permission grant.")
    add.add_argument("--source-account", required=True)
    add.add_argument("--source-platform", required=True, choices=[p.value for p in Platform])
    add.add_argument(
        "--destination-platform",
        required=True,
        action="append",
        choices=[p.value for p in Platform],
    )
    add.add_argument("--licensor", required=True)
    add.add_argument("--evidence-reference", required=True)
    add.add_argument("--valid-from", required=True, help="ISO-8601 timestamp with timezone.")
    add.add_argument("--valid-until", required=True, help="ISO-8601 timestamp with timezone.")
    add.add_argument(
        "--territory",
        required=True,
        action="append",
        help="Covered territory; repeat for multiple values or pass 'worldwide'.",
    )
    add.add_argument("--derivative-edits-allowed", action="store_true")
    add.add_argument("--commercial-use-allowed", action="store_true")
    add.add_argument("--audio-cleared", action="store_true")
    add.add_argument("--graphics-cleared", action="store_true")

    revoke = subparsers.add_parser("revoke", help="Revoke a permission grant.")
    revoke.add_argument("grant_id")

    listing = subparsers.add_parser("list", help="List permission records.")
    listing.add_argument("--active-only", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    ledger = RightsLedger(get_settings().rights_ledger_path)
    if args.command == "add":
        grant = ledger.add(
            RightsGrant(
                source_account=args.source_account,
                source_platform=Platform(args.source_platform),
                destination_platforms=frozenset(
                    Platform(item) for item in args.destination_platform
                ),
                licensor=args.licensor,
                evidence_reference=args.evidence_reference,
                valid_from=datetime.fromisoformat(args.valid_from),
                valid_until=datetime.fromisoformat(args.valid_until),
                territories=frozenset(args.territory),
                derivative_edits_allowed=args.derivative_edits_allowed,
                commercial_use_allowed=args.commercial_use_allowed,
                audio_cleared=args.audio_cleared,
                graphics_cleared=args.graphics_cleared,
            )
        )
        print(json.dumps(grant.model_dump(mode="json"), indent=2))
        return
    if args.command == "revoke":
        grant = ledger.revoke(args.grant_id)
        print(json.dumps(grant.model_dump(mode="json"), indent=2))
        return
    grants = ledger.list_grants(include_revoked=not args.active_only)
    print(json.dumps([grant.model_dump(mode="json") for grant in grants], indent=2))


if __name__ == "__main__":
    main()
