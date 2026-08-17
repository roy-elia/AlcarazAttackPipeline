"""A cycle the machine cannot finish is better skipped than spent.

The expensive stages run 20+ minutes and die at the last step when the box is
saturated: three renders were lost that way on 2026-08-17, each after discovery,
rights, vision and the strategist had already been paid for.
"""

from __future__ import annotations

from pathlib import Path

from services.resource_preflight import (
    MachineResources,
    read_machine_resources,
    saturation_reason,
)


def test_a_healthy_machine_is_not_saturated() -> None:
    resources = MachineResources(free_disk_gb=60.0, load_per_core=0.8)

    assert (
        saturation_reason(resources, min_free_disk_gb=4.0, max_load_per_core=4.0)
        is None
    )


def test_a_nearly_full_disk_is_saturation() -> None:
    """Remotion and ffmpeg both need scratch space; without it the render dies."""

    resources = MachineResources(free_disk_gb=1.2, load_per_core=0.5)

    reason = saturation_reason(
        resources, min_free_disk_gb=4.0, max_load_per_core=4.0
    )

    assert reason is not None
    assert "disk" in reason
    assert "1.2" in reason


def test_a_saturated_processor_is_saturation() -> None:
    """The watermark scan has 3.9x headroom idle; a 4x slowdown erases it."""

    resources = MachineResources(free_disk_gb=60.0, load_per_core=5.5)

    reason = saturation_reason(
        resources, min_free_disk_gb=4.0, max_load_per_core=4.0
    )

    assert reason is not None
    assert "load" in reason


def test_disk_is_reported_before_load_when_both_are_bad() -> None:
    """Disk is unambiguous; load is a moving average that may already be easing."""

    resources = MachineResources(free_disk_gb=0.5, load_per_core=9.0)

    reason = saturation_reason(
        resources, min_free_disk_gb=4.0, max_load_per_core=4.0
    )

    assert reason is not None and "disk" in reason


def test_an_unmeasurable_machine_never_blocks_a_cycle() -> None:
    """Refusing to work because a probe failed would be worse than the problem."""

    assert (
        saturation_reason(None, min_free_disk_gb=4.0, max_load_per_core=4.0) is None
    )


def test_reading_a_real_machine_returns_plausible_numbers(tmp_path: Path) -> None:
    resources = read_machine_resources(tmp_path)

    assert resources is not None
    assert resources.free_disk_gb > 0
    assert resources.load_per_core >= 0


def test_reading_an_absent_path_does_not_raise() -> None:
    """A misconfigured runs dir must not become a crash in the pre-gate."""

    assert read_machine_resources(Path("/nonexistent-volume-xyz")) is None
