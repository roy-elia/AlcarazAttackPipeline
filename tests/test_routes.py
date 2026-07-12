"""Route resolution tests for cross-platform pipeline runs."""

from __future__ import annotations

from argparse import Namespace

import pytest

from models import DiscoveryMode, PipelineRoute, Platform
from run_pipeline import _resolve_discovery_targets, _resolve_platforms


def _args(
    route: PipelineRoute,
    *,
    source_platform: str | None = None,
    destination_platform: str | None = None,
    platform: str | None = None,
) -> Namespace:
    return Namespace(
        route=route.value,
        source_platform=source_platform,
        destination_platform=destination_platform,
        platform=platform,
    )


def test_youtube_to_tiktok_route_defaults() -> None:
    assert _resolve_platforms(_args(PipelineRoute.YOUTUBE_TO_TIKTOK)) == (
        Platform.YOUTUBE_SHORTS,
        Platform.TIKTOK,
    )


def test_tiktok_to_youtube_route_defaults() -> None:
    assert _resolve_platforms(_args(PipelineRoute.TIKTOK_TO_YOUTUBE)) == (
        Platform.TIKTOK,
        Platform.YOUTUBE_SHORTS,
    )


def test_platform_alias_sets_destination_platform() -> None:
    assert _resolve_platforms(
        _args(PipelineRoute.TIKTOK_TO_YOUTUBE, platform="youtube_shorts")
    ) == (
        Platform.TIKTOK,
        Platform.YOUTUBE_SHORTS,
    )


def test_rejects_same_source_and_destination() -> None:
    with pytest.raises(ValueError, match="must be different"):
        _resolve_platforms(
            _args(
                PipelineRoute.YOUTUBE_TO_TIKTOK,
                source_platform="tiktok",
                destination_platform="tiktok",
            )
        )


def test_tiktok_route_defaults_to_curated_search_discovery() -> None:
    args = _args(PipelineRoute.TIKTOK_TO_YOUTUBE)
    mode, targets = _resolve_discovery_targets(
        args,
        source_platform=Platform.TIKTOK,
    )

    assert mode == DiscoveryMode.SEARCH
    assert "tennis point of the match" in targets


def test_youtube_route_requires_profile_accounts() -> None:
    args = _args(PipelineRoute.YOUTUBE_TO_TIKTOK)
    with pytest.raises(ValueError, match="at least one"):
        _resolve_discovery_targets(
            args,
            source_platform=Platform.YOUTUBE_SHORTS,
        )


def test_youtube_friendly_profile_names_resolve_to_real_handles() -> None:
    args = _args(PipelineRoute.YOUTUBE_TO_TIKTOK)
    args.accounts = ["example_creator_e", "Sinner AEP", "@example_creator_b"]
    mode, targets = _resolve_discovery_targets(
        args,
        source_platform=Platform.YOUTUBE_SHORTS,
    )

    assert mode == DiscoveryMode.PROFILES
    assert targets == ["example_creator_a", "example_creator_b"]
