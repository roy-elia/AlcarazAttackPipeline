"""Choose a clean stretch of source rather than repairing a marked one.

Repair over live footage cannot be made clean. The inpainting mask is a
bounding rectangle, so whatever shares the box with the mark - a broadcast
scoreboard, in the measured case - is erased alongside it and replaced by
invented pixels. Trimming past a mark has no such cost: those frames never
carried it, so there is nothing to reconstruct and nothing to smear.

This module answers the one question that decides between the two: given the
marks the detector actually found, is there a nearby stretch the same edit
would fit into cleanly? It is deliberately free of I/O and of renderer types so
the rule can be exercised directly.

Only scanned footage counts as clean. Footage outside the scanned range is
unknown - the detector narrows its window to what the edit uses precisely
because scanning more does not fit the time budget - and treating unknown as
safe would move the edit onto a mark nobody looked for.
"""

from __future__ import annotations

from collections.abc import Sequence

#: Granularity of the offsets considered, in seconds. The detector samples at
#: 4fps, so finer steps would claim a precision the marks are not known to.
_STEP_SECONDS = 0.25


def _overlaps(
    start: float,
    end: float,
    marked: Sequence[tuple[float, float]],
) -> bool:
    return any(start < mark_end and mark_start < end for mark_start, mark_end in marked)


def clean_window_offset(
    *,
    clips: Sequence[tuple[float, float]],
    marked: Sequence[tuple[float, float]],
    scanned: tuple[float, float],
) -> float | None:
    """The smallest shift that clears every clip of every mark, or ``None``.

    Every clip moves by the same offset, so the edit's internal timing - the
    gaps the strategist chose between blocks - is preserved exactly. The
    smallest workable shift wins, because the window it starts from is an
    editorial decision and a mark is the only reason to overrule it.

    ``None`` means there is no clean stretch in what was scanned. That is a
    real answer and the caller must handle it: returning the least-bad offset
    would put the mark back into the edit while reporting it avoided.
    """

    if not clips:
        return None
    if not marked:
        return 0.0

    span_start = min(start for start, _ in clips)
    span_end = max(end for _, end in clips)
    scan_start, scan_end = scanned
    if span_end <= span_start or scan_end <= scan_start:
        return None
    if span_end - span_start > scan_end - scan_start:
        # The edit is longer than the footage anyone looked at; no shift of it
        # can be known to be clean.
        return None

    if not _overlaps(span_start, span_end, marked) and (
        scan_start <= span_start and span_end <= scan_end
    ):
        return 0.0

    # Offsets are tried nearest-first in both directions, so the first that
    # works is the least disturbance to the chosen moment.
    earliest = scan_start - span_start
    latest = scan_end - span_end
    if latest < earliest:
        return None

    steps = int((latest - earliest) / _STEP_SECONDS) + 1
    candidates = sorted(
        (earliest + index * _STEP_SECONDS for index in range(steps)),
        key=lambda offset: (abs(offset), offset),
    )
    # The exact bound is worth trying even when the grid steps past it.
    for offset in (*candidates, latest):
        if offset < earliest or offset > latest:
            continue
        if any(_overlaps(start + offset, end + offset, marked) for start, end in clips):
            continue
        return offset
    return None
