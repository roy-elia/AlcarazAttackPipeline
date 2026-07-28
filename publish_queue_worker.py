"""Publish one approved candidate during the configured audience window."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence
from zoneinfo import ZoneInfo

from config import get_settings
from models import Platform
from scheduler import _time_is_within_window, run_subprocess
from services.candidate_queue import CandidateQueue
from services.publish_ledger import PublishLedger


PROJECT_DIR = Path(__file__).resolve().parent
APPROVAL_WORKER = PROJECT_DIR / "approval_worker.py"
EXIT_WORKER_FAILURE = 21


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Resume one approved candidate inside the publication window."
    )
    parser.add_argument(
        "--destination",
        required=True,
        choices=(Platform.YOUTUBE_SHORTS.value, Platform.TIKTOK.value),
    )
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--timeout", type=float, default=1_200.0)
    parser.add_argument("--terminate-grace", type=float, default=10.0)
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    now: datetime | None = None,
    runner: Callable[[Sequence[str], float, float], int] = run_subprocess,
) -> int:
    args = parse_args(argv)
    settings = get_settings()
    if not settings.candidate_queue_enabled:
        print(json.dumps({"queue_dispatch": "disabled"}, sort_keys=True))
        return 0

    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        raise ValueError("queue worker clock must be timezone-aware")
    posting_timezone = settings.scheduler_timezone_at(instant)
    local_now = instant.astimezone(ZoneInfo(posting_timezone))
    if not _time_is_within_window(
        local_now.time(),
        start=settings.scheduler_posting_window_start,
        end=settings.scheduler_posting_window_end,
    ):
        print(
            json.dumps(
                {
                    "queue_dispatch": "posting_window_closed",
                    "local_time": local_now.strftime("%H:%M"),
                    "timezone": posting_timezone,
                },
                sort_keys=True,
            )
        )
        return 0

    destination = Platform(args.destination)
    runs_dir = args.runs_dir.expanduser().resolve()
    since = datetime.combine(
        local_now.date(),
        datetime.min.time(),
        tzinfo=local_now.tzinfo,
    ).astimezone(timezone.utc)
    ledger = PublishLedger(settings, runs_dir=runs_dir)
    if ledger.successful_publish_count(
        destination_platform=destination,
        since=since,
    ) >= 1:
        print(
            json.dumps(
                {
                    "queue_dispatch": "daily_goal_complete",
                    "destination": destination.value,
                },
                sort_keys=True,
            )
        )
        return 0

    queue = CandidateQueue(settings, runs_dir=runs_dir)
    queue.prune_expired(now=instant)
    candidate = queue.claim_next(
        destination,
        now=instant,
        lease_seconds=min(max(int(args.timeout + 60), 60), 14_400),
    )
    if candidate is None:
        print(
            json.dumps(
                {
                    "queue_dispatch": "empty",
                    "destination": destination.value,
                },
                sort_keys=True,
            )
        )
        return 0

    command = (
        sys.executable,
        str(APPROVAL_WORKER),
        "--thread-id",
        candidate.thread_id,
        "--checkpoint-db",
        str(candidate.checkpoint_db),
        "--runs-dir",
        str(candidate.runs_dir),
        "--resume-queued",
    )
    result = runner(
        command,
        args.timeout,
        args.terminate_grace,
    )
    if result != 0:
        current = queue.get_for_thread(candidate.thread_id)
        if current is not None and current.state == "publishing":
            queue.mark_failed(candidate.candidate_id, f"worker_exit_{result}")
        print(
            json.dumps(
                {
                    "queue_dispatch": "failed",
                    "candidate_id": candidate.candidate_id,
                    "destination": destination.value,
                    "exit_code": result,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return EXIT_WORKER_FAILURE

    print(
        json.dumps(
            {
                "queue_dispatch": "completed",
                "candidate_id": candidate.candidate_id,
                "destination": destination.value,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
