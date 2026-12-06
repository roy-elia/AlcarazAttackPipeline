from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from config import Settings
from models import Platform, SourceVideoAsset, VideoEditClip
from services import rally_selector as rs

ACCOUNT = "example_creator_b_0"


def _source(account: str = ACCOUNT) -> SourceVideoAsset:
    return SourceVideoAsset(
        platform=Platform.TIKTOK,
        origin_account=account,
        video_url=f"https://www.tiktok.com/@{account}/video/7564008762403589398",
        source_id="7564008762403589398",
        view_count=100,
        comment_count=10,
        save_count=5,
        audio_id="a",
        raw_transcript="Highlights.",
    )


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "source_rights_confirmed": True,
        "approved_source_accounts": [ACCOUNT],
    }
    values.update(overrides)
    return Settings(**values, _env_file=None)


class _Ledger:
    def __init__(self, grant: object | None) -> None:
        self.grant = grant
        self.calls: list[dict[str, Any]] = []

    def active_grant_for(self, **kwargs: Any) -> object | None:
        self.calls.append(kwargs)
        return self.grant


def _timeline(duration: float, shots: list[tuple[float, float]]) -> rs.FootageTimeline:
    """Cuts at every listed boundary; gaps are filled with 3 s crowd/close-up shots."""
    cuts = {t for a, b in shots for t in (a, b) if 0 < t < duration}
    edges = [0.0, *sorted(cuts), duration]
    covered = [(a, b) for a, b in shots]
    for a, b in zip(edges, edges[1:]):
        if not any(sa <= a and b <= sb for sa, sb in covered):
            t = a + 3.0
            while t < b - 0.5:
                cuts.add(round(t, 3))
                t += 3.0
    cuts = sorted(cuts)
    return rs.FootageTimeline(duration_sec=duration, cuts_sec=tuple(cuts))


# Shaped like the Vienna 2026 final highlight: a 24.6 s rally at 40% with a
# 3.5 s close-up straight after it, other rallies, and a trophy shot at 97%.
VIENNA = _timeline(
    486.0,
    [
        (30.0, 47.0), (47.0, 50.0),          # first-half rally, 17 s
        (110.2, 121.2),                      # 11 s rally
        (193.12, 217.72), (217.72, 221.2),   # anchor rally + immediate close-up
        (221.2, 236.0),                      # next point (rally)
        (300.0, 314.0), (314.0, 316.0),      # second-half rally, 14 s
        (460.0, 472.44), (472.44, 477.08),   # last rally, then the trophy
    ],
)


def _never(_path: Path) -> rs.FootageTimeline:
    raise AssertionError("footage must not be analysed without rights")


@pytest.mark.parametrize(
    ("settings", "ledger", "account"),
    [
        (_settings(source_rights_confirmed=False), _Ledger(object()), ACCOUNT),
        (_settings(), _Ledger(object()), "someone_else"),
        (_settings(), _Ledger(None), ACCOUNT),
        (_settings(), None, ACCOUNT),
    ],
)
def test_unlicensed_source_is_refused_before_any_analysis(
    settings: Settings, ledger: _Ledger | None, account: str
) -> None:
    with pytest.raises(rs.RightsRefused):
        rs.select_cut_plan(
            _source(account),
            Path("unused.mp4"),
            settings=settings,
            rights_ledger=ledger,
            destination_platform=Platform.YOUTUBE_SHORTS,
            analyse=_never,
        )


def test_rights_check_names_the_exact_route() -> None:
    ledger = _Ledger(object())
    rs.select_cut_plan(
        _source(),
        Path("f.mp4"),
        settings=_settings(),
        rights_ledger=ledger,
        destination_platform=Platform.YOUTUBE_SHORTS,
        analyse=lambda _p: VIENNA,
    )
    call = ledger.calls[0]
    assert call["source_account"] == ACCOUNT
    assert call["source_platform"] is Platform.TIKTOK
    assert call["destination_platform"] is Platform.YOUTUBE_SHORTS


