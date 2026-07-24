"""Hermetic tests for unattended scheduler-to-approval orchestration."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import approval_worker
import scheduler
import supervisor


def _config(tmp_path: Path, **overrides: object) -> supervisor.SupervisorConfig:
    values: dict[str, object] = {
        "once": True,
        "dry_run": False,
        "interval_seconds": 3600,
        "jitter_seconds": 0,
        "pipeline_timeout_seconds": 30,
        "approval_timeout_seconds": 60,
        "terminate_grace_seconds": 2,
        "lock_path": tmp_path / "supervisor.lock",
        "scheduler_lock_path": tmp_path / "scheduler.lock",
        "pipeline_args": (
            "--accounts",
            "example_creator_a",
            "--runs-dir",
            str(tmp_path / "runs"),
            "--checkpoint-db",
            str(tmp_path / "checkpoint.sqlite"),
        ),
        "feedback_worker_enabled": False,
    }
    values.update(overrides)
    return supervisor.SupervisorConfig(**values)


def test_build_cycle_commands_binds_one_unique_thread(tmp_path: Path) -> None:
    commands = supervisor.build_cycle_commands(
        _config(tmp_path),
        thread_id="thread-safe-1",
    )

    assert commands.scheduler[:2] == (sys.executable, str(supervisor.SCHEDULER_SCRIPT))
    assert commands.approval[:2] == (
        sys.executable,
        str(supervisor.APPROVAL_WORKER_SCRIPT),
    )
    assert commands.scheduler.count("thread-safe-1") == 1
    assert commands.approval.count("thread-safe-1") == 1
    assert "--if-pending" in commands.approval
    assert str((tmp_path / "checkpoint.sqlite").resolve()) in commands.approval
    assert str((tmp_path / "runs").resolve()) in commands.approval


@pytest.mark.parametrize(
    "pipeline_args",
    [
        ("--accounts", "example_creator_a", "--thread-id", "fixed"),
        ("--accounts", "example_creator_a", "--thread-id=fixed"),
    ],
)
def test_supervisor_rejects_operator_supplied_thread_ids(
    tmp_path: Path,
    pipeline_args: tuple[str, ...],
) -> None:
    with pytest.raises(ValueError, match="must not set --thread-id"):
        supervisor.build_cycle_commands(
            _config(tmp_path, pipeline_args=pipeline_args)
        )


def test_pipeline_failure_never_starts_approval(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def run(command: object, timeout: float, grace: float) -> int:
        calls.append(tuple(command))
        return scheduler.EXIT_PIPELINE_ERROR

    result = supervisor.run_supervised_cycle(
        _config(tmp_path),
        run=run,
        thread_id="failed-thread",
    )

    assert result == scheduler.EXIT_PIPELINE_ERROR
    assert len(calls) == 1
    assert calls[0][1] == str(supervisor.SCHEDULER_SCRIPT)


def test_successful_discovery_starts_exact_approval_worker(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def run(command: object, timeout: float, grace: float) -> int:
        call = tuple(command)
        calls.append(call)
        return 0

    result = supervisor.run_supervised_cycle(
        _config(tmp_path),
        run=run,
        thread_id="approved-thread",
    )

    assert result == 0
    assert len(calls) == 2
    assert calls[1][1] == str(supervisor.APPROVAL_WORKER_SCRIPT)
    assert "approved-thread" in calls[1]


def test_performance_sidecar_runs_first_and_never_blocks_pipeline(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    results = iter((1, 0, 0))
    alerts: list[tuple[str, str]] = []

    def run(command: object, timeout: float, grace: float) -> int:
        calls.append(tuple(command))
        return next(results)

    result = supervisor.run_supervised_cycle(
        _config(tmp_path, performance_worker_enabled=True),
        run=run,
        notify=lambda kind, message: alerts.append((kind, message)),
        thread_id="performance-thread",
    )

    assert result == 0
    assert calls[0][:3] == (
        sys.executable,
        str(supervisor.PERFORMANCE_WORKER_SCRIPT),
        "--once",
    )
    assert calls[1][1] == str(supervisor.SCHEDULER_SCRIPT)
    assert calls[2][1] == str(supervisor.APPROVAL_WORKER_SCRIPT)
    assert alerts == [
        (
            "error",
            "YouTube performance collection failed; the publishing cycle "
            "will continue without learned metrics.",
        )
    ]


def test_cadence_skip_without_pending_checkpoint_is_clean(tmp_path: Path) -> None:
    results = iter((0, supervisor.EXIT_NO_PENDING_APPROVAL))
    calls: list[tuple[str, ...]] = []

    def run(command: object, timeout: float, grace: float) -> int:
        calls.append(tuple(command))
        return next(results)

    assert supervisor.run_supervised_cycle(
        _config(tmp_path),
        run=run,
        thread_id="skipped-thread",
    ) == 0
    assert len(calls) == 2


def test_approval_failure_alerts_without_exposing_commands(tmp_path: Path) -> None:
    results = iter((0, scheduler.EXIT_TIMEOUT))
    alerts: list[tuple[str, str]] = []

    result = supervisor.run_supervised_cycle(
        _config(tmp_path),
        run=lambda command, timeout, grace: next(results),
        notify=lambda kind, message: alerts.append((kind, message)),
        thread_id="timeout-thread",
    )

    assert result == scheduler.EXIT_TIMEOUT
    assert alerts == [
        ("error", "Approval timed out for pipeline thread timeout-thread.")
    ]


def test_dry_run_never_starts_children(tmp_path: Path, capsys: object) -> None:
    def forbidden_run(command: object, timeout: float, grace: float) -> int:
        pytest.fail("dry run started a child")

    assert supervisor.run_supervised_cycle(
        _config(tmp_path, dry_run=True),
        run=forbidden_run,
        thread_id="dry-thread",
    ) == 0
    output = capsys.readouterr().out
    assert '"dry_run": true' in output
    assert "dry-thread" in output


def test_continuous_live_config_starts_feedback_worker() -> None:
    config = supervisor.SupervisorConfig(
        once=False,
        dry_run=False,
        interval_seconds=3600,
        jitter_seconds=0,
        pipeline_timeout_seconds=30,
        approval_timeout_seconds=60,
        terminate_grace_seconds=2,
        lock_path=Path("supervisor.lock"),
        scheduler_lock_path=Path("scheduler.lock"),
        pipeline_args=("--accounts", "example_creator_a"),
        feedback_worker_enabled=True,
    )

    assert supervisor.should_start_feedback_worker(config) is True
    assert supervisor.should_start_feedback_worker(
        supervisor.SupervisorConfig(**{**config.__dict__, "once": True})
    ) is False
    assert supervisor.should_start_feedback_worker(
        supervisor.SupervisorConfig(**{**config.__dict__, "dry_run": True})
    ) is False


def test_feedback_worker_uses_private_log_and_shell_free_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, object] = {}

    class FakeProcess:
        pid = 4242

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            calls["terminated"] = True

        def wait(self, timeout: float | None = None) -> int:
            calls["wait_timeout"] = timeout
            return 0

        def kill(self) -> None:
            pytest.fail("feedback worker needed SIGKILL")

    def fake_popen(*args: object, **kwargs: object) -> FakeProcess:
        calls["args"] = args
        calls["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(supervisor.subprocess, "Popen", fake_popen)
    log_path = tmp_path / "feedback" / "worker.log"
    worker = supervisor.start_feedback_worker(log_path)
    try:
        kwargs = calls["kwargs"]
        assert isinstance(kwargs, dict)
        assert kwargs["shell"] is False
        assert kwargs["start_new_session"] is True
        assert kwargs["stdin"] is supervisor.subprocess.DEVNULL
        assert kwargs["stderr"] is supervisor.subprocess.STDOUT
        assert Path(kwargs["cwd"]) == supervisor.PROJECT_DIR
        assert tuple(calls["args"][0]) == (
            sys.executable,
            str(supervisor.FEEDBACK_WORKER_SCRIPT),
        )
        assert log_path.stat().st_mode & 0o777 == 0o600
    finally:
        worker.stop(2)

    assert calls["terminated"] is True


@pytest.mark.asyncio
async def test_approval_worker_reports_no_pending_interrupt() -> None:
    class EmptyApp:
        async def aget_state(self, config: object) -> object:
            return SimpleNamespace(interrupts=())

    with pytest.raises(approval_worker.NoPendingApprovalError):
        await approval_worker._pending_interrupt_payload(EmptyApp(), {})


def test_stage_value_normalizes_enum_and_serialized_values() -> None:
    from models import PipelineStage

    assert approval_worker._stage_value(PipelineStage.PUBLISHED) == "published"
    assert approval_worker._stage_value("failed") == "failed"
    assert approval_worker._stage_value(None) == ""
