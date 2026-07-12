"""Tests for daily budget accounting and scheduler safety foundations."""

from __future__ import annotations

import os
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import pytest

import scheduler
from services.run_budget import (
    BudgetAmounts,
    BudgetExceeded,
    DailyCeilings,
    RunBudget,
)


def _ceilings(**overrides: object) -> DailyCeilings:
    values = {
        "scraper_usd": "1.00",
        "scraper_runs": 4,
        "renders": 3,
        "publish_attempts": 2,
    }
    values.update(overrides)
    return DailyCeilings(**values)


def test_reserve_commit_release_and_hard_ceiling(tmp_path) -> None:
    budget = RunBudget(tmp_path / "budget.sqlite", _ceilings())
    first = budget.reserve(
        scraper_usd="0.40",
        scraper_runs=2,
        renders=1,
        publish_attempts=1,
    )
    second = budget.reserve(BudgetAmounts(scraper_usd="0.60", scraper_runs=2))

    with pytest.raises(BudgetExceeded, match="scraper USD"):
        budget.reserve(scraper_usd="0.000001")

    budget.commit(first.reservation_id, BudgetAmounts(scraper_usd="0.25", renders=1))
    budget.release(second.reservation_id)
    usage = budget.usage()

    assert usage.committed.scraper_usd == Decimal("0.250000")
    assert usage.committed.renders == 1
    assert usage.reserved == BudgetAmounts()
    assert usage.available.scraper_usd == Decimal("0.750000")


def test_commit_cannot_expand_past_ceiling(tmp_path) -> None:
    budget = RunBudget(tmp_path / "budget.sqlite", _ceilings(scraper_runs=1))
    reservation = budget.reserve(scraper_runs=1)

    with pytest.raises(BudgetExceeded, match="scraper runs"):
        budget.commit(reservation.reservation_id, BudgetAmounts(scraper_runs=2))

    assert budget.reservation(reservation.reservation_id).state == "reserved"


def test_lowered_ceiling_fails_closed_for_existing_usage(tmp_path) -> None:
    path = tmp_path / "budget.sqlite"
    original = RunBudget(path, _ceilings(renders=2))
    original.commit(original.reserve(renders=2).reservation_id)

    lowered = RunBudget(path, _ceilings(renders=1))

    assert lowered.usage().available.renders == 0
    with pytest.raises(BudgetExceeded, match="renders"):
        lowered.reserve(renders=1)


def test_budget_uses_utc_day_and_resets_at_midnight(tmp_path) -> None:
    current = [datetime(2026, 7, 12, 23, 59, tzinfo=timezone.utc)]
    budget = RunBudget(
        tmp_path / "budget.sqlite",
        _ceilings(renders=1),
        clock=lambda: current[0],
    )
    budget.commit(budget.reserve(renders=1).reservation_id)

    current[0] = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    next_day = budget.reserve(renders=1)

    assert next_day.day.isoformat() == "2026-07-13"
    assert budget.usage("2026-07-12").committed.renders == 1
    assert budget.usage().reserved.renders == 1


def test_concurrent_reservations_never_cross_daily_ceiling(tmp_path) -> None:
    path = tmp_path / "budget.sqlite"
    RunBudget(path, _ceilings(scraper_runs=5))

    def attempt(index: int) -> bool:
        ledger = RunBudget(path, _ceilings(scraper_runs=5))
        try:
            ledger.reserve(scraper_runs=1, reservation_id=f"run-{index}")
        except BudgetExceeded:
            return False
        return True

    with ThreadPoolExecutor(max_workers=12) as executor:
        winners = list(executor.map(attempt, range(20)))

    assert sum(winners) == 5
    assert RunBudget(path, _ceilings(scraper_runs=5)).usage().reserved.scraper_runs == 5


