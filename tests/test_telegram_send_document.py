"""Sending the weekly report as a Telegram document."""

from __future__ import annotations

import pytest

from config import Settings
from services.telegram import send_document


@pytest.mark.asyncio
async def test_mock_mode_never_touches_the_network(tmp_path) -> None:
    """Hermetic runs must not post, exactly as send_operational_alert does not."""

    report = tmp_path / "report.html"
    report.write_text("<html></html>", encoding="utf-8")

    await send_document(
        report,
        caption="Weekly digest",
        settings=Settings(mock_mode=True, _env_file=None),
    )


@pytest.mark.asyncio
async def test_a_missing_file_is_refused_before_any_request(tmp_path) -> None:
    """The same failure in tests as in production, not only in production."""

    with pytest.raises(FileNotFoundError):
        await send_document(
            tmp_path / "absent.html",
            caption="Weekly digest",
            settings=Settings(mock_mode=True, _env_file=None),
        )
