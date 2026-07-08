"""Asynchronous cloud video rendering wrapper."""

from __future__ import annotations

from typing import Any
import asyncio
from uuid import uuid4

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from models import (
    CreativeBrief,
    MAX_TARGET_RENDER_SECONDS,
    MAX_PACING_SECONDS,
    MIN_TARGET_RENDER_SECONDS,
    MIN_PACING_SECONDS,
    RenderedAsset,
)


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


class VideoRenderService:
    """Submit CreativeBrief objects to the configured cloud rendering provider."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "VideoRenderService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def render_video(self, brief: CreativeBrief) -> RenderedAsset:
        """Validate and submit a CreativeBrief for cloud rendering."""

        self._validate_brief_for_render(brief)
        if self.settings.use_mock_renderer:
            await asyncio.sleep(1)
            return RenderedAsset(
                provider=self.settings.render_provider,
                render_id=f"mock-render-{uuid4().hex[:12]}",
                cdn_url="https://cdn.example.com/mock-render.mp4",
            )

        timeline_payload = self._build_timeline_payload(brief)
        response = await self._submit_render_job(timeline_payload)
        return self._parse_render_response(response.json())

    def _validate_brief_for_render(self, brief: CreativeBrief) -> None:
        """Re-check render-critical timing constraints before network dispatch."""

        total_duration = sum(clip.duration_seconds for clip in brief.clips)
        if total_duration < MIN_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"render duration must be at least {MIN_TARGET_RENDER_SECONDS} seconds"
            )
        if total_duration > MAX_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"render duration must not exceed {MAX_TARGET_RENDER_SECONDS} seconds"
            )

        for clip in brief.clips:
            if not (MIN_PACING_SECONDS <= clip.duration_seconds <= MAX_PACING_SECONDS):
                raise ValueError(
                    "clip duration must stay within the "
                    f"{MIN_PACING_SECONDS}-{MAX_PACING_SECONDS} second pacing cadence"
                )

    def _build_timeline_payload(self, brief: CreativeBrief) -> dict[str, Any]:
        """Translate a CreativeBrief into a provider-neutral timeline payload."""

        return {
            "provider": self.settings.render_provider.value,
            "source": {
                "video_url": str(brief.source.video_url),
                "audio_id": brief.source.audio_id,
                "origin_account": brief.source.origin_account,
                "platform": brief.source.platform.value,
            },
            "timeline": [
                {
                    "start_time": clip.start_time,
                    "end_time": clip.end_time,
                    "overlay_text": clip.overlay_text,
                }
                for clip in brief.clips
            ],
            "metadata": {
                "hook_text": brief.hook_text,
                "target_duration_seconds": round(
                    sum(clip.duration_seconds for clip in brief.clips),
                    3,
                ),
                "fact_checks": [
                    fact_check.model_dump(mode="json") for fact_check in brief.fact_checks
                ],
            },
        }

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _submit_render_job(self, timeline_payload: dict[str, Any]) -> httpx.Response:
        """Make the outbound cloud render request."""

        if not self.settings.render_api_key:
            raise ValueError("RENDER_API_KEY is required to submit render jobs")

        response = await self._client.post(
            self._url(self.settings.render_submit_path),
            headers={"Authorization": f"Bearer {self.settings.render_api_key}"},
            json=timeline_payload,
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        return response

    def _url(self, path: str) -> str:
        base_url = str(self.settings.render_base_url).rstrip("/")
        return f"{base_url}/{path.lstrip('/')}"

    def _parse_render_response(self, payload: dict[str, Any]) -> RenderedAsset:
        """Convert provider JSON into a RenderedAsset model."""

        result = payload.get("result") if isinstance(payload.get("result"), dict) else payload
        render_id = (
            result.get("render_id")
            or result.get("id")
            or result.get("job_id")
            or result.get("renderId")
        )
        if not render_id:
            raise ValueError("render response missing render_id")

        cdn_url = (
            result.get("cdn_url")
            or result.get("output_url")
            or result.get("url")
            or result.get("video_url")
        )
        error_message = result.get("error_message") or result.get("error")

        return RenderedAsset(
            provider=self.settings.render_provider,
            render_id=str(render_id),
            cdn_url=cdn_url,
            error_message=str(error_message) if error_message else None,
        )
