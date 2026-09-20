"""Static safety checks for the Oracle Always Free deployment."""

from __future__ import annotations

import subprocess
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = PROJECT_ROOT / "deploy" / "oracle-free"


def test_shell_scripts_parse() -> None:
    for name in ("bootstrap.sh", "install-service.sh"):
        result = subprocess.run(
            ["bash", "-n", str(DEPLOY_DIR / name)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr


def test_service_is_linux_bounded_and_matches_live_route() -> None:
    service = (DEPLOY_DIR / "alcaraz-attack-pipeline.service.in").read_text()

    assert "User=@@SERVICE_USER@@" in service
    assert "UMask=0077" in service
    assert "NoNewPrivileges=true" in service
    assert "SOURCE_CREATOR_TEXT_OCR_ENGINE=tesseract" in service
    assert "CLEAN_PLATE_WORKERS=1" in service
    assert "--route tiktok_to_youtube" in service
    assert "--accounts example_creator_d example_creator_b_0" in service
    assert "--backup-accounts example_creator_c" in service
    assert "--pipeline-timeout 5400" in service
    assert "TOKEN=" not in service
    assert "SECRET=" not in service


def test_installer_verifies_before_start_and_requires_explicit_cutover() -> None:
    installer = (DEPLOY_DIR / "install-service.sh").read_text()

    assert installer.index(" verify ") < installer.index("systemctl start")
    assert 'START_SERVICE=false' in installer
    assert 'if [[ "$START_SERVICE" == true ]]' in installer
    assert "SOURCE_CREATOR_TEXT_OCR_ENGINE=tesseract" in installer


def test_bootstrap_targets_free_arm_shape_constraints() -> None:
    bootstrap = (DEPLOY_DIR / "bootstrap.sh").read_text()

    assert '"$(uname -m)" != "aarch64"' in bootstrap
    assert 'NODE_VERSION="22.18.0"' in bootstrap
    assert "sha256sum --check --strict" in bootstrap
    assert 'npm --prefix "$PROJECT_ROOT/watermark"' in bootstrap
    assert "exec -- remotion browser ensure" in bootstrap
    assert "tesseract-ocr" in bootstrap
    assert "ollama pull qwen2.5:7b" in bootstrap
    assert "ollama pull qwen2.5vl:3b" in bootstrap
    assert 'SWAP_SIZE_GB="8"' in bootstrap
