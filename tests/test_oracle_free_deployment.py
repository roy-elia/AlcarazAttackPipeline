"""Static safety checks for the Oracle Always Free deployment."""

from __future__ import annotations

import subprocess
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = PROJECT_ROOT / "deploy" / "oracle-free"


def test_shell_scripts_parse() -> None:
    for name in ("bootstrap.sh", "install-service.sh", "verify.sh"):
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


def test_installer_never_enables_or_starts_the_unit() -> None:
    installer = (DEPLOY_DIR / "install-service.sh").read_text()
    commands = [
        line.strip()
        for line in installer.splitlines()
        if line.strip().startswith("systemctl ")
    ]

    # Enabling alone would start the unit on the next reboot.
    assert "systemctl daemon-reload" in commands
    assert not any(
        command.startswith(("systemctl enable", "systemctl start", "systemctl restart"))
        for command in commands
    )
    assert "--start" not in installer
    assert "SOURCE_CREATOR_TEXT_OCR_ENGINE=tesseract" in installer


def test_installer_requires_a_claimed_publisher_host_before_verifying() -> None:
    installer = (DEPLOY_DIR / "install-service.sh").read_text()

    status = installer.index("manage_publisher_host.py\" status")
    assert status < installer.index(" verify ")
    assert '"this_machine_publishes") is True' in installer


def test_env_template_is_linux_and_opt_in() -> None:
    template = (DEPLOY_DIR / "oracle.env.example").read_text()
    settings = {
        line.split("=", 1)[0]: line.split("=", 1)[1]
        for line in template.splitlines()
        if line and not line.startswith("#")
    }

    assert settings == {
        "SOURCE_CREATOR_TEXT_OCR_ENGINE": "tesseract",
        "TIKTOK_DOWNLOAD_IMPERSONATION_ENABLED": "false",
        "PUBLISHER_HOST_GUARD_OVERRIDE": "false",
    }
    assert "TOKEN" not in template.upper().replace("TIKTOK", "")


def test_runbook_orders_the_cutover() -> None:
    runbook = (DEPLOY_DIR / "README.md").read_text()

    steps = [
        "manage_launch_agent.py \\\n  --label com.alcarazattack.pipeline.tiktok-to-youtube uninstall",
        "manage_publisher_host.py release",
        "backup_private_state.py create",
        "backup_private_state.py extract",
        "manage_publisher_host.py claim",
        "sudo ./deploy/oracle-free/install-service.sh",
        "sudo systemctl enable --now alcaraz-attack-pipeline.service",
    ]
    positions = [runbook.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "PUBLISHER_HOST_GUARD_OVERRIDE" in runbook
    assert "requirements-impersonation.txt" in runbook
    assert "deploy/oracle-free/verify.sh" in runbook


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


def test_bootstrap_uses_python_311_not_the_system_python() -> None:
    bootstrap = (DEPLOY_DIR / "bootstrap.sh").read_text()

    assert "ppa:deadsnakes/ppa" in bootstrap
    assert "python3.11-venv" in bootstrap
    assert '"$PYTHON_BIN" -m venv' in bootstrap
    assert "-m venv" in bootstrap and "python3 -m venv" not in bootstrap
    assert "sys.version_info[:2] == (3, 11)" in bootstrap


def test_impersonation_dependency_is_optional_and_pinned() -> None:
    requirements = (PROJECT_ROOT / "requirements.txt").read_text()
    optional = (PROJECT_ROOT / "requirements-impersonation.txt").read_text()
    bootstrap = (DEPLOY_DIR / "bootstrap.sh").read_text()

    assert "curl" not in requirements.lower()
    assert "yt-dlp[curl-cffi]==2026.8.19" in optional
    assert "yt-dlp==2026.8.19" in requirements
    # Only installed behind the explicit flag.
    flagged = bootstrap.index('if [[ "$WITH_IMPERSONATION" -eq 1 ]]')
    assert bootstrap.index("requirements-impersonation.txt") > flagged
    assert bootstrap.count("requirements-impersonation.txt") == 1


def test_verify_script_is_read_only_and_contacts_tiktok_only_with_a_url() -> None:
    verify = (DEPLOY_DIR / "verify.sh").read_text()

    for forbidden in ("pip install", "apt-get", "systemctl", "ollama pull", "rm -"):
        assert forbidden not in verify
    assert 'if [[ -n "$PROBE_URL" ]]; then' in verify
    assert "--simulate" in verify
    assert "--preflight-only" in verify
    assert "manage_publisher_host.py status" in verify
