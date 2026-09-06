"""Schema guards on the inter-agent data contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

import models
from models import DiscoveryMode, OptimizedMetadata, PipelineState, Platform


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
    assert metadata.source_credit is None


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


def test_backup_accounts_default_to_an_empty_second_tier() -> None:
    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_a"],
    )

    assert state.backup_accounts == []


@pytest.mark.parametrize("backup", ["example_creator_a", "example_creator_a"])
def test_backup_account_cannot_duplicate_a_primary_account(backup: str) -> None:
    """An account is primary or backup, never both."""

    with pytest.raises(ValidationError) as excinfo:
        PipelineState(
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            target_accounts=["example_creator_a", "example_creator_b"],
            backup_accounts=["example_creator_c", backup],
        )

    assert "backup_accounts cannot repeat a primary target account" in str(
        excinfo.value
    )


def test_backup_accounts_must_be_unique_like_target_accounts() -> None:
    with pytest.raises(ValidationError) as excinfo:
        PipelineState(
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            target_accounts=["example_creator_a"],
            backup_accounts=["example_creator_h", "example_creator_h"],
        )

    assert "backup_accounts must be unique" in str(excinfo.value)


def test_backup_accounts_require_a_primary_tier_to_escalate_from() -> None:
    """PipelineState is the fail-closed layer, not just the CLI.

    The graph re-validates a merged payload on every audit transition and
    LangGraph replays this state on checkpoint resume, so a state with backups
    and no primaries would make the second tier the route's only discovery pool.
    """

    with pytest.raises(ValidationError) as excinfo:
        PipelineState(
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            target_accounts=[],
            backup_accounts=["example_creator_b"],
        )

    assert "backup_accounts requires a non-empty target_accounts" in str(excinfo.value)


def test_backup_accounts_are_rejected_for_search_discovery() -> None:
    with pytest.raises(ValidationError) as excinfo:
        PipelineState(
            source_platform=Platform.TIKTOK,
            destination_platform=Platform.YOUTUBE_SHORTS,
            discovery_mode=DiscoveryMode.SEARCH,
            target_accounts=["alcaraz match point"],
            backup_accounts=["sinner rally"],
        )

    assert "backup_accounts is supported only for profiles discovery" in str(
        excinfo.value
    )


def test_empty_primary_tier_is_still_valid_without_backups() -> None:
    """Account-less broad YouTube discovery must keep working."""

    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=[],
    )

    assert state.target_accounts == []
    assert state.backup_accounts == []


def test_disjoint_account_tiers_are_accepted() -> None:
    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_a", "example_creator_b"],
        backup_accounts=["example_creator_c", "example_creator_h", "example_creator_i"],
    )

    assert state.backup_accounts == ["example_creator_c", "example_creator_h", "example_creator_i"]


def test_abandoned_scraping_provider_enum_is_gone() -> None:
    assert not hasattr(models, "ScrapingProvider")
