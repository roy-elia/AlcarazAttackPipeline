"""Mock-mode tests for publishing wrappers."""

from __future__ import annotations

import pytest

from config import Settings
from models import OptimizedMetadata, Platform, RenderProvider, RenderedAsset
from services.publisher import PublishingService, TikTokPublisher, YouTubeShortsPublisher


@pytest.mark.asyncio
async def test_publishing_service_mock_mode_returns_platform_urls() -> None:
    settings = Settings(mock_mode=True, _env_file=None)
    asset = RenderedAsset(
        provider=RenderProvider.REMOTION,
        render_id="render-1",
        output_path="runs/render-1/render-1.mp4",
    )
    metadata = OptimizedMetadata(
        platform=Platform.YOUTUBE_SHORTS,
        title="Alcaraz return winner",
        caption="Alcaraz return timing or movement? Pick one.",
        hashtags=["#tennis", "#alcaraz"],
    )

    claimed: list[Platform] = []
    async with PublishingService(settings=settings) as service:
        result = await service.dispatch_to_platforms(
            asset=asset,
            metadata=metadata,
            platforms=[Platform.YOUTUBE_SHORTS, Platform.TIKTOK],
            before_external_side_effect=claimed.append,
        )

    assert set(result) == {Platform.YOUTUBE_SHORTS, Platform.TIKTOK}
    assert str(result[Platform.YOUTUBE_SHORTS].share_url).startswith(
        "https://youtube.com/shorts/mock-"
    )
    assert result[Platform.TIKTOK].visibility == "SELF_ONLY"
    assert result[Platform.TIKTOK].share_url is None
    assert claimed == [Platform.YOUTUBE_SHORTS, Platform.TIKTOK]


@pytest.mark.asyncio
async def test_youtube_publisher_adds_shorts_marker_in_mock_mode() -> None:
    metadata = OptimizedMetadata(
        platform=Platform.YOUTUBE_SHORTS,
        title="Alcaraz return winner",
        caption="Clean baseline timing.",
    )
    publisher = YouTubeShortsPublisher(settings=Settings(mock_mode=True, _env_file=None))

    title, description = publisher._ensure_shorts_marker(metadata)
    await publisher.aclose()

    assert "#shorts" in f"{title} {description}".lower()


@pytest.mark.asyncio
async def test_tiktok_publisher_rejects_caption_over_limit() -> None:
    metadata = OptimizedMetadata(
        platform=Platform.TIKTOK,
        title="Alcaraz return winner",
        caption="x" * 2200,
        hashtags=["#overflow"],
    )
    publisher = TikTokPublisher(settings=Settings(mock_mode=True, _env_file=None))

    with pytest.raises(ValueError, match="2,200"):
        await publisher.publish_video(
            video_path="runs/render-1/render-1.mp4",
            metadata=metadata,
        )

    await publisher.aclose()


@pytest.mark.asyncio
async def test_tiktok_publisher_counts_astral_characters_as_two_utf16_units() -> None:
    metadata = OptimizedMetadata(
        platform=Platform.TIKTOK,
        title="Alcaraz return winner",
        caption="x" * 1099 + "\U0001f3be" * 551,
    )
    publisher = TikTokPublisher(settings=Settings(mock_mode=True, _env_file=None))

    with pytest.raises(ValueError, match="2,200"):
        await publisher.publish_video(
            video_path="runs/render-1/render-1.mp4",
            metadata=metadata,
        )

    await publisher.aclose()
