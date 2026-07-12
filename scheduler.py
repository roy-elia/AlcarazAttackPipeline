"""Budget-aware process scheduler for ``run_pipeline.py``."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import shlex
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterator, Mapping, Sequence

from models import Platform
from services.run_budget import (
    BudgetAmounts,
    BudgetExceeded,
    DailyCeilings,
    RunBudget,
)


PROJECT_DIR = Path(__file__).resolve().parent
PIPELINE_SCRIPT = PROJECT_DIR / "run_pipeline.py"
DEFAULT_PIPELINE_ARGS = ("--accounts", "example_creator_a", "example_creator_b")
EXIT_BUDGET_EXHAUSTED = 75
EXIT_TIMEOUT = 124
# Child (run_pipeline.py) terminal-outcome exit codes, mapped to notifications here.
EXIT_PIPELINE_NO_SUITABLE_VIDEO = 20
EXIT_PIPELINE_ERROR = 21

# (kind, human_message) -> None. Best-effort; must never raise into the scheduler.
NotifyHook = Callable[[str, str], None]
_APP_ENV_PREFIXES = (
    "APIFY_",
    "AUDIT_",
    "LLM_",
    "MIN_",
    "MOCK_",
    "OLLAMA_",
    "OPENAI_",
    "PREFERRED_",
    "PREFLIGHT_",
    "PUBLISH_",
    "REJECT_",
    "REMOTION_",
    "RENDER_",
    "REQUEST_",
    "RUN_BUDGET_",
    "SCRAPER_",
    "SOURCE_",
    "TELEGRAM_",
    "TIKTOK_",
    "YOUTUBE_",
    "YTDLP_",
)
_BASE_ENV_KEYS = {
    "HOME",
    "LANG",
    "LANGGRAPH_STRICT_MSGPACK",
    "LC_ALL",
    "LC_CTYPE",
    "NO_PROXY",
    "PATH",
    "SSL_CERT_DIR",
    "SSL_CERT_FILE",
    "TZ",
    "USER",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
}
_APP_ENV_KEYS = {"ENVIRONMENT", "PUBLISHER_MAX_VIDEO_BYTES"}
_FORBIDDEN_PIPELINE_FLAGS = {
    "--approve",
    "--approved",
    "--auto-approve",
    "--resume",
    "--resume-approved",
}


class AlreadyRunningError(RuntimeError):
    """Raised when another scheduler owns the process lock."""


@dataclass(frozen=True)
class SchedulerConfig:
    once: bool
    dry_run: bool
    interval_seconds: float
    jitter_seconds: float
    timeout_seconds: float
    terminate_grace_seconds: float
    lock_path: Path
    pipeline_args: tuple[str, ...]
    reservation: BudgetAmounts
    runs_per_day: int = 1
    max_posts_per_destination: int = 2
    post_destination: Platform = Platform.TIKTOK
    budget_db_path: Path = PROJECT_DIR / "runs" / "run_budget.sqlite"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run the pipeline on a budgeted interval. Pipeline arguments follow --, "
            "for example: scheduler.py --once -- --accounts example_creator_a"
        )
    )
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print one cycle without reserving budget or starting a child.",
    )
    parser.add_argument("--interval", type=float, default=3600, metavar="SECONDS")
    parser.add_argument("--jitter", type=float, default=300, metavar="SECONDS")
    parser.add_argument("--timeout", type=float, default=1800, metavar="SECONDS")
    parser.add_argument(
        "--terminate-grace", type=float, default=10, metavar="SECONDS"
    )
    parser.add_argument(
        "--lock-path", type=Path, default=Path("runs/scheduler.lock")
    )
    parser.add_argument(
        "--budget-db", type=Path, default=Path("runs/run_budget.sqlite")
    )
    parser.add_argument(
        "--max-daily-scraper-usd",
        type=Decimal,
        default=Decimal(os.environ.get("RUN_BUDGET_MAX_DAILY_SCRAPER_USD", "1.00")),
    )
    parser.add_argument(
        "--max-daily-scraper-runs",
        type=int,
        default=int(os.environ.get("RUN_BUDGET_MAX_DAILY_SCRAPER_RUNS", "20")),
    )
    parser.add_argument(
        "--max-daily-renders",
        type=int,
        default=int(os.environ.get("RUN_BUDGET_MAX_DAILY_RENDERS", "10")),
    )
    parser.add_argument(
        "--max-daily-publish-attempts",
        type=int,
        default=int(os.environ.get("RUN_BUDGET_MAX_DAILY_PUBLISH_ATTEMPTS", "10")),
    )
    parser.add_argument(
        "--reserve-scraper-usd",
        type=Decimal,
        default=Decimal(os.environ.get("APIFY_MAX_TOTAL_CHARGE_USD", "0.05")),
    )
    parser.add_argument("--reserve-scraper-runs", type=int, default=1)
    parser.add_argument("--reserve-renders", type=int, default=1)
    parser.add_argument(
        "--reserve-publish-attempts",
        type=int,
        default=0,
        help="Defaults to zero because this scheduler never resumes approval interrupts.",
    )
    parser.add_argument(
        "--runs-per-day",
        type=int,
        choices=(1, 2),
        default=int(os.environ.get("SCHEDULER_RUNS_PER_DAY", "1")),
        help="Discovery cycles to run per UTC day (once or twice daily).",
    )
    parser.add_argument(
        "--max-posts-per-destination",
        type=int,
        default=int(os.environ.get("RUN_BUDGET_MAX_DAILY_POSTS_PER_DESTINATION", "2")),
        help="Skip paid discovery once the destination already hit this many posts today (0 disables).",
    )
    parser.add_argument(
        "--post-destination",
        default=os.environ.get("SCHEDULER_POST_DESTINATION", Platform.TIKTOK.value),
        choices=[platform.value for platform in Platform],
        help="Destination platform whose daily post cap gates discovery.",
    )
    parser.add_argument("pipeline_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    _validate_numeric_args(parser, args)
    args.pipeline_args = _normalize_pipeline_args(args.pipeline_args)
    return args


def sanitized_environment(
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build an allowlisted child environment without interpreter injection hooks."""

    source = source or os.environ
    environment = {
        key: value
        for key, value in source.items()
        if key in _BASE_ENV_KEYS
        or key in _APP_ENV_KEYS
        or key.startswith(_APP_ENV_PREFIXES)
    }
    environment["PATH"] = _sanitized_path(source.get("PATH", os.defpath))
    environment["LANGGRAPH_STRICT_MSGPACK"] = "true"
    environment["RUN_BUDGET_PARENT_RESERVED"] = "1"
    return environment


