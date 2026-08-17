"""Move the edit off the mark instead of painting over it.

Repairing a mark that sits on live footage cannot be clean: the mask is a
bounding rectangle, so co-located content - a broadcast scoreboard, in the
measured case - is erased with the mark and replaced by whatever the model
invents. Trimming past a mark is exact, because those frames never carried it.

So when the detector finds a mark inside the window the edit uses, the first
question is not "how well can this be repaired" but "is there a clean stretch
nearby". Only what was actually scanned counts as clean; unscanned footage is
unknown, not safe.
"""

from __future__ import annotations

from services.watermark_avoidance import clean_window_offset


def test_no_marks_needs_no_shift() -> None:
    assert clean_window_offset(
        clips=[(10.0, 40.0)], marked=[], scanned=(0.0, 120.0)
    ) == 0.0


def test_a_clip_clear_of_the_marks_is_left_where_the_strategist_put_it() -> None:
    """The chosen moment is an editorial decision; only a mark overrides it."""

    assert clean_window_offset(
        clips=[(60.0, 90.0)], marked=[(10.0, 15.0)], scanned=(0.0, 120.0)
    ) == 0.0


def test_the_edit_shifts_clear_of_a_mark_it_overlaps() -> None:
    offset = clean_window_offset(
        clips=[(10.0, 40.0)], marked=[(12.0, 15.0)], scanned=(0.0, 120.0)
    )

    assert offset is not None
    start, end = 10.0 + offset, 40.0 + offset
    assert not (start < 15.0 and 12.0 < end), "still overlaps the mark"
    assert 0.0 <= start and end <= 120.0


def test_the_smallest_shift_wins_so_the_moment_moves_least() -> None:
    """A clip can escape a mark forwards or backwards; take the nearer one."""

    offset = clean_window_offset(
        clips=[(20.0, 50.0)], marked=[(18.0, 22.0)], scanned=(0.0, 200.0)
    )

    assert offset is not None
    # Backwards is 4s of movement here, forwards is 2s.
    assert abs(offset) <= 4.0


def test_the_shift_never_leaves_the_scanned_range() -> None:
    """Unscanned footage is unknown, not clean - it may carry the same mark."""

    offset = clean_window_offset(
        clips=[(10.0, 40.0)], marked=[(12.0, 15.0)], scanned=(0.0, 45.0)
    )

    if offset is not None:
        assert 10.0 + offset >= 0.0
        assert 40.0 + offset <= 45.0


def test_a_multi_clip_edit_keeps_its_internal_timing() -> None:
    """Clips are shifted together; the edit's structure is not the problem."""

    clips = [(10.0, 20.0), (25.0, 40.0)]
    offset = clean_window_offset(
        clips=clips, marked=[(15.0, 17.0)], scanned=(0.0, 200.0)
    )

    assert offset is not None
    shifted = [(s + offset, e + offset) for s, e in clips]
    assert shifted[1][0] - shifted[0][1] == 5.0
    for start, end in shifted:
        assert not (start < 17.0 and 15.0 < end)


def test_no_room_reports_none_rather_than_a_bad_window() -> None:
    """A source with no clean stretch has to say so, so the caller can decide.

    Silently returning the least-bad offset would put the mark back in the edit
    while claiming it had been avoided.
    """

    assert (
        clean_window_offset(
            clips=[(0.0, 30.0)], marked=[(0.0, 35.0)], scanned=(0.0, 35.0)
        )
        is None
    )


def test_a_mark_spanning_everything_scanned_reports_none() -> None:
    assert (
        clean_window_offset(
            clips=[(5.0, 20.0)], marked=[(0.0, 60.0)], scanned=(0.0, 60.0)
        )
        is None
    )
