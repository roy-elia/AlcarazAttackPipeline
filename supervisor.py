"""Unattended scheduler-to-Telegram orchestration for the video pipeline.

The supervisor closes the manual gap between a budgeted discovery cycle and the
approval worker. It never approves content itself: every successful discovery
still pauses at LangGraph's interrupt and requires an authorized Telegram
Approve or Reject callback before publication can continue.
"""

from __future__ import annotations

import argparse
import json
import random
import shlex
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence
from uuid import uuid4

from scheduler import (
    AlreadyRunningError,
    DEFAULT_PIPELINE_ARGS,
    EXIT_TIMEOUT,
    PROJECT_DIR,
    default_notifier,
    run_subprocess,
    single_instance_lock,
)


SCHEDULER_SCRIPT = PROJECT_DIR / "scheduler.py"
APPROVAL_WORKER_SCRIPT = PROJECT_DIR / "approval_worker.py"
DEFAULT_SUPERVISOR_LOCK = PROJECT_DIR / "runs" / "supervisor.lock"
DEFAULT_SCHEDULER_LOCK = PROJECT_DIR / "runs" / "scheduler.lock"
EXIT_NO_PENDING_APPROVAL = 22

NotifyHook = Callable[[str, str], None]
CommandRunner = Callable[[Sequence[str], float, float], int]


@dataclass(frozen=True)
class SupervisorConfig:
    """Validated runtime configuration for unattended orchestration."""

    once: bool
    dry_run: bool
    interval_seconds: float
    jitter_seconds: float
    pipeline_timeout_seconds: float
    approval_timeout_seconds: float
    terminate_grace_seconds: float
    lock_path: Path
    scheduler_lock_path: Path
    pipeline_args: tuple[str, ...]


