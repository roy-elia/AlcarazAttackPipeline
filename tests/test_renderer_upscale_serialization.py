"""The upscale must not run while another route is rendering.

The rescue is a ~12 minute Real-ESRGAN pass on the same 16GB box the renderer
runs on. It used to sit outside `_remotion_lock`, which is taken only around
the Remotion invocation, so one route could be upscaling while the other held
the lock and rendered. Remotion's timeout is measured on the Remotion call
alone, so the rescue never blew its own budget - it blew the *other* route's,
and the render that died was the one doing no expensive work at all.

Asserted structurally because the property is lexical: no unit test observes
two pipeline processes contending, and a comment saying "hold the lock here"
is exactly what was there before.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import services.renderer as renderer_module

_SOURCE = Path(inspect.getsourcefile(renderer_module) or "").read_text(
    encoding="utf-8"
)
_TREE = ast.parse(_SOURCE)


def _render_video() -> ast.AsyncFunctionDef:
    for node in ast.walk(_TREE):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "render_video":
            return node
    raise AssertionError("render_video not found in services/renderer.py")


def _is_remotion_lock(item: ast.withitem) -> bool:
    call = item.context_expr
    return (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "_remotion_lock"
    )


def _lock_line_ranges(function: ast.AST) -> list[range]:
    ranges: list[range] = []
    for node in ast.walk(function):
        if isinstance(node, ast.AsyncWith) and any(
            _is_remotion_lock(item) for item in node.items
        ):
            ranges.append(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return ranges


def _call_lines(function: ast.AST, attr: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == attr
    ]


def _rescue_call_lines(function: ast.AST) -> list[int]:
    return _call_lines(function, "rescue")


def test_the_watermark_scan_runs_inside_the_render_lock() -> None:
    """The largest single cause of lost renders, and it ran unserialized.

    `_scan_source_watermark_regions` is an ffmpeg per-pixel mask pass over the
    whole frame on a 120s budget, and it is the *first* expensive step - it ran
    before the lock was taken at all. Two routes reaching it together each blew
    the budget: 11 of 24 render failures to date are this scan timing out,
    against 8 for the Remotion render everyone assumed was the problem.

    Measured on 2026-08-17: two threads overlapping 10:30-10:42, both scanning
    at once, both timing out, twice each.
    """

    function = _render_video()
    scan_lines = _call_lines(function, "_scan_source_watermark_regions")
    assert scan_lines, "no watermark scan call found inside render_video"

    lock_ranges = _lock_line_ranges(function)
    assert lock_ranges, "render_video takes no _remotion_lock at all"

    for line in scan_lines:
        assert any(line in span for span in lock_ranges), (
            f"the watermark scan at services/renderer.py:{line} runs outside "
            "_remotion_lock, so two routes can blow its budget at each other"
        )


def test_the_upscale_runs_inside_the_render_lock() -> None:
    function = _render_video()
    rescue_lines = _rescue_call_lines(function)
    assert rescue_lines, "no upscale rescue call found inside render_video"

    lock_ranges = _lock_line_ranges(function)
    assert lock_ranges, "render_video takes no _remotion_lock at all"

    for line in rescue_lines:
        assert any(line in span for span in lock_ranges), (
            f"the upscale at services/renderer.py:{line} runs outside "
            "_remotion_lock, so it can starve another route's render"
        )


def test_the_remotion_invocation_is_still_serialized() -> None:
    """Widening the lock must not accidentally drop what it already covered."""

    function = _render_video()
    lock_ranges = _lock_line_ranges(function)
    invoke_lines = [
        node.lineno
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_invoke_remotion"
    ]
    assert invoke_lines, "no _invoke_remotion call found inside render_video"
    for line in invoke_lines:
        assert any(line in span for span in lock_ranges), (
            f"_invoke_remotion at services/renderer.py:{line} is no longer "
            "inside _remotion_lock"
        )