def test_ledger_and_sqlite_sidecars_are_private(tmp_path) -> None:
    path = tmp_path / "private" / "budget.sqlite"
    budget = RunBudget(path, _ceilings())
    reservation = budget.reserve(renders=1)
    budget.commit(reservation.reservation_id)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    for suffix in ("-wal", "-shm"):
        sidecar = type(path)(f"{path}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600


def test_scheduler_builds_fixed_command_and_sanitized_environment() -> None:
    command = scheduler.pipeline_command(["--accounts", "example_creator_a"])
    environment = scheduler.sanitized_environment(
        {
            "PATH": os.defpath,
            "HOME": "/tmp/home",
            "OPENAI_API_KEY": "test-only",
            "PYTHONPATH": "/tmp/injected",
            "LD_PRELOAD": "/tmp/injected.so",
            "UNRELATED_SECRET": "drop-me",
        }
    )

    assert command == [
        sys.executable,
        str(scheduler.PIPELINE_SCRIPT),
        "--accounts",
        "example_creator_a",
    ]
    assert environment["OPENAI_API_KEY"] == "test-only"
    assert environment["LANGGRAPH_STRICT_MSGPACK"] == "true"
    assert "PYTHONPATH" not in environment
    assert "LD_PRELOAD" not in environment
    assert "UNRELATED_SECRET" not in environment


def test_scheduler_refuses_approval_or_resume_flags() -> None:
    with pytest.raises(ValueError, match="cannot pass approval"):
        scheduler.pipeline_command(["--auto-approve"])
    with pytest.raises(ValueError, match="cannot pass approval"):
        scheduler.pipeline_command(["--resume=thread-1"])


def test_scheduler_single_instance_lock_is_non_blocking(tmp_path) -> None:
    lock_path = tmp_path / "scheduler.lock"

    with scheduler.single_instance_lock(lock_path):
        with pytest.raises(scheduler.AlreadyRunningError):
            with scheduler.single_instance_lock(lock_path):
                pass

    with scheduler.single_instance_lock(lock_path):
        assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600


def test_scheduler_dry_run_does_not_reserve_or_start_process(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = RunBudget(tmp_path / "budget.sqlite", _ceilings())
    config = scheduler.SchedulerConfig(
        once=True,
        dry_run=True,
        interval_seconds=60,
        jitter_seconds=0,
        timeout_seconds=10,
        terminate_grace_seconds=1,
        lock_path=tmp_path / "scheduler.lock",
        pipeline_args=("--accounts", "example_creator_a"),
        reservation=BudgetAmounts(scraper_usd="0.05", scraper_runs=1, renders=1),
    )
    monkeypatch.setattr(
        scheduler.subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("dry-run started a process"),
    )

    assert scheduler.run_cycle(config, budget) == 0
    assert budget.usage().allocated == BudgetAmounts()


def test_scheduler_launches_without_shell_and_commits_started_attempt(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = RunBudget(tmp_path / "budget.sqlite", _ceilings())
    config = scheduler.SchedulerConfig(
        once=True,
        dry_run=False,
        interval_seconds=60,
        jitter_seconds=0,
        timeout_seconds=10,
        terminate_grace_seconds=1,
        lock_path=tmp_path / "scheduler.lock",
        pipeline_args=("--accounts", "example_creator_a"),
        reservation=BudgetAmounts(scraper_usd="0.05", scraper_runs=1, renders=1),
    )
    invocation: dict[str, object] = {}

    class FakeProcess:
        pid = 12345

        @staticmethod
        def wait(*, timeout: float) -> int:
            invocation["timeout"] = timeout
            return 0

    def fake_popen(command: list[str], **kwargs: object) -> FakeProcess:
        invocation["command"] = command
        invocation.update(kwargs)
        return FakeProcess()

    monkeypatch.setattr(scheduler.subprocess, "Popen", fake_popen)

    assert scheduler.run_cycle(config, budget) == 0
    assert invocation["shell"] is False
    assert invocation["start_new_session"] is True
    assert invocation["command"] == scheduler.pipeline_command(config.pipeline_args)
    assert budget.usage().committed == config.reservation


def test_subprocess_timeout_triggers_process_group_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleanup: dict[str, object] = {}

    class TimedOutProcess:
        pid = 12345

        @staticmethod
        def wait(*, timeout: float) -> int:
            raise scheduler.subprocess.TimeoutExpired(["ignored"], timeout)

    monkeypatch.setattr(
        scheduler.subprocess,
        "Popen",
        lambda *_args, **_kwargs: TimedOutProcess(),
    )
    monkeypatch.setattr(
        scheduler,
        "_stop_process_group",
        lambda process, grace: cleanup.update(process=process, grace=grace),
    )

    result = scheduler.run_subprocess(
        ["ignored"],
        timeout_seconds=0.01,
        terminate_grace_seconds=2,
        environment={},
    )

    assert result == scheduler.EXIT_TIMEOUT
    assert cleanup["grace"] == 2
