"""Asynchronous scraping provider wrapper."""

from __future__ import annotations

from typing import Any
import asyncio

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from models import Platform, SourceVideoAsset


RETRYABLE_HTTP_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}


def _is_retryable_exception(exc: BaseException) -> bool:
    """Return True when an outbound request should be retried."""

    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_HTTP_STATUS_CODES
    return isinstance(exc, (httpx.TimeoutException, httpx.TransportError))


def _raise_for_retryable_status(response: httpx.Response) -> None:
    """Raise only for status codes that tenacity should retry."""

    if response.status_code in RETRYABLE_HTTP_STATUS_CODES:
        raise httpx.HTTPStatusError(
            f"retryable HTTP status {response.status_code}",
            request=response.request,
            response=response,
        )


class ScraperService:
    """Fetch recent un-watermarked videos from the configured scraping provider."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "ScraperService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def fetch_recent_videos(
        self,
        account: str,
        platform: Platform,
    ) -> list[SourceVideoAsset]:
        """Fetch and normalize recent videos for an AEP account."""

        if self.settings.use_mock_scraper:
            await asyncio.sleep(1)
            return [
                SourceVideoAsset(
                    platform=platform,
                    origin_account=account,
                    video_url="https://cdn.example.com/mock-source.mp4",
                    view_count=100_000,
                    comment_count=2_000,
                    save_count=3_000,
                    audio_id="mock-audio-track",
                    raw_transcript=(
                        "Alcaraz steps inside the baseline, reads the serve early, "
                        "and rips a clean return winner before the opponent can recover."
                    ),
                )
            ]

        response = await self._request_recent_videos(account=account, platform=platform)
        payload = response.json()
        return self._parse_recent_videos_payload(
            payload=payload,
            account=account,
            platform=platform,
        )

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _request_recent_videos(
        self,
        account: str,
        platform: Platform,
    ) -> httpx.Response:
        """Make the outbound scraping provider request."""

        if not self.settings.scraper_api_key:
            raise ValueError("SCRAPER_API_KEY is required to fetch recent videos")

        url = self._url(self.settings.scraper_recent_videos_path)
        response = await self._client.get(
            url,
            headers={"Authorization": f"Bearer {self.settings.scraper_api_key}"},
            params={
                "account": account,
                "platform": platform.value,
                "limit": 15,
            },
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        return response

    def _url(self, path: str) -> str:
        base_url = str(self.settings.scraper_base_url).rstrip("/")
        return f"{base_url}/{path.lstrip('/')}"

    def _parse_recent_videos_payload(
        self,
        payload: dict[str, Any],
        account: str,
        platform: Platform,
    ) -> list[SourceVideoAsset]:
        """Convert provider JSON into SourceVideoAsset models.

        The exact provider schema can be tightened once SociaVault, ScrapeBadger,
        or Apify documentation is selected. Until then, this parser accepts the
        common key shapes used by scraping APIs and lets Pydantic enforce the
        final contract.
        """

        items = payload.get("videos") or payload.get("items") or payload.get("data") or []
        if isinstance(items, dict):
            items = items.get("videos") or items.get("items") or items.get("records") or []
        if not isinstance(items, list):
            raise ValueError("scraper response must contain a list of videos")

        assets: list[SourceVideoAsset] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("each scraper video record must be a JSON object")
            assets.append(
                SourceVideoAsset(
                    platform=platform,
                    origin_account=str(
                        item.get("origin_account") or item.get("account") or account
                    ),
                    video_url=self._required_string(
                        item,
                        "video_url",
                        "raw_mp4_url",
                        "download_url",
                        "media_url",
                    ),
                    view_count=self._coerce_int(item.get("view_count", item.get("views", 0))),
                    comment_count=self._coerce_int(
                        item.get("comment_count", item.get("comments", 0))
                    ),
                    save_count=self._coerce_int(item.get("save_count", item.get("saves", 0))),
                    audio_id=self._required_string(item, "audio_id", "sound_id", "track_id"),
                    raw_transcript=self._required_string(
                        item,
                        "raw_transcript",
                        "transcript",
                        "captions",
                    ),
                )
            )

        return assets

    @staticmethod
    def _required_string(item: dict[str, Any], *keys: str) -> str:
        for key in keys:
            value = item.get(key)
            if value is not None and str(value).strip():
                return str(value)
        raise ValueError(f"scraper response missing required field; expected one of {keys}")

    @staticmethod
    def _coerce_int(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"expected integer-compatible value, got {value!r}") from exc
