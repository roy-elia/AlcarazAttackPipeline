"""Schema guards on the inter-agent data contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

import models
from models import OptimizedMetadata, PipelineState, Platform


@pytest.mark.parametrize(
    "caption",
    [
        "Alcaraz rally - follow bit.ly/xyz for more",
        "Alcaraz rally https://promo.example/watch",
        "Alcaraz rally - more at www.rival.tv",
        "Alcaraz rally - dm @rivalhandle",
        "Alcaraz rally - mail promo@rival.net",
    ],
)
def test_optimized_metadata_rejects_promotional_caption(caption: str) -> None:
    with pytest.raises(ValidationError):
        OptimizedMetadata(
            platform=Platform.TIKTOK,
            title="Alcaraz return winner",
            caption=caption,
        )


def test_optimized_metadata_rejects_promotional_title() -> None:
    with pytest.raises(ValidationError):
        OptimizedMetadata(
            platform=Platform.YOUTUBE_SHORTS,
            title="Alcaraz return winner - highlights.com",
            caption="What changed the point?",
        )


def test_optimized_metadata_accepts_grounded_tennis_text() -> None:
    metadata = OptimizedMetadata(
        platform=Platform.YOUTUBE_SHORTS,
        title="Alcaraz reads the drop shot early",
        caption=(
            "Alcaraz and co. take the net on clay. What changed the point?"
        ),
        tags=["tennis", "alcaraz"],
        hashtags=["#tennis", "#alcaraz"],
    )

    assert metadata.caption.endswith("What changed the point?")


def test_grant_attribution_may_carry_a_handle_the_caption_may_not() -> None:
    """Operator-authored credit lines are exempt; model-written text is not."""

    metadata = OptimizedMetadata(
        platform=Platform.TIKTOK,
        title="Alcaraz return winner",
        caption="What changed the point?",
        attribution="Clip via @example_creator_a",
    )

    assert metadata.attribution == "Clip via @example_creator_a"
    with pytest.raises(ValidationError):
        OptimizedMetadata(
            platform=Platform.TIKTOK,
            title="Alcaraz return winner",
            caption="Clip via @example_creator_a",
        )


def test_optimized_metadata_defaults_to_no_attribution() -> None:
    metadata = OptimizedMetadata(
        platform=Platform.TIKTOK,
        title="Alcaraz return winner",
        caption="What changed the point?",
    )

    assert metadata.attribution is None


@pytest.mark.parametrize("attribution", ["   ", "Clip via\n@example_creator_a"])
def test_optimized_metadata_rejects_a_blank_or_multiline_attribution(
    attribution: str,
) -> None:
    with pytest.raises(ValidationError):
        OptimizedMetadata(
            platform=Platform.TIKTOK,
            title="Alcaraz return winner",
            caption="What changed the point?",
            attribution=attribution,
        )


def test_pipeline_state_carries_paid_scrape_settlement_flag() -> None:
    """run_pipeline settles the Apify reservation from this exact key."""

    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_e"],
    )

    assert state.paid_scrape_started is None
    assert (
        state.model_copy(update={"paid_scrape_started": False}).paid_scrape_started
        is False
    )


def test_abandoned_scraping_provider_enum_is_gone() -> None:
    assert not hasattr(models, "ScrapingProvider")
