"""Capture competing channels' public metadata and report what outperforms."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Sequence

from config import get_settings
from scheduler import AlreadyRunningError, single_instance_lock
from services.competitor_intelligence import (
    CompetitorIntelligenceService,
    CompetitorIntelligenceStore,
)


DEFAULT_LOCK_PATH = Path("runs/competitor_worker.lock")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Capture competitor metadata and rank what outperforms.",
    )
    parser.add_argument(
        "--channels",
        nargs="*",
        default=None,
        help="Handles to capture; defaults to COMPETITOR_INTELLIGENCE_CHANNELS.",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Rank what is already stored without fetching anything.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=20,
        help="How many ranked patterns to print.",
    )
    parser.add_argument("--lock-path", type=Path, default=DEFAULT_LOCK_PATH)
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.competitor_intelligence_enabled and not args.report_only:
        print(
            "competitor capture is disabled; set COMPETITOR_INTELLIGENCE_ENABLED=true",
            file=sys.stderr,
        )
        return 2

    service = CompetitorIntelligenceService(settings=settings)
    if not args.report_only:
        channels = args.channels if args.channels else None
        if not (channels or settings.competitor_intelligence_channels):
            print(
                "no competitor channels configured; set "
                "COMPETITOR_INTELLIGENCE_CHANNELS or pass --channels",
                file=sys.stderr,
            )
            return 2
        summary = await service.capture(channels=channels)
        print(
            json.dumps(
                {
                    "competitor_capture": {
                        "channels_requested": summary.channels_requested,
                        "channels_captured": summary.channels_captured,
                        "videos_seen": summary.videos_seen,
                        "videos_new": summary.videos_new,
                        "failures": list(summary.failures),
                    }
                },
                sort_keys=True,
            )
        )

    counts = CompetitorIntelligenceStore(settings=settings).channel_counts()
    print(f"\nStored videos by channel: {counts or 'none yet'}")
    ranked = service.rank_patterns(limit=args.top)
    if not ranked:
        # Silence here means too little data, not "nothing works". Say which.
        print(
            "\nNo pattern has enough samples yet. Patterns need "
            "3+ videos, and a channel needs 5+ before its median is worth "
            "normalizing against."
        )
        return 0
    print("\nPatterns by median outperformance against their own channel:")
    for score in ranked:
        print(f"  {score.as_line()}")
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
