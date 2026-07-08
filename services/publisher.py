"""Asynchronous publishing wrappers for YouTube Shorts and TikTok."""

from __future__ import annotations

import asyncio
import ipaddress
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from models import OptimizedMetadata, Platform, RenderedAsset


RETRYABLE_HTTP_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
TIKTOK_CAPTION_LIMIT = 2200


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


class YouTubeShortsPublisher:
    """Publish approved assets to YouTube Shorts via Data API v3."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "YouTubeShortsPublisher":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def publish_short(self, video_url: str, metadata: OptimizedMetadata) -> str:
        """Publish a rendered video as a YouTube Short and return its permalink."""

        if metadata.platform != Platform.YOUTUBE_SHORTS:
            raise ValueError("YouTubeShortsPublisher requires youtube_shorts metadata")

        title, description = self._ensure_shorts_marker(metadata)
        if self.settings.use_mock_publisher:
            await asyncio.sleep(1)
            return f"https://youtube.com/shorts/mock-{uuid4().hex[:12]}"

        validate_publish_source_url(video_url, self.settings)
        upload_url = await self._create_resumable_upload_session(
            title=title,
            description=description,
            metadata=metadata,
        )
        video_id = await self._upload_video_chunks(
            source_video_url=video_url,
            upload_url=upload_url,
        )
        return f"https://youtube.com/shorts/{video_id}"

    def _ensure_shorts_marker(self, metadata: OptimizedMetadata) -> tuple[str, str]:
        """Ensure #Shorts appears in either title or description."""

        title = metadata.title
        description_parts = [metadata.caption, *metadata.hashtags]
        description = "\n".join(part for part in description_parts if part)

        if "#shorts" not in title.lower() and "#shorts" not in description.lower():
            if len(title) + len(" #Shorts") <= 100:
                title = f"{title} #Shorts"
            else:
                description = f"{description}\n#Shorts" if description else "#Shorts"

        return title, description

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _create_resumable_upload_session(
        self,
        title: str,
        description: str,
        metadata: OptimizedMetadata,
    ) -> str:
        """Create the YouTube videos.insert resumable upload session."""

        token = self._require_access_token()
        url = self._youtube_url("/videos")
        response = await self._client.post(
            url,
            params={
                "uploadType": "resumable",
                "part": "snippet,status",
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": "video/mp4",
            },
            json={
                "snippet": {
                    "title": title,
                    "description": description,
                    "tags": [tag.lstrip("#") for tag in metadata.hashtags],
                    "categoryId": "17",
                },
                "status": {
                    "privacyStatus": "public",
                    "selfDeclaredMadeForKids": False,
                },
            },
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()

        upload_url = response.headers.get("Location")
        if not upload_url:
            raise ValueError("YouTube resumable upload response missing Location header")
        return upload_url

    async def _upload_video_chunks(self, source_video_url: str, upload_url: str) -> str:
        """Download the rendered MP4 and upload it to YouTube in resumable chunks."""

        video_bytes = await self._download_video(source_video_url)
        if not video_bytes:
            raise ValueError("rendered video download returned no bytes")

        response_payload: dict[str, Any] | None = None
        total_size = len(video_bytes)
        chunk_size = self.settings.youtube_chunk_size_bytes

        for start in range(0, total_size, chunk_size):
            end = min(start + chunk_size, total_size) - 1
            chunk = video_bytes[start : end + 1]
            response_payload = await self._put_youtube_chunk(
                upload_url=upload_url,
                chunk=chunk,
                content_range=f"bytes {start}-{end}/{total_size}",
            )

        video_id = (response_payload or {}).get("id")
        if not video_id:
            raise ValueError("YouTube upload completed without returning a video id")
        return str(video_id)

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _download_video(self, source_video_url: str) -> bytes:
        """Download the rendered MP4 from its CDN URL."""

        async with self._client.stream("GET", source_video_url) as response:
            _raise_for_retryable_status(response)
            response.raise_for_status()
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > self.settings.publisher_max_video_bytes:
                raise ValueError("rendered video exceeds configured maximum download size")

            video_bytes = bytearray()
            async for chunk in response.aiter_bytes():
                video_bytes.extend(chunk)
                if len(video_bytes) > self.settings.publisher_max_video_bytes:
                    raise ValueError("rendered video exceeds configured maximum download size")
            return bytes(video_bytes)

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _put_youtube_chunk(
        self,
        upload_url: str,
        chunk: bytes,
        content_range: str,
    ) -> dict[str, Any]:
        """Upload one chunk to the YouTube resumable session."""

        response = await self._client.put(
            upload_url,
            content=chunk,
            headers={
                "Content-Length": str(len(chunk)),
                "Content-Range": content_range,
            },
        )
        _raise_for_retryable_status(response)

        if response.status_code == 308:
            return {}
        response.raise_for_status()
        return response.json()

    def _youtube_url(self, path: str) -> str:
        base_url = str(self.settings.youtube_upload_base_url).rstrip("/")
        return f"{base_url}/{path.lstrip('/')}"

    def _require_access_token(self) -> str:
        if not self.settings.youtube_access_token:
            raise ValueError("YOUTUBE_ACCESS_TOKEN is required for YouTube publishing")
        return self.settings.youtube_access_token


class TikTokPublisher:
    """Publish approved assets through the TikTok Content Posting API."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "TikTokPublisher":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def publish_video(self, video_url: str, metadata: OptimizedMetadata) -> str:
        """Publish a rendered video to TikTok and return its permalink."""

        if metadata.platform != Platform.TIKTOK:
            raise ValueError("TikTokPublisher requires tiktok metadata")

        caption = self._build_caption(metadata)
        if len(caption) > TIKTOK_CAPTION_LIMIT:
            raise ValueError("TikTok caption exceeds the 2,200 character limit")

        if self.settings.use_mock_publisher:
            await asyncio.sleep(1)
            return f"https://www.tiktok.com/@mock/video/mock-{uuid4().hex[:12]}"

        validate_publish_source_url(video_url, self.settings)
        payload = await self._initialize_tiktok_publish(
            video_url=video_url,
            caption=caption,
        )
        return self._parse_tiktok_permalink(payload)

    def _build_caption(self, metadata: OptimizedMetadata) -> str:
        caption_parts = [metadata.caption, *metadata.hashtags]
        return " ".join(part for part in caption_parts if part).strip()

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _initialize_tiktok_publish(
        self,
        video_url: str,
        caption: str,
    ) -> dict[str, Any]:
        """Initialize a TikTok publish request using a remotely hosted MP4 URL."""

        token = self._require_access_token()
        response = await self._client.post(
            self._tiktok_url(self.settings.tiktok_publish_path),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            json={
                "post_info": {
                    "title": caption,
                    "privacy_level": "PUBLIC_TO_EVERYONE",
                    "disable_duet": False,
                    "disable_comment": False,
                    "disable_stitch": False,
                },
                "source_info": {
                    "source": "PULL_FROM_URL",
                    "video_url": video_url,
                },
                "interaction": {
                    "allow_comment": True,
                },
            },
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        return response.json()

    def _parse_tiktok_permalink(self, payload: dict[str, Any]) -> str:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        permalink = (
            data.get("share_url")
            or data.get("permalink")
            or data.get("video_url")
            or data.get("publish_url")
        )
        if permalink:
            return str(permalink)

        publish_id = data.get("publish_id") or data.get("publishId")
        if publish_id:
            return f"https://www.tiktok.com/uploaded/{publish_id}"

        raise ValueError("TikTok publish response missing permalink or publish_id")

    def _tiktok_url(self, path: str) -> str:
        base_url = str(self.settings.tiktok_api_base_url).rstrip("/")
        return f"{base_url}/{path.lstrip('/')}"

    def _require_access_token(self) -> str:
        if not self.settings.tiktok_access_token:
            raise ValueError("TIKTOK_ACCESS_TOKEN is required for TikTok publishing")
        return self.settings.tiktok_access_token


class PublishingService:
    """Dispatch approved rendered assets to one or more publishing platforms."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "PublishingService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def dispatch_to_platforms(
        self,
        asset: RenderedAsset,
        metadata: OptimizedMetadata,
        platforms: list[Platform],
    ) -> dict[Platform, str]:
        """Publish one rendered asset concurrently to the requested platforms."""

        if asset.cdn_url is None:
            raise ValueError("RenderedAsset.cdn_url is required for publishing")
        if asset.error_message:
            raise ValueError("cannot publish a RenderedAsset with an error_message")
        if not platforms:
            return {}

        video_url = str(asset.cdn_url)
        if not self.settings.use_mock_publisher:
            validate_publish_source_url(video_url, self.settings)

        unique_platforms = list(dict.fromkeys(platforms))
        tasks = [
            self._publish_to_platform(
                platform=platform,
                video_url=video_url,
                metadata=metadata,
            )
            for platform in unique_platforms
        ]
        results = await asyncio.gather(*tasks)
        return dict(results)

    async def _publish_to_platform(
        self,
        platform: Platform,
        video_url: str,
        metadata: OptimizedMetadata,
    ) -> tuple[Platform, str]:
        platform_metadata = metadata.model_copy(update={"platform": platform})

        if platform == Platform.YOUTUBE_SHORTS:
            publisher = YouTubeShortsPublisher(
                settings=self.settings,
                client=self._client,
            )
            return platform, await publisher.publish_short(video_url, platform_metadata)

        if platform == Platform.TIKTOK:
            publisher = TikTokPublisher(
                settings=self.settings,
                client=self._client,
            )
            return platform, await publisher.publish_video(video_url, platform_metadata)

        raise ValueError(f"unsupported publishing platform: {platform}")


def validate_publish_source_url(video_url: str, settings: Settings) -> None:
    """Validate a rendered video URL before a live publishing service fetches it."""

    parsed = urlparse(video_url)
    if parsed.scheme != "https":
        raise ValueError("live publishing requires an https rendered video URL")
    if parsed.username or parsed.password:
        raise ValueError("rendered video URL must not contain userinfo")

    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("rendered video URL must include a hostname")
    if _host_is_private_address(host):
        raise ValueError("rendered video URL must not target a private or reserved address")
    if not _host_is_allowed(host, settings.publisher_allowed_video_hosts):
        raise ValueError("rendered video host is not in PUBLISHER_ALLOWED_VIDEO_HOSTS")


def _host_is_private_address(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return any(
        (
            address.is_private,
            address.is_loopback,
            address.is_link_local,
            address.is_reserved,
            address.is_multicast,
            address.is_unspecified,
        )
    )


def _host_is_allowed(host: str, allowed_hosts: frozenset[str]) -> bool:
    for allowed_host in allowed_hosts:
        normalized = allowed_host.lower().strip()
        if not normalized:
            continue
        if normalized.startswith("*."):
            suffix = normalized[1:]
            if host.endswith(suffix) and host != normalized[2:]:
                return True
        elif normalized.startswith("."):
            if host.endswith(normalized) and host != normalized[1:]:
                return True
        elif host == normalized:
            return True
    return False
