"""Show, release, or claim the one machine allowed to publish from this state.

Cutover order: stop the old host's supervisor, ``release`` there, take the
encrypted backup, restore it on the new host, then ``claim`` on the new host.
"""

from __future__ import annotations

import argparse
import json

from config import get_settings
from services.publisher_host import (
    PublisherHostError,
    claim,
    current_host_id,
    read_record,
    release,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "release", "claim"))
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "claim even though another machine actively owns the record; only "
            "after confirming that machine's supervisor is stopped"
        ),
    )
    args = parser.parse_args(argv)
    if args.force and args.command != "claim":
        parser.error("--force only applies to claim")
    path = get_settings().publisher_host_record_path
    try:
        if args.command == "release":
            record = release(path)
        elif args.command == "claim":
            record = claim(path, force=args.force)
        else:
            record = read_record(path)
        host_id = current_host_id()
    except (OSError, PublisherHostError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True))
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "status": record.status,
                "recorded_hostname": record.hostname,
                "recorded_at": record.recorded_at.isoformat(),
                "this_machine_publishes": (
                    record.status == "active" and record.host_id == host_id
                ),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
