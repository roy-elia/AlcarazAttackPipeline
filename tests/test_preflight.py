"""Route-aware preflight tests that protect paid discovery."""

from __future__ import annotations

import httpx
import pytest

from config import Settings
from models import PipelineState, Platform
from services.preflight import PreflightService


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
async def test_missing_live_scraper_key_fails_before_discovery() -> None:
    settings = Settings(mock_mode=True, mock_scraper=False, _env_file=None)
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

