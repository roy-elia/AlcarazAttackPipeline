"""Watermark policy fingerprints follow exact code and template inputs."""

import services.watermark_policy as watermark_policy

from config import Settings
from services.watermark_policy import (
    watermark_repair_policy_fingerprint,
    watermark_scan_policy_fingerprint,
)


def test_scan_policy_changes_with_template_bytes(tmp_path) -> None:
    template = tmp_path / "creator.wmtemplate.pgm"
    template.write_bytes(b"first")
    first = watermark_scan_policy_fingerprint(
        detector_version="v1",
        detector_parameters={"threshold": 0.6},
        template_paths=(template,),
    )

    template.write_bytes(b"second")
    second = watermark_scan_policy_fingerprint(
        detector_version="v1",
        detector_parameters={"threshold": 0.6},
        template_paths=(template,),
    )

    assert first != second


def test_scan_policy_changes_with_detector_implementation_bytes(
    tmp_path,
    monkeypatch,
) -> None:
    implementation = tmp_path / "detector.py"
    implementation.write_bytes(b"first")
    monkeypatch.setattr(
        watermark_policy,
        "_SCAN_IMPLEMENTATION_FILES",
        (implementation,),
    )
    first = watermark_scan_policy_fingerprint(
        detector_version="v1",
        detector_parameters={"threshold": 0.6},
        template_paths=(),
    )

    implementation.write_bytes(b"second")
    second = watermark_scan_policy_fingerprint(
        detector_version="v1",
        detector_parameters={"threshold": 0.6},
        template_paths=(),
    )

    assert first != second


def test_repair_policy_changes_with_runtime_settings(tmp_path) -> None:
    templates = tmp_path / "templates"
    templates.mkdir()
    base = Settings(
        mock_mode=True,
        source_watermark_template_dir=templates,
        clean_plate_workers=4,
        _env_file=None,
    )
    changed = base.model_copy(update={"clean_plate_workers": 2})

    assert watermark_repair_policy_fingerprint(
        base
    ) != watermark_repair_policy_fingerprint(changed)
