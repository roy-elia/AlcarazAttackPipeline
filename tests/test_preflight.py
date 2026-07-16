"""Route-aware preflight tests that protect paid discovery."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from config import Settings
from models import PipelineState, Platform
from services.preflight import PreflightService
from services.oauth_tokens import (
    OAuthTokenStore,
    TikTokTokenRecord,
    YouTubeTokenRecord,
)
from services.rights_ledger import RightsGrant, RightsLedger


def _state() -> PipelineState:
    return PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_e"],
    )


@pytest.mark.asyncio
async def test_all_mock_preflight_needs_no_credentials() -> None:
    async with PreflightService(
        settings=Settings(mock_mode=True, _env_file=None)
    ) as preflight:
        checks = await preflight.validate(_state())
    assert checks == ["all selected services are mocked"]


@pytest.mark.asyncio
async def test_preflight_rejects_public_without_opt_in(tmp_path) -> None:
    ledger = RightsLedger(tmp_path / "rights.sqlite")
    now = datetime.now(timezone.utc)
    ledger.add(
        RightsGrant(
            source_account="example_creator_e",
            source_platform=Platform.TIKTOK,
            destination_platforms=frozenset({Platform.YOUTUBE_SHORTS}),
            licensor="Authorized rights holder",
            evidence_reference="contract-v1 stored in password manager",
            valid_from=now - timedelta(days=1),
            valid_until=now + timedelta(days=30),
            territories=frozenset({"worldwide"}),
            derivative_edits_allowed=True,
            commercial_use_allowed=True,
            audio_cleared=True,
            graphics_cleared=True,
        )
    )

    # Build a valid live Settings, then bypass the Layer-1 config validator via
    # model_copy so preflight's defense-in-depth check is what fails closed.
    base = Settings(
        mock_mode=False,
        mock_telegram=False,
        telegram_allowed_user_ids={1},
        source_rights_confirmed=True,
        approved_source_accounts={"example_creator_e"},
        youtube_privacy_status="public",
        youtube_access_token="tok",
        allow_public_posts=True,
        rights_ledger_path=tmp_path / "rights.sqlite",
        _env_file=None,
    )
    settings = base.model_copy(update={"allow_public_posts": False})

    state = PipelineState(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        target_accounts=["example_creator_e"],
    )

    async with PreflightService(settings=settings) as preflight:
        with pytest.raises(ValueError, match="ALLOW_PUBLIC_POSTS"):
            preflight._validate_publisher(state)


@pytest.mark.asyncio
async def test_missing_live_scraper_key_fails_before_discovery() -> None:
    settings = Settings(mock_mode=True, mock_scraper=False, _env_file=None)
    state = PipelineState(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        target_accounts=["licensed_tennis"],
    )
    async with PreflightService(settings=settings) as preflight:
        with pytest.raises(ValueError, match="SCRAPER_API_KEY"):
            await preflight.validate(state)


@pytest.mark.asyncio
async def test_local_youtube_discovery_needs_no_scraper_key() -> None:
    settings = Settings(mock_mode=True, mock_scraper=False, _env_file=None)

    async with PreflightService(settings=settings) as preflight:
        checks = await preflight.validate(_state())

    assert checks == ["local YouTube discovery available"]


@pytest.mark.asyncio
async def test_explicit_youtube_apify_fallback_requires_key() -> None:
    settings = Settings(
        mock_mode=True,
        mock_scraper=False,
        scraper_provider="apify",
        youtube_apify_fallback_enabled=True,
        _env_file=None,
    )

    async with PreflightService(settings=settings) as preflight:
        with pytest.raises(ValueError, match="SCRAPER_API_KEY"):
            await preflight.validate(_state())


@pytest.mark.asyncio
async def test_local_ollama_model_is_checked_without_generation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}]})

    settings = Settings(
        mock_mode=True,
        mock_strategist=False,
        llm_provider="ollama",
        ollama_model="qwen2.5:7b",
        ollama_base_url="http://ollama.test:11434",
        _env_file=None,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with PreflightService(settings=settings, client=client) as preflight:
        checks = await preflight.validate(_state())
    await client.aclose()

    assert checks == ["ollama text model available"]


@pytest.mark.asyncio
async def test_preflight_rejects_known_incomplete_youtube_scopes(tmp_path) -> None:
    token_path = tmp_path / "oauth" / "tokens.json"
    OAuthTokenStore(token_path).save(
        YouTubeTokenRecord(
            access_token="access",
            refresh_token="refresh",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            scopes=("youtube.readonly",),
        )
    )
    settings = Settings(
        mock_mode=True,
        oauth_refresh_enabled=True,
        oauth_token_store_path=token_path,
        _env_file=None,
    )

    async with PreflightService(settings=settings) as preflight:
        with pytest.raises(ValueError, match="youtube.upload scope"):
            preflight._provider_token_ready("youtube")


@pytest.mark.asyncio
async def test_public_tiktok_refresh_record_requires_video_list_scope(tmp_path) -> None:
    token_path = tmp_path / "oauth" / "tokens.json"
    OAuthTokenStore(token_path).save(
        TikTokTokenRecord(
            access_token="access",
            refresh_token="refresh",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            scopes=("video.publish",),
        )
    )
    settings = Settings(
        mock_mode=True,
        oauth_refresh_enabled=True,
        oauth_token_store_path=token_path,
        tiktok_privacy_level="PUBLIC_TO_EVERYONE",
        _env_file=None,
    )

    async with PreflightService(settings=settings) as preflight:
        with pytest.raises(ValueError, match="video.list"):
            preflight._provider_token_ready("tiktok")
