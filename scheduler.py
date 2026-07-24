"""Budget-aware process scheduler for ``run_pipeline.py``."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import shlex
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, time as datetime_time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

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
_DIRECT_LIVE_ENV_KEYS = {
    "TIKTOK_CLIENT_KEY",
    "TIKTOK_CLIENT_SECRET",
    "TIKTOK_OPEN_ID",
    "TIKTOK_REFRESH_EXPIRES_AT",
    "TIKTOK_REFRESH_EXPIRES_IN",
    "TIKTOK_REFRESH_TOKEN",
    "TIKTOK_SCOPES",
    "TIKTOK_TOKEN_EXPIRES_AT",
    "TIKTOK_TOKEN_EXPIRES_IN",
    "TIKTOK_TOKEN_TYPE",
    "TIKTOK_TOKEN_URL",
    "YOUTUBE_CLIENT_ID",
    "YOUTUBE_CLIENT_SECRET",
    "YOUTUBE_REFRESH_TOKEN",
    "YOUTUBE_SCOPES",
    "YOUTUBE_TOKEN_EXPIRES_AT",
    "YOUTUBE_TOKEN_EXPIRES_IN",
    "YOUTUBE_TOKEN_TYPE",
    "YOUTUBE_TOKEN_URL",
}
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
    runs_dir: Path = PROJECT_DIR / "runs"
    posting_window_enabled: bool = False
    posting_timezone: str = "UTC"
    posting_window_start: datetime_time = datetime_time(hour=17)
    posting_window_end: datetime_time = datetime_time(hour=20)
    retry_until_post: bool = False


@dataclass(frozen=True)
class PipelineInvocation:
    """Normalized child arguments that affect scheduling and budget gates."""

    pipeline_args: tuple[str, ...]
    discovery_targets: tuple[str, ...]
    source: Platform
    destination: Platform
    runs_dir: Path
    budget_db_path: Path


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
        "--budget-db",
        type=Path,
        default=None,
        help="Optional assertion; must match CHILD --runs-dir/run_budget.sqlite.",
    )
    parser.add_argument(
        "--max-daily-scraper-usd",
        type=Decimal,
        default=None,
    )
    parser.add_argument(
        "--max-daily-scraper-runs",
        type=int,
        default=None,
    )
    parser.add_argument(
        "--max-daily-renders",
        type=int,
        default=None,
    )
    parser.add_argument(
        "--max-daily-publish-attempts",
        type=int,
        default=None,
    )
    parser.add_argument(
        "--reserve-scraper-usd",
        type=Decimal,
        default=None,
    )
    parser.add_argument("--reserve-scraper-runs", type=int, default=None)
    parser.add_argument("--reserve-renders", type=int, default=None)
    parser.add_argument(
        "--reserve-publish-attempts",
        type=int,
        default=None,
        help="Optional assertion; discovery always reserves zero publish attempts.",
    )
    parser.add_argument(
        "--runs-per-day",
        type=int,
        choices=(1, 2),
        default=None,
        help="Discovery cycles to run per UTC day (once or twice daily).",
    )
    parser.add_argument(
        "--max-posts-per-destination",
        type=int,
        default=None,
        help="Skip paid discovery once the destination already hit this many posts today (0 disables).",
    )
    parser.add_argument(
        "--post-destination",
        default=None,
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

    source = os.environ if source is None else source
    application_keys = _application_environment_keys()
    environment = {
        key: value
        for key, value in source.items()
        if key in _BASE_ENV_KEYS or key.upper() in application_keys
    }
    environment["PATH"] = _sanitized_path(source.get("PATH", os.defpath))
    environment["LANGGRAPH_STRICT_MSGPACK"] = "true"
    return environment


def pipeline_command(pipeline_args: Sequence[str]) -> list[str]:
    """Return the fixed, shell-free pipeline command."""

    normalized = _normalize_pipeline_args(pipeline_args)
    return [sys.executable, str(PIPELINE_SCRIPT), *normalized]


def sleep_resistant_command(
    command: Sequence[str],
    *,
    platform: str | None = None,
    caffeinate_path: Path = Path("/usr/bin/caffeinate"),
) -> list[str]:
    """Prevent idle macOS sleep only while one paid pipeline child is active."""

    target_platform = sys.platform if platform is None else platform
    normalized = list(command)
    if (
        target_platform == "darwin"
        and caffeinate_path.is_file()
        and os.access(caffeinate_path, os.X_OK)
    ):
        return [str(caffeinate_path), "-i", *normalized]
    return normalized


def run_subprocess(
    command: Sequence[str],
    *,
    timeout_seconds: float,
    terminate_grace_seconds: float,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Run one isolated child and clean up its process group on timeout or interrupt."""

    process = subprocess.Popen(
        sleep_resistant_command(command),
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
    """Launch the graph runner; the child authoritatively owns budget accounting."""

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

    try:
        process = subprocess.Popen(
            sleep_resistant_command(command),
            cwd=PROJECT_DIR,
            env=sanitized_environment(),
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            shell=False,
        )
    except Exception:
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
    # ok | posting_window_closed | cadence_met | frequency_capped | budget_exhausted
    reason: str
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

    if config.posting_window_enabled:
        local_now = now.astimezone(ZoneInfo(config.posting_timezone))
        if not _time_is_within_window(
            local_now.time(),
            start=config.posting_window_start,
            end=config.posting_window_end,
        ):
            return CycleDecision(
                False,
                "posting_window_closed",
                False,
                "Audience-activity window is closed: "
                f"{local_now.strftime('%H:%M')} {config.posting_timezone}; "
                "scheduled window is "
                f"{config.posting_window_start.strftime('%H:%M')}-"
                f"{config.posting_window_end.strftime('%H:%M')}.",
                0,
            )

    day = now.astimezone(timezone.utc).date()
    snapshot = budget.usage(day)

    per_run_scrapes = config.reservation.scraper_runs
    if per_run_scrapes > 0 and not config.retry_until_post:
        if snapshot.allocated.scraper_runs >= config.runs_per_day * per_run_scrapes:
            return CycleDecision(
                False,
                "cadence_met",
                False,
                f"Discovery already ran {config.runs_per_day} time(s) today; "
                "skipping to hold the daily cadence.",
                0,
            )
        if config.runs_per_day > 1 and _scraper_runs_in_current_slot(
            budget, now=now, runs_per_day=config.runs_per_day
        ) >= per_run_scrapes:
            return CycleDecision(
                False,
                "cadence_met",
                False,
                "Discovery already ran in the current UTC cadence slot; "
                "waiting for the next slot.",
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


def _time_is_within_window(
    value: datetime_time,
    *,
    start: datetime_time,
    end: datetime_time,
) -> bool:
    """Return whether a local wall-clock time is inside a bounded daily window."""

    if start < end:
        return start <= value < end
    if start > end:
        return value >= start or value < end
    return False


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
    if return_code == EXIT_BUDGET_EXHAUSTED:
        _emit_notification(
            notify,
            "budget_exhausted",
            "The child rejected discovery because the daily budget was exhausted.",
        )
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


def default_posts_counter(
    runs_dir: Path = PROJECT_DIR / "runs",
) -> Callable[[Platform, datetime], int]:
    """Count today's successful posts per destination from the shared publish ledger."""

    from services.publish_ledger import PublishLedger

    ledger = PublishLedger(runs_dir=runs_dir)

    def counter(destination: Platform, since: datetime) -> int:
        return ledger.successful_publish_count(
            destination_platform=destination, since=since
        )

    return counter


def resolve_pipeline_invocation(pipeline_args: Sequence[str]) -> PipelineInvocation:
    """Parse the real child CLI once so every scheduler gate uses its semantics."""

    from run_pipeline import (
        _resolve_discovery_targets,
        _resolve_platforms,
        parse_args as parse_pipeline_args,
    )

    normalized = tuple(_normalize_pipeline_args(pipeline_args))
    child_args = parse_pipeline_args(normalized)
    source, destination = _resolve_platforms(child_args)
    _, targets = _resolve_discovery_targets(child_args, source_platform=source)
    runs_dir = _project_path(Path(child_args.runs_dir)).resolve()
    return PipelineInvocation(
        pipeline_args=normalized,
        discovery_targets=tuple(targets),
        source=source,
        destination=destination,
        runs_dir=runs_dir,
        budget_db_path=runs_dir / "run_budget.sqlite",
    )


def _validate_derived_configuration(
    args: argparse.Namespace,
    *,
    invocation: PipelineInvocation,
    ceilings: DailyCeilings,
    reservation: BudgetAmounts,
) -> None:
    if args.budget_db is not None:
        asserted_path = _project_path(args.budget_db).resolve()
        if asserted_path != invocation.budget_db_path:
            raise ValueError(
                "--budget-db contradicts the child --runs-dir; expected "
                f"{invocation.budget_db_path}"
            )
    if (
        args.post_destination is not None
        and Platform(args.post_destination) != invocation.destination
    ):
        raise ValueError(
            "--post-destination contradicts the child route/destination; expected "
            f"{invocation.destination.value}"
        )

    assertions = {
        "--max-daily-scraper-usd": (
            args.max_daily_scraper_usd,
            ceilings.scraper_usd,
        ),
        "--max-daily-scraper-runs": (
            args.max_daily_scraper_runs,
            ceilings.scraper_runs,
        ),
        "--max-daily-renders": (args.max_daily_renders, ceilings.renders),
        "--max-daily-publish-attempts": (
            args.max_daily_publish_attempts,
            ceilings.publish_attempts,
        ),
        "--reserve-scraper-usd": (
            args.reserve_scraper_usd,
            reservation.scraper_usd,
        ),
        "--reserve-scraper-runs": (
            args.reserve_scraper_runs,
            reservation.scraper_runs,
        ),
        "--reserve-renders": (args.reserve_renders, reservation.renders),
        "--reserve-publish-attempts": (
            args.reserve_publish_attempts,
            reservation.publish_attempts,
        ),
    }
    for option, (asserted, derived) in assertions.items():
        if asserted is not None and asserted != derived:
            raise ValueError(
                f"{option}={asserted} contradicts the child-derived value {derived}"
            )


def _derive_budget_configuration(
    settings: Any,
    discovery_targets: Sequence[str],
    *,
    source_platform: Platform,
) -> tuple[DailyCeilings, BudgetAmounts]:
    from run_pipeline import _required_budget_amounts

    ceilings = DailyCeilings(
        scraper_usd=settings.run_budget_max_daily_scraper_usd,
        scraper_runs=settings.run_budget_max_daily_scraper_runs,
        renders=settings.run_budget_max_daily_renders,
        publish_attempts=settings.run_budget_max_daily_publish_attempts,
    )
    reservation = (
        _required_budget_amounts(
            settings,
            list(discovery_targets),
            source_platform=source_platform,
        )
        if settings.run_budget_enabled and not settings.use_mock_scraper
        else BudgetAmounts()
    )
    return ceilings, reservation


def _youtube_daily_post_goal_enabled(
    settings: Any,
    invocation: PipelineInvocation,
) -> bool:
    """Enable outcome-based retries only for a credential-free YouTube route."""

    enabled = bool(
        settings.scheduler_youtube_daily_post_goal_enabled
        and invocation.destination == Platform.YOUTUBE_SHORTS
    )
    if enabled and (
        settings.youtube_privacy_status != "public"
        or not settings.allow_public_posts
    ):
        raise ValueError(
            "the YouTube daily post goal requires YOUTUBE_PRIVACY_STATUS=public "
            "and ALLOW_PUBLIC_POSTS=true"
        )
    if enabled and settings.discovery_may_use_paid_provider(invocation.source):
        raise ValueError(
            "the YouTube daily post goal requires local discovery with paid "
            "fallback disabled"
        )
    return enabled


def _set_child_artifact_environment(runs_dir: Path) -> None:
    os.environ.update(
        {
            "AUDIT_RUNS_DIR": str(runs_dir),
            "PUBLISH_LEDGER_PATH": str(runs_dir / "publish_ledger.sqlite"),
            "RIGHTS_LEDGER_PATH": str(runs_dir / "rights_ledger.sqlite"),
            "QUALITY_BENCHMARK_PATH": str(runs_dir / "quality_reviews.sqlite"),
            "REVIEWER_FEEDBACK_PATH": str(runs_dir / "reviewer_feedback.sqlite"),
            "RUN_BUDGET_PATH": str(runs_dir / "run_budget.sqlite"),
        }
    )


def _scraper_runs_in_current_slot(
    budget: RunBudget, *, now: datetime, runs_per_day: int
) -> int:
    utc_now = now.astimezone(timezone.utc)
    day_start = datetime(
        utc_now.year, utc_now.month, utc_now.day, tzinfo=timezone.utc
    )
    slot_seconds = 86_400 / runs_per_day
    slot_index = min(
        int((utc_now - day_start).total_seconds() // slot_seconds), runs_per_day - 1
    )
    slot_start = day_start + timedelta(seconds=slot_index * slot_seconds)
    slot_end = slot_start + timedelta(seconds=slot_seconds)
    with sqlite3.connect(budget.path) as connection:
        row = connection.execute(
            """
            SELECT COALESCE(SUM(scraper_runs), 0)
            FROM reservations
            WHERE state IN ('reserved', 'committed')
              AND created_at >= ? AND created_at < ?
            """,
            (slot_start.isoformat(), slot_end.isoformat()),
        ).fetchone()
    return int(row[0]) if row is not None else 0


def _application_environment_keys() -> frozenset[str]:
    from config import Settings

    return frozenset(
        {name.upper() for name in Settings.model_fields} | _DIRECT_LIVE_ENV_KEYS
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    invocation = resolve_pipeline_invocation(args.pipeline_args)

    _set_child_artifact_environment(invocation.runs_dir)
    from config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    ceilings, reservation = _derive_budget_configuration(
        settings,
        invocation.discovery_targets,
        source_platform=invocation.source,
    )
    try:
        retry_until_post = _youtube_daily_post_goal_enabled(settings, invocation)
        _validate_derived_configuration(
            args,
            invocation=invocation,
            ceilings=ceilings,
            reservation=reservation,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    config = SchedulerConfig(
        once=args.once,
        dry_run=args.dry_run,
        interval_seconds=args.interval,
        jitter_seconds=args.jitter,
        timeout_seconds=args.timeout,
        terminate_grace_seconds=args.terminate_grace,
        lock_path=_project_path(args.lock_path),
        pipeline_args=invocation.pipeline_args,
        reservation=reservation,
        runs_per_day=args.runs_per_day or settings.scheduler_runs_per_day,
        max_posts_per_destination=(
            1
            if retry_until_post
            else (
                settings.max_daily_posts_per_destination
                if args.max_posts_per_destination is None
                else args.max_posts_per_destination
            )
        ),
        post_destination=invocation.destination,
        budget_db_path=invocation.budget_db_path,
        runs_dir=invocation.runs_dir,
        posting_window_enabled=settings.scheduler_posting_window_enabled,
        posting_timezone=settings.scheduler_timezone,
        posting_window_start=settings.scheduler_posting_window_start,
        posting_window_end=settings.scheduler_posting_window_end,
        retry_until_post=retry_until_post,
    )

    clock = lambda: datetime.now(timezone.utc)  # noqa: E731
    budget = RunBudget(invocation.budget_db_path, ceilings, clock=clock)
    notify = default_notifier(settings)
    posts_today = default_posts_counter(invocation.runs_dir)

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
    parent_existed = parent.exists()
    parent.mkdir(parents=True, exist_ok=True)
    metadata = parent.stat(follow_symlinks=False)
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("scheduler lock parent must be a directory")
    if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
        raise PermissionError("scheduler lock parent must be owned by the current user")
    if not parent_existed:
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
    if any(
        getattr(args, name) is not None and getattr(args, name) < 0
        for name in count_names
    ):
        parser.error("daily ceilings and reservations must be non-negative")
    if (
        args.max_daily_scraper_usd is not None
        and args.max_daily_scraper_usd < 0
    ) or (args.reserve_scraper_usd is not None and args.reserve_scraper_usd < 0):
        parser.error("scraper USD ceilings and reservations must be non-negative")
    if (
        args.max_posts_per_destination is not None
        and args.max_posts_per_destination < 0
    ):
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