def test_plan_anchors_the_full_rally_from_the_serve_and_ends_on_the_trophy() -> None:
    plan = rs.plan_from_timeline("vienna", VIENNA)
    anchor = plan.clips[plan.anchor_index]
    # From the serve (0.3 s after the cut), real speed, through the close-up.
    assert anchor.start_time == pytest.approx(193.42)
    assert anchor.end_time == pytest.approx(221.2)
    assert anchor.playback_rate == 1.0
    # Ending: the trophy shot from the final stretch, slowed, 2.5 s or less on screen.
    ending = plan.clips[-1]
    assert ending.start_time == pytest.approx(472.44)
    assert ending.playback_rate == rs.ENDING_SLOWMO_RATE
    assert ending.duration_seconds <= rs.ENDING_SLOWMO_OUTPUT_SEC + 0.01
    # Source order, no cold open, inside the pipeline's length window.
    starts = [c.start_time for c in plan.clips]
    assert starts == sorted(starts) and not plan.cold_open
    assert rs.MIN_TARGET_RENDER_SECONDS <= plan.total_seconds <= rs.MAX_TARGET_RENDER_SECONDS
    assert len(plan.clips) <= rs.MAX_MOMENTS
    # No slow motion anywhere but the ending.
    assert all(c.playback_rate == 1.0 for c in plan.clips[:-1])


def test_second_half_rally_beats_an_equal_first_half_one() -> None:
    timeline = _timeline(600.0, [(60.0, 84.0), (84.0, 86.0), (400.0, 424.0), (424.0, 426.0)])
    plan = rs.plan_from_timeline("x", timeline)
    assert plan.clips[plan.anchor_index].start_time == pytest.approx(400.3)
    assert plan.anchor_position == pytest.approx(400 / 600, abs=1e-3)


def test_anchor_stops_at_the_cut_when_the_next_point_follows() -> None:
    timeline = _timeline(300.0, [(100.0, 124.0), (124.0, 140.0)])
    plan = rs.plan_from_timeline("x", timeline)
    anchor = plan.clips[plan.anchor_index]
    assert anchor.end_time == pytest.approx(124.0)  # never into the next serve


def test_cold_open_moves_the_ending_to_the_front() -> None:
    plan = rs.plan_from_timeline("vienna", VIENNA, cold_open=True)
    assert plan.cold_open and plan.anchor_index == 1
    opener = plan.clips[0]
    assert opener.start_time == pytest.approx(472.44)
    assert opener.duration_seconds <= rs.COLD_OPEN_MAX_SEC
    assert plan.clips[1:] == sorted(plan.clips[1:], key=lambda c: c.start_time)


def test_short_anchor_gets_one_supporting_point_in_source_order() -> None:
    timeline = _timeline(
        500.0, [(50.0, 63.0), (200.0, 214.0), (214.0, 216.0), (480.0, 483.0)]
    )
    plan = rs.plan_from_timeline("x", timeline)
    assert len(plan.clips) == 3
    support = plan.clips[0]
    assert support.start_time == pytest.approx(63.0 - rs.SUPPORT_SEC)
    assert [c.start_time for c in plan.clips] == sorted(c.start_time for c in plan.clips)


def test_footage_without_a_long_rally_is_refused() -> None:
    timeline = _timeline(200.0, [(10.0, 18.0), (40.0, 49.0)])
    with pytest.raises(rs.RallySelectorError, match="no rally"):
        rs.plan_from_timeline("x", timeline)


def test_length_ceiling_is_bounded() -> None:
    for bad in (10.0, 60.0):
        with pytest.raises(rs.RallySelectorError, match="maximum length"):
            rs.select_cut_plan(
                _source(),
                Path("f.mp4"),
                settings=_settings(),
                rights_ledger=_Ledger(object()),
                destination_platform=Platform.YOUTUBE_SHORTS,
                max_total_sec=bad,
                analyse=lambda _p: VIENNA,
            )


