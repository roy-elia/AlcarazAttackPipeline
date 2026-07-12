"""Hermetic tests for the budget-aware scheduler pre-gate and notifying runner.

Every test injects a fixed clock, a list-appending notify hook, a ``posts_today``
counter, and a fake ``run`` callable, so no real timers, network, subprocess, or
paid calls are exercised.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

import scheduler
from models import Platform, PipelineStage
from services.run_budget import (
    BudgetAmounts,
    BudgetExceeded,
    DailyCeilings,
    RunBudget,
)


NOW = datetime(2026, 7, 12, 15, 30, tzinfo=timezone.utc)


def _config(tmp_path, **overrides) -> scheduler.SchedulerConfig:
    params = dict(
        once=True,
        dry_run=False,
        interval_seconds=60.0,
        jitter_seconds=0.0,
        timeout_seconds=10.0,
        terminate_grace_seconds=1.0,
        lock_path=tmp_path / "scheduler.lock",
        pipeline_args=("--accounts", "example_creator_a"),
        reservation=BudgetAmounts(scraper_usd="0.05", scraper_runs=1, renders=1),
        runs_per_day=1,
        max_posts_per_destination=2,
        post_destination=Platform.TIKTOK,
        budget_db_path=tmp_path / "run_budget.sqlite",
    )
    params.update(overrides)
    return scheduler.SchedulerConfig(**params)


def _budget(tmp_path, now=NOW, **ceilings) -> RunBudget:
    values = dict(scraper_usd="1.00", scraper_runs=4, renders=3, publish_attempts=2)
    values.update(ceilings)
    return RunBudget(tmp_path / "b.sqlite", DailyCeilings(**values), clock=lambda: now)


def _recorder():
    alerts: list[tuple[str, str]] = []

    def notify(kind: str, message: str) -> None:
        alerts.append((kind, message))

    return alerts, notify


def _fail_run(_config, _budget) -> int:
    raise AssertionError("run must not be called when the pre-gate blocks the cycle")


# --------------------------------------------------------------------------- #
# evaluate_cycle (the free local pre-gate)
# --------------------------------------------------------------------------- #


def test_evaluate_cycle_skips_when_daily_cadence_met(tmp_path) -> None:
    budget = _budget(tmp_path)
    reservation = budget.reserve(BudgetAmounts(scraper_runs=1))
    budget.commit(reservation.reservation_id)
    config = _config(tmp_path, runs_per_day=1)

    decision = scheduler.evaluate_cycle(
        config,
        budget,
        posts_today=lambda dest, since: 0,
        now=NOW,
    )

    assert decision.should_run is False
    assert decision.reason == "cadence_met"
    assert decision.alert is False
    assert decision.exit_code == 0


def test_evaluate_cycle_skips_when_destination_post_capped(tmp_path) -> None:
    budget = _budget(tmp_path)
    captured: dict[str, object] = {}

    def posts_today(destination: Platform, since: datetime) -> int:
        captured["destination"] = destination
        captured["since"] = since
        return 2

    config = _config(tmp_path, max_posts_per_destination=2)
    decision = scheduler.evaluate_cycle(
        config, budget, posts_today=posts_today, now=NOW
    )

    assert decision.should_run is False
    assert decision.reason == "frequency_capped"
    assert decision.alert is False
    assert captured["destination"] == Platform.TIKTOK
    assert captured["since"] == datetime(
        NOW.year, NOW.month, NOW.day, tzinfo=timezone.utc
    )


def test_evaluate_cycle_blocks_on_budget_ceiling(tmp_path) -> None:
    budget = _budget(tmp_path, scraper_usd="0.04")
    config = _config(tmp_path, reservation=BudgetAmounts(scraper_usd="0.05"))

    decision = scheduler.evaluate_cycle(
        config,
        budget,
        posts_today=lambda dest, since: 0,
        now=NOW,
    )

    assert decision.should_run is False
    assert decision.reason == "budget_exhausted"
    assert decision.alert is True
    assert decision.exit_code == scheduler.EXIT_BUDGET_EXHAUSTED
    # check() must be non-mutating.
    assert budget.usage(NOW.date()).allocated == BudgetAmounts()


# --------------------------------------------------------------------------- #
# run_scheduled_cycle (gate + run/skip + notify)
# --------------------------------------------------------------------------- #


def test_run_scheduled_cycle_authorized_success(tmp_path) -> None:
    budget = _budget(tmp_path)
    alerts, notify = _recorder()

    return_code = scheduler.run_scheduled_cycle(
        _config(tmp_path),
        budget,
        notify=notify,
        posts_today=lambda dest, since: 0,
        now=NOW,
        run=lambda cfg, bud: 0,
    )

    assert return_code == 0
    assert alerts == []


def test_run_scheduled_cycle_reports_no_suitable_video(tmp_path) -> None:
    budget = _budget(tmp_path)
    alerts, notify = _recorder()

    return_code = scheduler.run_scheduled_cycle(
        _config(tmp_path),
        budget,
        notify=notify,
        posts_today=lambda dest, since: 0,
        now=NOW,
        run=lambda cfg, bud: scheduler.EXIT_PIPELINE_NO_SUITABLE_VIDEO,
    )

    assert return_code == scheduler.EXIT_PIPELINE_NO_SUITABLE_VIDEO
    assert len(alerts) == 1
    assert alerts[0][0] == "no_suitable_video"


def test_run_scheduled_cycle_reports_error_and_timeout(tmp_path) -> None:
    alerts, notify = _recorder()

    for code in (scheduler.EXIT_PIPELINE_ERROR, scheduler.EXIT_TIMEOUT):
        return_code = scheduler.run_scheduled_cycle(
            _config(tmp_path),
            _budget(tmp_path),
            notify=notify,
            posts_today=lambda dest, since: 0,
            now=NOW,
            run=lambda cfg, bud, _code=code: _code,
        )
        assert return_code == code

    assert [kind for kind, _ in alerts] == ["error", "error"]


def test_run_scheduled_cycle_budget_skip_alerts_and_skips_run(tmp_path) -> None:
    budget = _budget(tmp_path, scraper_usd="0.04")
    alerts, notify = _recorder()

    return_code = scheduler.run_scheduled_cycle(
        _config(tmp_path, reservation=BudgetAmounts(scraper_usd="0.05")),
        budget,
        notify=notify,
        posts_today=lambda dest, since: 0,
        now=NOW,
        run=_fail_run,
    )

    assert return_code == scheduler.EXIT_BUDGET_EXHAUSTED
    assert len(alerts) == 1
    assert alerts[0][0] == "budget_exhausted"


def test_run_scheduled_cycle_dry_run_bypasses_gate(tmp_path) -> None:
    budget = _budget(tmp_path)
    alerts, notify = _recorder()
    calls: list[bool] = []

    def fake_run(cfg, bud) -> int:
        calls.append(True)
        return 0

    return_code = scheduler.run_scheduled_cycle(
        _config(tmp_path, dry_run=True),
        budget,
        notify=notify,
        posts_today=lambda dest, since: 999,
        now=NOW,
        run=fake_run,
    )

    assert return_code == 0
    assert calls == [True]
    assert alerts == []


def test_run_scheduled_cycle_dry_run_over_budget_returns_75(tmp_path) -> None:
    budget = _budget(tmp_path)
    alerts, notify = _recorder()

    def raising_run(cfg, bud) -> int:
        raise BudgetExceeded(
            NOW.date(), "scraper USD", Decimal("0.05"), Decimal("0.04")
        )

    return_code = scheduler.run_scheduled_cycle(
        _config(tmp_path, dry_run=True),
        budget,
        notify=notify,
        posts_today=lambda dest, since: 0,
        now=NOW,
        run=raising_run,
    )

    assert return_code == scheduler.EXIT_BUDGET_EXHAUSTED
    assert alerts == []  # dry-run must never page


def test_notification_failure_never_crashes(tmp_path) -> None:
    budget = _budget(tmp_path)

    def raising_notify(kind: str, message: str) -> None:
        raise RuntimeError("telegram down")

    # An error outcome triggers a notification; the raising hook must be swallowed.
    return_code = scheduler.run_scheduled_cycle(
        _config(tmp_path),
        budget,
        notify=raising_notify,
        posts_today=lambda dest, since: 0,
        now=NOW,
        run=lambda cfg, bud: scheduler.EXIT_PIPELINE_ERROR,
    )

    assert return_code == scheduler.EXIT_PIPELINE_ERROR


# --------------------------------------------------------------------------- #
# run_pipeline._terminal_exit_code (child outcome classification)
# --------------------------------------------------------------------------- #


def test_terminal_exit_code_classifies_child_outcome() -> None:
    from graph import SCOUT_NO_CANDIDATES_LOG
    from run_pipeline import _terminal_exit_code

    assert _terminal_exit_code(True, {"current_stage": PipelineStage.FAILED.value}) == 0
    assert (
        _terminal_exit_code(
            False,
            {
                "current_stage": PipelineStage.FAILED.value,
                "logs": ["noise", SCOUT_NO_CANDIDATES_LOG],
            },
        )
        == scheduler.EXIT_PIPELINE_NO_SUITABLE_VIDEO
    )
    assert (
        _terminal_exit_code(
            False,
            {"current_stage": PipelineStage.FAILED.value, "logs": ["boom"]},
        )
        == scheduler.EXIT_PIPELINE_ERROR
    )
    assert (
        _terminal_exit_code(
            False, {"current_stage": PipelineStage.PUBLISHED.value}
        )
        == 0
    )
