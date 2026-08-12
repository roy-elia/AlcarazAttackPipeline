"""Render the weekly digest, and send it to Telegram only when asked."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Sequence

from config import get_settings
from scheduler import AlreadyRunningError, single_instance_lock
from services.telegram import send_operational_alert
from services.weekly_digest import build_digest


DEFAULT_LOCK_PATH = Path("runs/digest_worker.lock")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render the weekly performance and niche digest.",
    )
    parser.add_argument(
        "--send",
        action="store_true",
        help="Also send the digest to the configured Telegram chat.",
    )
    parser.add_argument("--lock-path", type=Path, default=DEFAULT_LOCK_PATH)
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    report = build_digest(settings)
    message = report.as_message()
    print(message)
    if not args.send:
        # Printing is the default because a digest is a message to a human, and
        # sending one is not something to do as a side effect of rendering it.
        print("\n(not sent; pass --send to deliver to Telegram)", file=sys.stderr)
        return 0
    await send_operational_alert(message, settings=settings)
    print("\n(sent)", file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        with single_instance_lock(args.lock_path):
            return asyncio.run(run(args))
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        return 73


if __name__ == "__main__":
    raise SystemExit(main())
