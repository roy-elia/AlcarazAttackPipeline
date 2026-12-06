from __future__ import annotations

import json

import pytest

from services import follow_crop as fc

W, H = 64, 36


def blank(value: int = 20) -> bytearray:
    return bytearray([value] * (W * H))


def with_blob(frame: bytearray, x0: int, size: int = 4, value: int = 230) -> bytes:
    out = bytearray(frame)
    for y in range(H // 2 - size // 2, H // 2 + size // 2):
        for x in range(max(0, x0), min(W, x0 + size)):
            out[y * W + x] = value
    return bytes(out)


def textured(offset: int) -> bytes:
    """A vertical-stripe court texture shifted right by ``offset`` pixels."""
    out = bytearray(W * H)
    for y in range(H):
        for x in range(W):
            out[y * W + x] = 200 if ((x - offset) // 3) % 4 == 0 else 40
    return bytes(out)


SOURCE_16_9 = fc.SourceInfo(width=1920, height=1080, duration_sec=4.0)


def test_crop_width_fraction_for_wide_and_tall_sources() -> None:
    # 16:9 source: 4:5 window at full height is 864 of 1920 px.
    assert fc.crop_width_fraction(1920, 1080, 1.0) == pytest.approx(864 / 1920)
    # 3:4 source: window is full width, so no room to pan without zoom.
    assert fc.crop_width_fraction(1080, 1440, 1.0) == pytest.approx(1.0)
    assert fc.crop_width_fraction(1080, 1440, 1.25) == pytest.approx(0.8)


def test_clamp_centre_keeps_window_inside_source() -> None:
    assert fc.clamp_centre(0.0, 0.4) == pytest.approx(0.2)
    assert fc.clamp_centre(1.0, 0.4) == pytest.approx(0.8)
    assert fc.clamp_centre(0.5, 0.4) == pytest.approx(0.5)


def test_motion_sample_finds_moving_blob() -> None:
    prev = with_blob(blank(), 10)
    cur = with_blob(blank(), 14)
    centroid, confidence = fc.motion_sample(prev, cur, W, H, width_fraction=0.4)
    assert centroid is not None
    assert 10 / W < centroid < 18 / W
    assert confidence > 0.8


def test_window_that_misses_half_the_motion_is_half_trusted() -> None:
    prev = blank()
    cur = bytearray(with_blob(with_blob(blank(), 2), 58))  # two players, far apart
    _, narrow = fc.motion_sample(bytes(prev), bytes(cur), W, H, width_fraction=0.3)
    _, wide = fc.motion_sample(bytes(prev), bytes(cur), W, H, width_fraction=1.0)
    assert 0.2 < narrow < 0.4  # holds one of two subjects: half the motion, scaled for chance
    assert wide == 1.0


def test_static_frames_have_no_confidence() -> None:
    frame = with_blob(blank(), 20)
    centroid, confidence = fc.motion_sample(frame, frame, W, H)
    assert centroid is None
    assert confidence == 0.0


def test_whole_frame_change_is_untrusted() -> None:
    centroid, confidence = fc.motion_sample(bytes(blank(10)), bytes(blank(240)), W, H)
    assert confidence == 0.0


def test_estimate_shift_recovers_camera_pan() -> None:
    prev = fc.column_profile(textured(0), W, H)
    cur = fc.column_profile(textured(2), W, H)
    assert fc.estimate_shift(prev, cur) == 2
    assert fc.estimate_shift(prev, prev) == 0


def test_moving_subject_on_plain_court_is_not_read_as_pan() -> None:
    prev = fc.column_profile(with_blob(blank(), 10), W, H)
    cur = fc.column_profile(with_blob(blank(), 11), W, H)
    assert fc.estimate_shift(prev, cur) == 0


def test_pan_compensation_removes_background_motion() -> None:
    prev, cur = textured(0), textured(2)
    _, uncompensated = fc.motion_sample(prev, cur, W, H, shift=0)
    _, compensated = fc.motion_sample(prev, cur, W, H, shift=2)
    assert uncompensated == 0.0  # the whole court "moves": a pan, not a subject
    assert compensated == 0.0  # and after compensation nothing moves at all


def test_smoothing_respects_dead_zone_and_speed_limit() -> None:
    fps = 10.0
    raw = [0.5] * 12 + [0.9] * 30
    conf = [1.0] * len(raw)
    centres = fc.smooth_centres(raw, conf, fps, width_fraction=0.4)
    steps = [abs(b - a) for a, b in zip(centres, centres[1:])]
    assert max(steps) <= fc.MAX_PAN_PER_SECOND / fps + 1e-9
    assert centres[0] == pytest.approx(0.5)
    assert centres[-1] <= 0.8 + 1e-9  # clamped so the window stays inside
    assert centres[-1] > 0.75


def test_pans_ease_in_under_the_acceleration_cap() -> None:
    fps = 10.0
    raw = [0.3] * 12 + [0.7] * 30
    centres = fc.smooth_centres(raw, [1.0] * len(raw), fps, width_fraction=0.4)
    velocities = [(b - a) * fps for a, b in zip(centres, centres[1:])]
    accels = [abs(b - a) * fps for a, b in zip(velocities, velocities[1:])]
    assert max(accels) <= fc.MAX_PAN_ACCEL + 1e-6
    moving = [v for v in velocities if v > 1e-9]
    assert moving[0] < moving[3]  # starts slowly, then speeds up


def test_faster_pan_reaches_a_far_target_within_a_second() -> None:
    fps = 10.0
    raw = [0.25] * 12 + [0.75] * 20
    centres = fc.smooth_centres(raw, [1.0] * len(raw), fps, width_fraction=0.4)
    # Target 0.75 sits inside the clamp (0.2..0.8); within ~1 s of the switch it is nearly there.
    assert centres[12 + 10] > 0.65


def test_opening_crop_is_the_median_of_the_first_second() -> None:
    raw = [None, 0.2, 0.7, 0.72, 0.71, 0.69, 0.7, 0.68, 0.7, 0.71, 0.7, 0.4]
    conf = [0.0] + [1.0] * 11
    assert fc.initial_centre(raw, conf, 10.0) == pytest.approx(0.7)
    centres = fc.smooth_centres(raw, conf, 10.0, width_fraction=0.4)
    assert centres[0] == pytest.approx(0.7)  # no ease-out from a clamp edge


def test_opening_crop_defaults_to_middle_without_trusted_motion() -> None:
    assert fc.initial_centre([None, 0.9], [0.0, 0.1], 10.0) == 0.5


def test_small_jitter_inside_dead_zone_does_not_move_crop() -> None:
    raw = [0.5, 0.52, 0.48, 0.51, 0.49] * 4
    centres = fc.smooth_centres(raw, [1.0] * len(raw), 10.0, width_fraction=0.4)
    assert all(c == pytest.approx(0.5) for c in centres)


def test_letterbox_spans_fold_short_runs() -> None:
    fps = 10.0
    conf = [0.9] * 30 + [0.0] * 3 + [0.9] * 30 + [0.0] * 25
    flags = fc.letterbox_spans(conf, fps)
    assert not any(flags[:55])  # the 0.3 s dip is too short to switch modes
    assert all(flags[-10:])


def test_build_track_follows_blob_and_reports_confidence() -> None:
    frames = [with_blob(blank(), 8 + 1 * i) for i in range(40)]
    track = fc.build_track(frames, W, H, SOURCE_16_9, sample_fps=10.0)
    assert track.confidence > 0.7
    assert track.follow_fraction == 1.0
    assert track.keyframes[0].t == 0.0
    assert track.keyframes[-1].t == pytest.approx(3.9)
    # Moved right with the blob, within the clamp.
    assert track.keyframes[-1].cx > track.keyframes[0].cx
    assert all(fc.crop_width_fraction(1920, 1080, 1.0) / 2 - 1e-9 <= k.cx for k in track.keyframes)


def test_build_track_letterboxes_static_source() -> None:
    frames = [with_blob(blank(), 30)] * 30
    track = fc.build_track(frames, W, H, SOURCE_16_9, sample_fps=10.0)
    assert track.confidence == 0.0
    assert all(k.letterbox for k in track.keyframes)


def test_build_track_letterboxes_when_crop_has_no_room() -> None:
    frames = [with_blob(blank(), 8 + i) for i in range(20)]
    tall = fc.SourceInfo(width=1080, height=1440, duration_sec=2.0)
    track = fc.build_track(frames, W, H, tall, sample_fps=10.0, zoom=1.0)
    assert all(k.letterbox for k in track.keyframes)


def test_build_track_rejects_wrong_frame_size() -> None:
    with pytest.raises(ValueError):
        fc.build_track([b"\x00" * 10], W, H, SOURCE_16_9)


def test_remotion_props_are_camel_case_and_minimal() -> None:
    frames = [with_blob(blank(), 8 + i) for i in range(10)]
    props = fc.build_track(frames, W, H, SOURCE_16_9).to_remotion()
    assert set(props) == {"zoom", "keyframes", "players"}
    assert set(props["keyframes"][0]) == {"t", "cx", "cy", "letterbox"}
    json.dumps(props)


def test_analysis_size_preserves_aspect_with_even_height() -> None:
    assert fc.analysis_size(fc.SourceInfo(width=1080, height=1440, duration_sec=1)) == (160, 214)
    assert fc.analysis_size(SOURCE_16_9) == (160, 90)


def test_crop_height_fraction_matches_band_aspect() -> None:
    # 3:4 source at 1.25x: 864x1080 window in 1080x1440.
    assert fc.crop_height_fraction(1080, 1440, 1.25) == pytest.approx(0.75)
    assert fc.crop_height_fraction(1920, 1080, 1.0) == pytest.approx(1.0)


def test_window_coverage_counts_points_inside_the_crop() -> None:
    points = [(10, 10), (50, 10), (10, 30)]
    # Window 0.5 wide and 0.5 tall centred at (0.25, 0.3) on a 64x36 grid: x 0..32, y ~1.8..19.8.
    assert fc.window_coverage(points, W, H, 0.25, 0.3, 0.5, 0.5) == pytest.approx(1 / 3)
    assert fc.window_coverage([], W, H, 0.5, 0.5, 0.5, 0.5) == 1.0


def test_vertical_centre_defaults_low_and_is_clamped_in_coverage() -> None:
    frames = [with_blob(blank(), 8 + i) for i in range(10)]
    track = fc.build_track(frames, W, H, SOURCE_16_9)
    assert all(k.cy == pytest.approx(fc.DEFAULT_CENTRE_Y) for k in track.keyframes)
    # A centre beyond the edge is clamped so the window stays inside the frame.
    assert fc.window_coverage([(0, 35)], W, H, 0.0, 1.0, 1.0, 0.5) == 1.0


def test_track_reports_coverage_of_followed_motion() -> None:
    frames = [with_blob(blank(), 8 + i) for i in range(40)]
    track = fc.build_track(frames, W, H, SOURCE_16_9, sample_fps=10.0, centre_y=0.5)
    assert track.coverage > 0.9
    assert 0 < track.full_coverage_share <= 1


def test_peak_motion_window_picks_the_burst_away_from_the_ends() -> None:
    fps = 10.0
    masses = [0.01] * 100
    for i in range(50, 65):
        masses[i] = 0.08  # the burst
    masses[5] = 0.9  # a spike inside the opening edge is ignored
    peak = fc.peak_motion_window(masses, [True] * 100, fps)
    assert peak is not None
    assert peak.start_sec == pytest.approx(5.0)
    assert peak.end_sec - peak.start_sec == pytest.approx(fc.SLOW_MO_WINDOW_SECONDS)


def test_peak_motion_window_skips_ineligible_spans() -> None:
    masses = [0.01] * 100
    for i in range(50, 65):
        masses[i] = 0.08
    eligible = [not 55 <= i < 60 for i in range(100)]
    peak = fc.peak_motion_window(masses, eligible, 10.0)
    assert peak is not None
    assert not (peak.start_sec < 6.0 and peak.end_sec > 5.5)


def test_peak_motion_window_none_when_clip_too_short() -> None:
    assert fc.peak_motion_window([0.05] * 40, [True] * 40, 10.0) is None


def blob_points(cx: int, cy: int, size: int = 3) -> list[tuple[int, int]]:
    return [(x, y) for x in range(cx - size, cx + size) for y in range(cy - size, cy + size)]


def test_player_position_finds_a_single_blob_in_its_half() -> None:
    points = blob_points(40, 28)
    found = fc.player_position(points, W, H, 16, H)
    assert found is not None
    assert found[0] == pytest.approx(40 / W, abs=0.03)
    assert found[1] == pytest.approx(28 / H, abs=0.05)
    assert fc.player_position(points, W, H, 4, 16) is None  # nothing in the far half


def test_player_position_is_unsure_when_motion_is_scattered() -> None:
    scattered = blob_points(6, 28, 2) + blob_points(32, 28, 2) + blob_points(58, 28, 2)
    assert fc.player_position(scattered, W, H, 16, H) is None


def test_player_position_is_unsure_with_too_little_motion() -> None:
    assert fc.player_position([(30, 30)], W, H, 16, H) is None


def test_track_players_holds_briefly_then_gives_up() -> None:
    seen = blob_points(40, 28)
    pixels = [seen] * 5 + [[]] * 10
    states = fc.track_players(pixels, W, H, 10.0, net_line=16 / H)
    assert states[4][0] is not None
    assert states[6][0] is not None  # within the 0.3 s hold
    assert states[9][0] is None  # gave up rather than guess
    assert all(far is None for _near, far in states)


def test_track_players_reports_both_halves() -> None:
    pixels = [blob_points(40, 28) + blob_points(20, 10)] * 3
    near, far = fc.track_players(pixels, W, H, 10.0, net_line=16 / H)[-1]
    assert near is not None and far is not None
    assert near[1] > far[1]


def test_remotion_props_include_players() -> None:
    frames = [with_blob(blank(), 8 + i) for i in range(10)]
    props = fc.build_track(frames, W, H, SOURCE_16_9).to_remotion()
    assert "players" in props
    assert set(props["players"][0]) == {"t", "near", "far"}