def test_stakes_label_only_from_grounded_phrases() -> None:
    assert rs.stakes_label(["event:onscreen Match point saved at 5-6"]) == "MATCH POINT"
    assert rs.stakes_label(["Championship point for the title"]) == "CHAMPIONSHIP POINT"
    assert rs.stakes_label(["a pointless match"]) is None
    assert rs.stakes_label([]) is None
    plan = rs.plan_from_timeline("vienna", VIENNA, grounded_terms=["break point down"])
    assert plan.stakes_label == "BREAK POINT"


def test_cut_plan_rejects_free_text_labels_and_slowed_anchor() -> None:
    clip = VideoEditClip(start_time=0, end_time=25)
    with pytest.raises(ValidationError):
        rs.CutPlan(source_id="x", clips=[clip], anchor_index=0, stakes_label="INSANE!!",
                   total_seconds=25, anchor_position=0.5)
    slow = VideoEditClip(start_time=0, end_time=12.5, playback_rate=0.5)
    with pytest.raises(ValidationError):
        rs.CutPlan(source_id="x", clips=[slow], anchor_index=0, total_seconds=25, anchor_position=0.5)


# ------------------------------------------------- wiring into long-source mining
def _analysis_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "mock_mode": True,
        "source_cache_dir": tmp_path / "sources",
        "source_analysis_cache_dir": tmp_path / "analysis-cache",
        "source_segment_mining_enabled": True,
        "source_segment_max_duration_seconds": 720,
        "source_rally_selection_enabled": True,
        "source_rights_confirmed": True,
        "approved_source_accounts": [ACCOUNT],
    }
    values.update(overrides)
    return Settings(**values, _env_file=None)


async def _anchor(tmp_path: Path, ledger: _Ledger | None, **overrides: Any):
    from services.media_analysis import SourceMediaAnalysisService

    service = SourceMediaAnalysisService(settings=_analysis_settings(tmp_path, **overrides))
    if ledger is not None:
        service.configure_rally_selection(ledger, Platform.YOUTUBE_SHORTS)
    window = service._rally_anchor_window(
        _source(),
        duration=VIENNA.duration_sec,
        motion_samples=[(t, 5.0) for t in range(0, 486, 2)],
        audio_samples=[],
        scene_change_times=list(VIENNA.cuts_sec),
        ranked=[],
    )
    await service.aclose()
    return window


@pytest.mark.asyncio
async def test_licensed_long_source_offers_the_anchor_rally_as_a_window(tmp_path: Path) -> None:
    window = await _anchor(tmp_path, _Ledger(object()))
    assert window is not None
    assert window.start_time == pytest.approx(193.42) and window.end_time == pytest.approx(221.2)
    assert window.scene_change_count == 1  # the broadcast close-up kept after the point


@pytest.mark.asyncio
async def test_unlicensed_source_gets_no_rally_window_and_no_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_a: Any, **_k: Any) -> None:
        raise AssertionError("an unlicensed source must not be planned")

    monkeypatch.setattr(rs, "plan_from_timeline", never)
    assert await _anchor(tmp_path, _Ledger(None)) is None
    assert await _anchor(tmp_path, _Ledger(object()), approved_source_accounts=[]) is None


@pytest.mark.asyncio
async def test_picker_off_or_unconfigured_changes_nothing(tmp_path: Path) -> None:
    assert await _anchor(tmp_path, None) is None
    assert await _anchor(tmp_path, _Ledger(object()), source_rally_selection_enabled=False) is None


def test_rally_selection_requires_segment_mining() -> None:
    with pytest.raises(ValidationError, match="SOURCE_SEGMENT_MINING_ENABLED"):
        Settings(source_rally_selection_enabled=True, source_segment_mining_enabled=False, _env_file=None)


def test_toggling_the_picker_invalidates_cached_window_choices(tmp_path: Path) -> None:
    from services import media_analysis_cache as cache

    fingerprints = [
        cache._analysis_settings_fingerprint(
            _analysis_settings(tmp_path, source_rally_selection_enabled=flag)
        )
        for flag in (True, False)
    ]
    assert fingerprints[0] != fingerprints[1]