@dataclass(frozen=True)
class CycleCommands:
    """Fixed commands and identifiers for one unique supervised graph thread."""

    thread_id: str
    scheduler: tuple[str, ...]
    approval: tuple[str, ...]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run budgeted discovery and automatically launch the Telegram approval "
            "worker for each paused LangGraph thread. Pipeline arguments follow --."
        )
    )
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the fixed child commands without starting either process.",
    )
    parser.add_argument("--interval", type=float, default=3600, metavar="SECONDS")
    parser.add_argument("--jitter", type=float, default=300, metavar="SECONDS")
    parser.add_argument(
        "--pipeline-timeout", type=float, default=1800, metavar="SECONDS"
    )
    parser.add_argument(
        "--approval-timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Supervisor timeout for Telegram review; defaults above the configured callback timeout.",
    )
    parser.add_argument(
        "--terminate-grace", type=float, default=10, metavar="SECONDS"
    )
    parser.add_argument("--lock-path", type=Path, default=DEFAULT_SUPERVISOR_LOCK)
    parser.add_argument(
        "--scheduler-lock-path", type=Path, default=DEFAULT_SCHEDULER_LOCK
    )
    parser.add_argument("pipeline_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.interval <= 0:
        parser.error("--interval must be positive")
    if args.jitter < 0:
        parser.error("--jitter must be non-negative")
    if args.pipeline_timeout <= 0 or args.terminate_grace <= 0:
        parser.error("--pipeline-timeout and --terminate-grace must be positive")
    if args.approval_timeout is not None and args.approval_timeout <= 0:
        parser.error("--approval-timeout must be positive")
    args.pipeline_args = _normalize_pipeline_args(args.pipeline_args)
    return args


def build_cycle_commands(
    config: SupervisorConfig,
    *,
    thread_id: str | None = None,
) -> CycleCommands:
    """Build fixed, shell-free commands for one unique graph thread."""

    from run_pipeline import parse_args as parse_pipeline_args

    parsed = parse_pipeline_args(config.pipeline_args)
    if parsed.thread_id:
        raise ValueError(
            "supervisor pipeline arguments must not set --thread-id; each cycle "
            "receives a unique identifier"
        )
    cycle_thread_id = thread_id or uuid4().hex
    checkpoint_path = _canonical_file_request(Path(parsed.checkpoint_db))
    runs_dir = _project_path(Path(parsed.runs_dir)).expanduser().resolve()
    # Re-assert canonical artifact paths at the end of argv. argparse uses the
    # last scalar value, so both children are guaranteed to address the exact
    # same storage even on macOS (/tmp -> /private/tmp, /var -> /private/var).
    pipeline_args = (
        *config.pipeline_args,
        "--runs-dir",
        str(runs_dir),
        "--checkpoint-db",
        str(checkpoint_path),
        "--thread-id",
        cycle_thread_id,
    )
    scheduler_command = (
        sys.executable,
        str(SCHEDULER_SCRIPT),
        "--once",
        "--timeout",
        str(config.pipeline_timeout_seconds),
        "--terminate-grace",
        str(config.terminate_grace_seconds),
        "--lock-path",
        str(config.scheduler_lock_path),
        "--",
        *pipeline_args,
    )

    approval_command = (
        sys.executable,
        str(APPROVAL_WORKER_SCRIPT),
        "--thread-id",
        cycle_thread_id,
        "--checkpoint-db",
        str(checkpoint_path),
        "--runs-dir",
        str(runs_dir),
        "--if-pending",
    )
    return CycleCommands(
        thread_id=cycle_thread_id,
        scheduler=scheduler_command,
        approval=approval_command,
    )


def run_supervised_cycle(
    config: SupervisorConfig,
    *,
    run: CommandRunner | None = None,
    notify: NotifyHook | None = None,
    thread_id: str | None = None,
) -> int:
    """Run discovery and, only on success, process its pending human approval."""

    commands = build_cycle_commands(config, thread_id=thread_id)
    if config.dry_run:
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "thread_id": commands.thread_id,
                    "scheduler_command": shlex.join(commands.scheduler),
                    "approval_command": shlex.join(commands.approval),
                },
                sort_keys=True,
            )
        )
        return 0

    runner = run or _default_runner
    scheduler_result = runner(
        commands.scheduler,
        config.pipeline_timeout_seconds + config.terminate_grace_seconds + 30,
        config.terminate_grace_seconds,
    )
    if scheduler_result != 0:
        return scheduler_result

    approval_result = runner(
        commands.approval,
        config.approval_timeout_seconds,
        config.terminate_grace_seconds,
    )
    if approval_result == EXIT_NO_PENDING_APPROVAL:
        print(
            json.dumps(
                {
                    "thread_id": commands.thread_id,
                    "supervisor": "no_pending_approval",
                },
                sort_keys=True,
            )
        )
        return 0
    if approval_result != 0:
        _notify(
            notify,
            "error",
            _approval_failure_message(commands.thread_id, approval_result),
        )
    return approval_result


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)

    from config import get_settings

    settings = get_settings()
    minimum_approval_timeout = (
        settings.telegram_approval_timeout_seconds
        + settings.telegram_poll_timeout_seconds
        + settings.request_timeout_seconds
        + 30
    )
    approval_timeout = args.approval_timeout or minimum_approval_timeout
    if (
        not settings.use_mock_telegram
        and approval_timeout < minimum_approval_timeout
    ):
        print(
            "--approval-timeout must exceed the configured Telegram callback window",
            file=sys.stderr,
        )
        return 2

    config = SupervisorConfig(
        once=args.once,
        dry_run=args.dry_run,
        interval_seconds=args.interval,
        jitter_seconds=args.jitter,
        pipeline_timeout_seconds=args.pipeline_timeout,
        approval_timeout_seconds=approval_timeout,
        terminate_grace_seconds=args.terminate_grace,
        lock_path=_project_path(args.lock_path),
        scheduler_lock_path=_project_path(args.scheduler_lock_path),
        pipeline_args=tuple(args.pipeline_args),
    )
    notify = default_notifier(settings)

    try:
        build_cycle_commands(config, thread_id="configuration-check")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        with single_instance_lock(config.lock_path):
            while True:
                result = run_supervised_cycle(config, notify=notify)
                if config.once or config.dry_run:
                    return result
                delay = max(
                    1.0,
                    config.interval_seconds
                    + random.uniform(-config.jitter_seconds, config.jitter_seconds),
                )
                print(
                    json.dumps(
                        {
                            "supervisor_exit_code": result,
                            "next_cycle_seconds": delay,
                        },
                        sort_keys=True,
                    )
                )
                time.sleep(delay)
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        return 73
    except KeyboardInterrupt:
        return 130


def _default_runner(
    command: Sequence[str],
    timeout_seconds: float,
    terminate_grace_seconds: float,
) -> int:
    return run_subprocess(
        command,
        timeout_seconds=timeout_seconds,
        terminate_grace_seconds=terminate_grace_seconds,
    )


def _approval_failure_message(thread_id: str, return_code: int) -> str:
    if return_code == EXIT_TIMEOUT:
        return f"Approval timed out for pipeline thread {thread_id}."
    return (
        f"Approval worker failed for pipeline thread {thread_id} "
        f"with exit code {return_code}."
    )


def _notify(
    notify: NotifyHook | None,
    kind: str,
    message: str,
) -> None:
    if notify is None:
        return
    try:
        notify(kind, message)
    except Exception as exc:  # noqa: BLE001 - operational alerts are best effort
        print(
            f"supervisor notification failed: {exc.__class__.__name__}",
            file=sys.stderr,
        )


def _normalize_pipeline_args(arguments: Sequence[str]) -> list[str]:
    normalized = list(arguments)
    if normalized[:1] == ["--"]:
        normalized = normalized[1:]
    return normalized or list(DEFAULT_PIPELINE_ARGS)


def _project_path(path: Path) -> Path:
    return path if path.is_absolute() else PROJECT_DIR / path


def _canonical_file_request(path: Path) -> Path:
    """Canonicalize a trusted parent without following the requested file leaf."""

    absolute = _project_path(path.expanduser())
    return absolute.parent.resolve() / absolute.name


if __name__ == "__main__":
    raise SystemExit(main())
