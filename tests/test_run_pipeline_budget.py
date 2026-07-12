"""Tests for run_pipeline budget reservation honesty + OAuth bootstrap wiring.

Covers the review fixes: the generic scraper provider fans out one request per
target, so the daily USD/run ceiling must reserve per target (not a flat 1);
the Apify provider batches into one charge-capped run; mock/parent-reserved runs
skip the budget; and the OAuth store bootstrap no-ops safely in mock mode.
"""

from __future__ import annotations

from decimal import Decimal

import run_pipeline
from config import Settings


def _live_scraper_settings(tmp_path, **overrides) -> Settings:
    base = dict(
        mock_mode=True,          # other services stay mocked
        mock_scraper=False,      # scraper live -> budget applies
        run_budget_enabled=True,
        run_budget_path=tmp_path / "budget.sqlite",
        apify_max_total_charge_usd=0.05,
        _env_file=None,
    )
    base.update(overrides)
    return Settings(**base)


def test_generic_provider_reserves_per_target(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("RUN_BUDGET_PARENT_RESERVED", raising=False)
    settings = _live_scraper_settings(tmp_path, scraper_provider="generic")

    budget, reservation = run_pipeline._acquire_run_budget(settings, ["a", "b", "c"])

    assert budget is not None and reservation is not None
    allocated = budget.usage().allocated
    assert allocated.scraper_runs == 3
    # 0.05 * 3 == 0.15, allowing for float->Decimal coercion.
    assert Decimal("0.149") < allocated.scraper_usd < Decimal("0.151")


def test_apify_provider_reserves_single_batched_run(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("RUN_BUDGET_PARENT_RESERVED", raising=False)
    settings = _live_scraper_settings(tmp_path, scraper_provider="apify")

    budget, reservation = run_pipeline._acquire_run_budget(settings, ["a", "b", "c"])

    assert reservation is not None
    assert budget.usage().allocated.scraper_runs == 1


def test_mock_scraper_skips_budget(tmp_path) -> None:
    settings = Settings(
        mock_mode=True, run_budget_path=tmp_path / "b.sqlite", _env_file=None
    )
    assert run_pipeline._acquire_run_budget(settings, ["a"]) == (None, None)


def test_parent_reserved_child_skips_budget(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RUN_BUDGET_PARENT_RESERVED", "1")
    settings = _live_scraper_settings(tmp_path, scraper_provider="generic")
    assert run_pipeline._acquire_run_budget(settings, ["a"]) == (None, None)


def test_bootstrap_oauth_token_store_noops_in_mock(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        run_pipeline,
        "get_settings",
        lambda: Settings(mock_mode=True, _env_file=None),
    )
    # Must not raise and must not touch any token store in mock mode.
    run_pipeline._bootstrap_oauth_token_store()
