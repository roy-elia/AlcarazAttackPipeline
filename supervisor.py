"""Unattended scheduler-to-Telegram orchestration for the video pipeline.

The supervisor closes the manual gap between a budgeted discovery cycle and the
approval worker. It never approves content itself: every successful discovery
still pauses at LangGraph's interrupt and requires an authorized Telegram
Approve or Reject callback before publication can continue.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence
from uuid import uuid4

from scheduler import (
    AlreadyRunningError,
    DEFAULT_PIPELINE_ARGS,
    EXIT_TIMEOUT,
    PROJECT_DIR,
    default_notifier,
    run_subprocess,
    sanitized_environment,
    single_instance_lock,
)


SCHEDULER_SCRIPT = PROJECT_DIR / "scheduler.py"
APPROVAL_WORKER_SCRIPT = PROJECT_DIR / "approval_worker.py"
FEEDBACK_WORKER_SCRIPT = PROJECT_DIR / "feedback_worker.py"
PERFORMANCE_WORKER_SCRIPT = PROJECT_DIR / "performance_worker.py"
DEFAULT_SUPERVISOR_LOCK = PROJECT_DIR / "runs" / "supervisor.lock"
DEFAULT_SCHEDULER_LOCK = PROJECT_DIR / "runs" / "scheduler.lock"
DEFAULT_FEEDBACK_LOG = PROJECT_DIR / "runs" / "telegram_feedback_worker.log"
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
    feedback_worker_enabled: bool = True
    performance_worker_enabled: bool = False
    performance_timeout_seconds: float = 120.0


@dataclass
class ManagedWorker:
    """A long-running child and its private output file descriptor."""

    process: subprocess.Popen[Any]
    log_handle: Any

    def stop(self, terminate_grace_seconds: float) -> None:
        """Stop the worker and always close the supervisor-owned log handle."""

        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=terminate_grace_seconds)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        finally:
            self.log_handle.close()


@dataclass(frozen=True)
class CycleCommands:
    """Fixed commands and identifiers for one unique supervised graph thread."""

    thread_id: str
    scheduler: tuple[str, ...]
    approval: tuple[str, ...]
    performance: tuple[str, ...] | None = None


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
    parser.add_argument(
        "--no-feedback-worker",
        action="store_true",
        help="Do not manage the continuous Telegram feedback listener.",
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
    performance_command = (
        (
            sys.executable,
            str(PERFORMANCE_WORKER_SCRIPT),
            "--once",
            "--no-alert",
        )
        if config.performance_worker_enabled
        else None
    )
    return CycleCommands(
        thread_id=cycle_thread_id,
        scheduler=scheduler_command,
        approval=approval_command,
        performance=performance_command,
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
                    "performance_command": (
                        shlex.join(commands.performance)
                        if commands.performance is not None
                        else None
                    ),
                },
                sort_keys=True,
            )
        )
        return 0

    runner = run or _default_runner
    if commands.performance is not None:
        performance_result = runner(
            commands.performance,
            config.performance_timeout_seconds,
            config.terminate_grace_seconds,
        )
        if performance_result != 0:
            _notify(
                notify,
                "error",
                "YouTube performance collection failed; the publishing cycle "
                "will continue without learned metrics.",
            )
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
        feedback_worker_enabled=not args.no_feedback_worker and not settings.use_mock_telegram,
        performance_worker_enabled=settings.youtube_performance_enabled,
        performance_timeout_seconds=max(
            120.0,
            settings.request_timeout_seconds
            * settings.youtube_performance_max_items_per_poll,
        ),
    )
    notify = default_notifier(settings)

    try:
        build_cycle_commands(config, thread_id="configuration-check")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    feedback_worker: ManagedWorker | None = None
    try:
        with single_instance_lock(config.lock_path):
            if should_start_feedback_worker(config):
                feedback_worker = start_feedback_worker(DEFAULT_FEEDBACK_LOG)
            while True:
                if should_start_feedback_worker(config):
                    feedback_worker = ensure_feedback_worker(
                        feedback_worker,
                        log_path=DEFAULT_FEEDBACK_LOG,
                        terminate_grace_seconds=config.terminate_grace_seconds,
                    )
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
    finally:
        if feedback_worker is not None:
            feedback_worker.stop(config.terminate_grace_seconds)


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


def should_start_feedback_worker(config: SupervisorConfig) -> bool:
    """Return whether this supervisor instance should own the feedback listener."""

    return config.feedback_worker_enabled and not config.once and not config.dry_run


def start_feedback_worker(log_path: Path) -> ManagedWorker:
    """Start the Telegram feedback listener with a shell-free, allowlisted environment."""

    resolved_log_path = _project_path(log_path).expanduser().resolve()
    resolved_log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(resolved_log_path.parent, 0o700)
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(resolved_log_path, flags | nofollow, 0o600)
    log_handle = os.fdopen(fd, "ab", buffering=0)
    os.chmod(resolved_log_path, 0o600)
    try:
        process = subprocess.Popen(
            [sys.executable, str(FEEDBACK_WORKER_SCRIPT)],
            cwd=PROJECT_DIR,
            env=sanitized_environment(),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            shell=False,
        )
    except Exception:
        log_handle.close()
        raise
    print(
        json.dumps(
            {
                "feedback_worker": "started",
                "pid": process.pid,
                "log": str(resolved_log_path),
            },
            sort_keys=True,
        )
    )
    return ManagedWorker(process=process, log_handle=log_handle)


def ensure_feedback_worker(
    worker: ManagedWorker | None,
    *,
    log_path: Path,
    terminate_grace_seconds: float,
) -> ManagedWorker:
    """Keep one feedback listener alive, replacing a child that exited unexpectedly."""

    if worker is not None and worker.process.poll() is None:
        return worker
    if worker is not None:
        worker.stop(terminate_grace_seconds)
        print(json.dumps({"feedback_worker": "restarting"}, sort_keys=True))
    return start_feedback_worker(log_path)


if __name__ == "__main__":
    raise SystemExit(main())
