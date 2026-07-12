"""Transactional publication deduplication tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from config import Settings
from models import Platform
from services.publish_ledger import PublishLedger


def _settings(tmp_path) -> Settings:
    return Settings(
        mock_mode=True,
        publish_ledger_path=tmp_path / "publish-ledger.sqlite",
        _env_file=None,
    )


def _claim(ledger: PublishLedger, *, thread_id: str, digest: str) -> dict:
    return ledger.claim(
        thread_id=thread_id,
        source_platform=Platform.TIKTOK,
        source_key="tiktok:source-123",
        destination_platform=Platform.YOUTUBE_SHORTS,
        render_id=f"render-{thread_id}",
        content_sha256=digest,
    )


def test_publish_claim_deduplicates_source_across_threads(tmp_path) -> None:
    ledger = PublishLedger(settings=_settings(tmp_path))
    first = _claim(ledger, thread_id="one", digest="a" * 64)
    second = _claim(ledger, thread_id="two", digest="b" * 64)

    assert first["claimed"] is True
    assert second["claimed"] is False
    assert second["thread_id"] == "one"

    ledger.mark_success(
        thread_id="one",
        platform=Platform.YOUTUBE_SHORTS,
        render_id="render-one",
        url="https://youtube.com/shorts/confirmed",
    )
    assert ledger.successful_source_keys(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
    ) == {"tiktok:source-123"}


def test_has_successful_post(tmp_path) -> None:
    ledger = PublishLedger(settings=_settings(tmp_path))
    assert ledger.has_successful_post(destination_platform=Platform.YOUTUBE_SHORTS) is False

    _claim(ledger, thread_id="one", digest="a" * 64)
    ledger.mark_success(
        thread_id="one",
        platform=Platform.YOUTUBE_SHORTS,
        render_id="render-one",
        url="https://youtube.com/shorts/confirmed",
    )

    assert ledger.has_successful_post(destination_platform=Platform.YOUTUBE_SHORTS) is True
    assert ledger.has_successful_post(destination_platform=Platform.TIKTOK) is False


def test_concurrent_publish_claim_has_exactly_one_winner(tmp_path) -> None:
    ledger = PublishLedger(settings=_settings(tmp_path))

    with ThreadPoolExecutor(max_workers=8) as executor:
        records = list(
            executor.map(
                lambda index: _claim(
                    ledger,
                    thread_id=f"thread-{index}",
                    digest="c" * 64,
                ),
                range(8),
            )
        )

    assert sum(record["claimed"] is True for record in records) == 1