def pipeline_command(pipeline_args: Sequence[str]) -> list[str]:
    """Return the fixed, shell-free pipeline command."""

    normalized = _normalize_pipeline_args(pipeline_args)
    return [sys.executable, str(PIPELINE_SCRIPT), *normalized]


def run_subprocess(
    command: Sequence[str],
    *,
    timeout_seconds: float,
    terminate_grace_seconds: float,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Run one isolated child and clean up its process group on timeout or interrupt."""

    process = subprocess.Popen(
        list(command),
        cwd=PROJECT_DIR,
        env=dict(sanitized_environment() if environment is None else environment),
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        shell=False,
    )
    try:
        return process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _stop_process_group(process, terminate_grace_seconds)
        return EXIT_TIMEOUT
    except KeyboardInterrupt:
        _stop_process_group(process, terminate_grace_seconds)
        raise


def run_cycle(config: SchedulerConfig, budget: RunBudget) -> int:
    """Reserve one attempt and launch the existing graph runner."""

    command = pipeline_command(config.pipeline_args)
    if config.dry_run:
        budget.check(config.reservation)
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "command": shlex.join(command),
                    "reservation": config.reservation.as_dict(),
                },
                sort_keys=True,
            )
        )
        return 0

    reservation = budget.reserve(config.reservation)
    try:
        process = subprocess.Popen(
            command,
            cwd=PROJECT_DIR,
            env=sanitized_environment(),
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            shell=False,
        )
    except Exception:
        budget.release(reservation.reservation_id)
        raise

    # Starting the graph can incur scraper cost even if a later stage fails, so the
    # conservative accounting point is successful child creation rather than exit 0.
    try:
        budget.commit(reservation.reservation_id)
    except Exception:
        _stop_process_group(process, config.terminate_grace_seconds)
        raise
    try:
        return process.wait(timeout=config.timeout_seconds)
    except subprocess.TimeoutExpired:
        _stop_process_group(process, config.terminate_grace_seconds)
        return EXIT_TIMEOUT
    except KeyboardInterrupt:
        _stop_process_group(process, config.terminate_grace_seconds)
        raise


@dataclass(frozen=True)
class CycleDecision:
    """Outcome of the free local pre-gate that runs before any paid cycle."""

    should_run: bool
    reason: str          # ok | cadence_met | frequency_capped | budget_exhausted
    alert: bool          # whether this warrants a Telegram operational alert
    message: str
    exit_code: int


def evaluate_cycle(
    config: SchedulerConfig,
    budget: RunBudget,
    *,
    posts_today: Callable[[Platform, datetime], int],
    now: datetime,
) -> CycleDecision:
    """Decide, using only free local state, whether a paid discovery cycle may run."""

    day = now.astimezone(timezone.utc).date()
    snapshot = budget.usage(day)

    per_run_scrapes = config.reservation.scraper_runs
    if per_run_scrapes > 0:
        if snapshot.allocated.scraper_runs >= config.runs_per_day * per_run_scrapes:
            return CycleDecision(
                False,
                "cadence_met",
                False,
                f"Discovery already ran {config.runs_per_day} time(s) today; "
                "skipping to hold the daily cadence.",
                0,
            )

    if config.max_posts_per_destination > 0:
        since = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        posted = posts_today(config.post_destination, since)
        if posted >= config.max_posts_per_destination:
            return CycleDecision(
                False,
                "frequency_capped",
                False,
                f"{config.post_destination.value} already reached {posted} post(s) "
                "today; skipping paid discovery.",
                0,
            )

    try:
        budget.check(config.reservation, day=day)
    except BudgetExceeded as exc:
        return CycleDecision(
            False,
            "budget_exhausted",
            True,
            f"Daily budget ceiling blocks discovery: {exc}",
            EXIT_BUDGET_EXHAUSTED,
        )

    return CycleDecision(True, "ok", False, "Discovery cycle authorized.", 0)


def run_scheduled_cycle(
    config: SchedulerConfig,
    budget: RunBudget,
    *,
    notify: NotifyHook,
    posts_today: Callable[[Platform, datetime], int],
    now: datetime,
    run: Callable[[SchedulerConfig, RunBudget], int] = run_cycle,
) -> int:
    """Gate, run (or skip), and notify for exactly one cycle. Pure of timers/locks."""

    if config.dry_run:
        try:
            return run(config, budget)
        except BudgetExceeded as exc:
            # Preserve the pre-refactor dry-run contract: report + return 75,
            # do NOT page (dry-run is a validation mode).
            print(str(exc), file=sys.stderr)
            return EXIT_BUDGET_EXHAUSTED

    decision = evaluate_cycle(config, budget, posts_today=posts_today, now=now)
    if not decision.should_run:
        print(
            json.dumps(
                {"cycle_skipped": decision.reason, "message": decision.message},
                sort_keys=True,
            )
        )
        if decision.alert:
            _emit_notification(notify, decision.reason, decision.message)
        return decision.exit_code

    try:
        return_code = run(config, budget)
    except BudgetExceeded as exc:
        _emit_notification(
            notify, "budget_exhausted", f"Daily budget ceiling blocks discovery: {exc}"
        )
        return EXIT_BUDGET_EXHAUSTED

    _notify_child_outcome(notify, return_code)
    return return_code


def _notify_child_outcome(notify: NotifyHook, return_code: int) -> None:
    if return_code == 0:
        return
    if return_code == EXIT_PIPELINE_NO_SUITABLE_VIDEO:
        _emit_notification(
            notify,
            "no_suitable_video",
            "Discovery finished but found no source video that passed the quality "
            "and rights gates.",
        )
        return
    if return_code == EXIT_TIMEOUT:
        _emit_notification(
            notify, "error", "The discovery run exceeded its timeout and was terminated."
        )
        return
    _emit_notification(
        notify, "error", f"The discovery run failed with exit code {return_code}."
    )


def _emit_notification(notify: NotifyHook, kind: str, message: str) -> None:
    try:
        notify(kind, message)
    except Exception as exc:  # noqa: BLE001 - alerts must never crash the scheduler
        print(
            f"scheduler notification failed: {exc.__class__.__name__}", file=sys.stderr
        )


def default_notifier(settings: object | None = None) -> NotifyHook:
    """Build the production Telegram notifier (mock-aware, best-effort)."""

    from services.telegram import default_scheduler_notifier

    return default_scheduler_notifier(settings)


def default_posts_counter() -> Callable[[Platform, datetime], int]:
    """Count today's successful posts per destination from the shared publish ledger."""

    from services.publish_ledger import PublishLedger

    ledger = PublishLedger(runs_dir=PROJECT_DIR / "runs")

    def counter(destination: Platform, since: datetime) -> int:
        return ledger.successful_publish_count(
            destination_platform=destination, since=since
        )

    return counter


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    ceilings = DailyCeilings(
        scraper_usd=args.max_daily_scraper_usd,
        scraper_runs=args.max_daily_scraper_runs,
        renders=args.max_daily_renders,
        publish_attempts=args.max_daily_publish_attempts,
    )
    reservation = BudgetAmounts(
        scraper_usd=args.reserve_scraper_usd,
        scraper_runs=args.reserve_scraper_runs,
        renders=args.reserve_renders,
        publish_attempts=args.reserve_publish_attempts,
    )
    budget_db_path = _project_path(args.budget_db)
    config = SchedulerConfig(
        once=args.once,
        dry_run=args.dry_run,
        interval_seconds=args.interval,
        jitter_seconds=args.jitter,
        timeout_seconds=args.timeout,
        terminate_grace_seconds=args.terminate_grace,
        lock_path=_project_path(args.lock_path),
        pipeline_args=tuple(args.pipeline_args),
        reservation=reservation,
        runs_per_day=args.runs_per_day,
        max_posts_per_destination=args.max_posts_per_destination,
        post_destination=Platform(args.post_destination),
        budget_db_path=budget_db_path,
    )
    # Share one ledger with the in-graph paid-call gate (findings track), which
    # reads settings.run_budget_path / env RUN_BUDGET_PATH.
    os.environ["RUN_BUDGET_PATH"] = str(budget_db_path)

    from config import get_settings

    clock = lambda: datetime.now(timezone.utc)  # noqa: E731
    budget = RunBudget(budget_db_path, ceilings, clock=clock)
    settings = get_settings()
    notify = default_notifier(settings)
    posts_today = default_posts_counter()

    try:
        with single_instance_lock(config.lock_path):
            while True:
                return_code = run_scheduled_cycle(
                    config,
                    budget,
                    notify=notify,
                    posts_today=posts_today,
                    now=clock(),
                )
                if config.once or config.dry_run:
                    return return_code
                delay = max(
                    min(1.0, config.interval_seconds),
                    config.interval_seconds
                    + random.uniform(-config.jitter_seconds, config.jitter_seconds),
                )
                print(
                    json.dumps(
                        {"pipeline_exit_code": return_code, "next_run_seconds": delay},
                        sort_keys=True,
                    )
                )
                time.sleep(delay)
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        return 73


@contextmanager
def single_instance_lock(path: Path) -> Iterator[None]:
    """Hold a non-blocking advisory lock for the scheduler lifetime."""

    expanded = path.expanduser()
    if expanded.is_symlink() or expanded.parent.is_symlink():
        raise ValueError("scheduler lock path must not use a symlink")
    parent = expanded.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)
    lock_path = parent / expanded.name
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(lock_path, flags, 0o600)
    os.fchmod(fd, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AlreadyRunningError(
                f"another scheduler instance holds {lock_path}"
            ) from exc
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _normalize_pipeline_args(arguments: Sequence[str]) -> list[str]:
    normalized = list(arguments)
    if normalized[:1] == ["--"]:
        normalized = normalized[1:]
    if not normalized:
        normalized = list(DEFAULT_PIPELINE_ARGS)
    for argument in normalized:
        flag = argument.split("=", 1)[0]
        if flag in _FORBIDDEN_PIPELINE_FLAGS:
            raise ValueError(
                f"scheduler cannot pass approval or resume option {flag!r}; "
                "use approval_worker.py for reviewed resumes"
            )
    return normalized


def _validate_numeric_args(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    if args.interval <= 0:
        parser.error("--interval must be positive")
    if args.jitter < 0:
        parser.error("--jitter must be non-negative")
    if args.timeout <= 0 or args.terminate_grace <= 0:
        parser.error("--timeout and --terminate-grace must be positive")
    count_names = (
        "max_daily_scraper_runs",
        "max_daily_renders",
        "max_daily_publish_attempts",
        "reserve_scraper_runs",
        "reserve_renders",
        "reserve_publish_attempts",
    )
    if any(getattr(args, name) < 0 for name in count_names):
        parser.error("daily ceilings and reservations must be non-negative")
    if args.max_daily_scraper_usd < 0 or args.reserve_scraper_usd < 0:
        parser.error("scraper USD ceilings and reservations must be non-negative")
    if args.max_posts_per_destination < 0:
        parser.error("--max-posts-per-destination must be non-negative")


def _sanitized_path(value: str) -> str:
    entries: list[str] = []
    for entry in value.split(os.pathsep):
        candidate = Path(entry)
        if entry and candidate.is_absolute() and candidate.is_dir():
            resolved = str(candidate.resolve())
            if resolved not in entries:
                entries.append(resolved)
    return os.pathsep.join(entries) or os.defpath


def _project_path(path: Path) -> Path:
    return path if path.is_absolute() else PROJECT_DIR / path


def _stop_process_group(
    process: subprocess.Popen[bytes], terminate_grace_seconds: float
) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=terminate_grace_seconds)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
