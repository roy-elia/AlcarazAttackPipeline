"""Counting discovery outcomes so the binding gate is visible over a day."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from config import Settings
from services.discovery_funnel import DiscoveryFunnelLedger

START = datetime(2026, 8, 6, 9, 0, tzinfo=timezone.utc)


def _ledger(tmp_path: Path) -> DiscoveryFunnelLedger:
    settings = Settings(
        mock_mode=True,
        discovery_funnel_path=tmp_path / "runs" / "discovery_funnel.sqlite",
        _env_file=None,
    )
    return DiscoveryFunnelLedger(settings, runs_dir=tmp_path / "runs")


def test_the_gate_that_stops_the_most_runs_is_reported_first(tmp_path: Path) -> None:
    """This is the whole point: one snapshot cannot rank gates, a count can.

    The supervisors cycle about a hundred times a day and each run overwrites
    the previous diagnostic, so the last cycle's reason was being read as if it
    were the day's reason.
    """

    ledger = _ledger(tmp_path)
    for index in range(20):
        ledger.record(
            route="tiktok_to_youtube",
            exit_code=20,
            found_candidate=False,
            reason_codes=("view_floor",) if index < 15 else ("rights_excluded",),
            now=START + timedelta(minutes=15 * index),
        )

    summary = ledger.summary(days=1, now=START + timedelta(hours=6))

    assert summary.binding_reason == "view_floor"
    assert [(r.reason_code, r.runs) for r in summary.reasons] == [
        ("view_floor", 15),
        ("rights_excluded", 5),
    ]


def test_successful_runs_are_counted_so_a_share_means_something(
    tmp_path: Path,
) -> None:
    """A reason count alone cannot separate a bad gate from a busy day."""

    ledger = _ledger(tmp_path)
    for index in range(8):
        ledger.record(
            route="tiktok_to_youtube",
            exit_code=20,
            found_candidate=False,
            reason_codes=("view_floor",),
            now=START + timedelta(minutes=10 * index),
        )
    for index in range(2):
        ledger.record(
            route="tiktok_to_youtube",
            exit_code=0,
            found_candidate=True,
            now=START + timedelta(hours=2, minutes=10 * index),
        )

    summary = ledger.summary(days=1, now=START + timedelta(hours=4))

    assert summary.total_runs == 10
    assert summary.barren_runs == 8
    assert summary.barren_share == pytest.approx(0.8)


def test_each_route_can_be_read_on_its_own(tmp_path: Path) -> None:
    """The two routes fail for different reasons and must not be averaged."""

    ledger = _ledger(tmp_path)
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("view_floor",),
        now=START,
    )
    ledger.record(
        route="youtube_to_tiktok",
        exit_code=20,
        found_candidate=False,
        reason_codes=("rights_excluded",),
        now=START,
    )

    youtube = ledger.summary(days=1, route="youtube_to_tiktok", now=START + timedelta(hours=1))

    assert youtube.total_runs == 1
    assert youtube.binding_reason == "rights_excluded"


def test_a_reason_repeated_inside_one_run_counts_once(tmp_path: Path) -> None:
    """Runs are the unit. Counting log lines would rank the noisiest gate first."""

    ledger = _ledger(tmp_path)
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("view_floor", "view_floor", "view_floor"),
        now=START,
    )

    summary = ledger.summary(days=1, now=START + timedelta(hours=1))

    assert [(r.reason_code, r.runs) for r in summary.reasons] == [("view_floor", 1)]


def test_the_window_excludes_older_runs(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("view_floor",),
        now=START - timedelta(days=3),
    )
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("rights_excluded",),
        now=START,
    )

    day = ledger.summary(days=1, now=START + timedelta(hours=1))
    week = ledger.summary(days=7, now=START + timedelta(hours=1))

    assert day.binding_reason == "rights_excluded"
    assert day.total_runs == 1
    assert week.total_runs == 2


def test_an_empty_ledger_reports_nothing_rather_than_dividing_by_zero(
    tmp_path: Path,
) -> None:
    summary = _ledger(tmp_path).summary(days=1, now=START)

    assert summary.total_runs == 0
    assert summary.barren_share == 0.0
    assert summary.binding_reason is None


def test_one_run_cannot_flood_the_rollup(tmp_path: Path) -> None:
    """A pathological log must not be able to outweigh a hundred real runs."""

    ledger = _ledger(tmp_path)
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=tuple(f"code_{index}" for index in range(200)),
        now=START,
    )

    summary = ledger.summary(days=1, now=START + timedelta(hours=1))

    assert len(summary.reasons) <= 12
    assert all(reason.runs == 1 for reason in summary.reasons)


def test_the_ledger_has_nowhere_to_put_a_source_identifier(tmp_path: Path) -> None:
    """It is a diagnostics file, so it must stay safe to read and keep.

    Asserted on the schema rather than on stored bytes: a column that cannot
    exist cannot leak a URL or a handle on some future code path.
    """

    import sqlite3

    ledger = _ledger(tmp_path)
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("view_floor",),
        now=START,
    )

    connection = sqlite3.connect(ledger.path)
    try:
        columns = {
            table: {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            for table in ("discovery_runs", "discovery_run_reasons")
        }
    finally:
        connection.close()

    assert columns["discovery_runs"] == {
        "id",
        "observed_at",
        "route",
        "exit_code",
        "found_candidate",
    }
    # candidate_count is a tally, so it carries no more about a source than the
    # code beside it does.
    assert columns["discovery_run_reasons"] == {
        "run_id",
        "observed_at",
        "reason_code",
        "candidate_count",
    }

    # A code longer than the bound is truncated rather than stored whole, so a
    # log line accidentally passed as a code cannot smuggle content in.
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("x" * 500,),
        now=START,
    )
    summary = ledger.summary(days=1, now=START + timedelta(hours=1))
    assert max(len(reason.reason_code) for reason in summary.reasons) <= 64


def test_a_gate_in_fewer_runs_still_binds_if_it_drops_more(tmp_path: Path) -> None:
    """Gates fire together, so how many runs mention one says little.

    Every barren run in the real ledger recorded the same three codes. Reading
    that as a ranking put the view floor first because it appeared in one more
    run, when the question is which gate is actually removing the candidates.
    """

    ledger = _ledger(tmp_path)
    for index in range(10):
        ledger.record(
            route="tiktok_to_youtube",
            exit_code=20,
            found_candidate=False,
            reason_codes=(("view_floor", 1), ("technical_quality", 12)),
            now=START + timedelta(minutes=15 * index),
        )

    summary = ledger.summary(days=1, now=START + timedelta(hours=6))

    assert summary.binding_reason == "technical_quality"
    by_code = {reason.reason_code: reason for reason in summary.reasons}
    assert by_code["technical_quality"].candidates == 120
    assert by_code["view_floor"].candidates == 10
    # Both fired in every run, which is exactly why run counts cannot separate them.
    assert by_code["technical_quality"].runs == by_code["view_floor"].runs == 10


def test_a_bare_code_still_records_without_a_count(tmp_path: Path) -> None:
    """Callers that do not count must keep working and read as one apiece."""

    ledger = _ledger(tmp_path)
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("provider_unavailable",),
        now=START,
    )

    summary = ledger.summary(days=1, now=START + timedelta(hours=1))

    assert summary.reasons[0].reason_code == "provider_unavailable"
    assert summary.reasons[0].candidates == 1


def test_a_ledger_written_before_counting_still_opens(tmp_path: Path) -> None:
    """The live ledger already holds rows with no count column."""

    import sqlite3

    ledger = _ledger(tmp_path)
    ledger.record(
        route="tiktok_to_youtube",
        exit_code=20,
        found_candidate=False,
        reason_codes=("view_floor",),
        now=START,
    )
    with sqlite3.connect(ledger.path) as connection:
        connection.execute(
            "ALTER TABLE discovery_run_reasons DROP COLUMN candidate_count"
        )

    reopened = _ledger(tmp_path)
    summary = reopened.summary(days=1, now=START + timedelta(hours=1))

    assert summary.reasons[0].reason_code == "view_floor"
    assert summary.reasons[0].candidates == 1
