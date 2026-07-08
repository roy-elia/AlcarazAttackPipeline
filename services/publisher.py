"""Asynchronous publishing wrappers for YouTube Shorts and TikTok.

Both publishers upload a locally rendered MP4 produced by the self-hosted
Remotion renderer. There is no CDN: the file is validated for containment
within the configured render output directory, then streamed to the platform.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from models import OptimizedMetadata, Platform, RenderedAsset


RETRYABLE_HTTP_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
TIKTOK_CAPTION_LIMIT = 2200
TIKTOK_MAX_SINGLE_CHUNK_BYTES = 64 * 1024 * 1024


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

    async def publish_short(self, video_path: str, metadata: OptimizedMetadata) -> str:
        """Publish a locally rendered video as a YouTube Short; return its permalink."""

        if metadata.platform != Platform.YOUTUBE_SHORTS:
            raise ValueError("YouTubeShortsPublisher requires youtube_shorts metadata")

        title, description = self._ensure_shorts_marker(metadata)
        if self.settings.use_mock_publisher:
            await asyncio.sleep(1)
            return f"https://youtube.com/shorts/mock-{uuid4().hex[:12]}"

        source_path = validate_local_video_source(video_path, self.settings)
        upload_url = await self._create_resumable_upload_session(
            title=title,
            description=description,
            metadata=metadata,
            total_size=source_path.stat().st_size,
        )
        video_id = await self._upload_video_chunks(
            source_path=source_path,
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
        total_size: int,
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
                "X-Upload-Content-Length": str(total_size),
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

    async def _upload_video_chunks(self, source_path: Path, upload_url: str) -> str:
        """Stream the local MP4 to YouTube in resumable chunks."""

        total_size = source_path.stat().st_size
        if total_size == 0:
            raise ValueError("rendered video file is empty")

        chunk_size = self.settings.youtube_chunk_size_bytes
        response_payload: dict[str, Any] | None = None

        with source_path.open("rb") as handle:
            start = 0
            while start < total_size:
                chunk = await asyncio.to_thread(handle.read, chunk_size)
                if not chunk:
                    break
                end = start + len(chunk) - 1
                response_payload = await self._put_youtube_chunk(
                    upload_url=upload_url,
                    chunk=chunk,
                    content_range=f"bytes {start}-{end}/{total_size}",
                )
                start = end + 1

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

    async def publish_video(self, video_path: str, metadata: OptimizedMetadata) -> str:
        """Publish a locally rendered video to TikTok via FILE_UPLOAD."""

        if metadata.platform != Platform.TIKTOK:
            raise ValueError("TikTokPublisher requires tiktok metadata")

        caption = self._build_caption(metadata)
        if len(caption) > TIKTOK_CAPTION_LIMIT:
            raise ValueError("TikTok caption exceeds the 2,200 character limit")

        if self.settings.use_mock_publisher:
            await asyncio.sleep(1)
            return f"https://www.tiktok.com/@mock/video/mock-{uuid4().hex[:12]}"

        if not self.settings.tiktok_publish_enabled:
            raise ValueError(
                "live TikTok publishing is disabled; set TIKTOK_PUBLISH_ENABLED=true "
                "once the FILE_UPLOAD flow is verified with real credentials"
            )

        source_path = validate_local_video_source(video_path, self.settings)
        video_size = source_path.stat().st_size
        if video_size > TIKTOK_MAX_SINGLE_CHUNK_BYTES:
            raise ValueError("rendered video exceeds the TikTok single-chunk upload limit")

        payload = await self._initialize_tiktok_upload(caption=caption, video_size=video_size)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        upload_url = data.get("upload_url")
        if not upload_url:
            raise ValueError("TikTok init response missing upload_url")

        await self._upload_tiktok_file(
            source_path,
            upload_url=str(upload_url),
            video_size=video_size,
        )
        return self._parse_tiktok_publish_id(data)

    def _build_caption(self, metadata: OptimizedMetadata) -> str:
        caption_parts = [metadata.caption, *metadata.hashtags]
        return " ".join(part for part in caption_parts if part).strip()

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _initialize_tiktok_upload(
        self,
        caption: str,
        video_size: int,
    ) -> dict[str, Any]:
        """Initialize a TikTok publish request for a locally uploaded MP4."""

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
                    "source": "FILE_UPLOAD",
                    "video_size": video_size,
                    "chunk_size": video_size,
                    "total_chunk_count": 1,
                },
            },
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        return response.json()

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _upload_tiktok_file(
        self,
        source_path: Path,
        upload_url: str,
        video_size: int,
    ) -> None:
        """PUT the whole MP4 to the pre-signed TikTok upload URL (single chunk)."""

        content = await asyncio.to_thread(source_path.read_bytes)
        # upload_url is pre-signed; it must NOT carry the bearer Authorization header.
        response = await self._client.put(
            upload_url,
            content=content,
            headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(video_size),
                "Content-Range": f"bytes 0-{video_size - 1}/{video_size}",
            },
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()

    def _parse_tiktok_publish_id(self, data: dict[str, Any]) -> str:
        permalink = data.get("share_url") or data.get("permalink")
        if permalink:
            return str(permalink)

        publish_id = data.get("publish_id") or data.get("publishId")
        if publish_id:
            return f"https://www.tiktok.com/uploaded/{publish_id}"

        raise ValueError("TikTok publish response missing publish_id")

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
        """Publish one locally rendered asset concurrently to the requested platforms."""

        if asset.output_path is None:
            raise ValueError("RenderedAsset.output_path is required for publishing")
        if asset.error_message:
            raise ValueError("cannot publish a RenderedAsset with an error_message")
        if not platforms:
            return {}

        video_path = asset.output_path
        if not self.settings.use_mock_publisher:
            validate_local_video_source(video_path, self.settings)

        unique_platforms = list(dict.fromkeys(platforms))
        tasks = [
            self._publish_to_platform(
                platform=platform,
                video_path=video_path,
                metadata=metadata,
            )
            for platform in unique_platforms
        ]
        results = await asyncio.gather(*tasks)
        return dict(results)

    async def _publish_to_platform(
        self,
        platform: Platform,
        video_path: str,
        metadata: OptimizedMetadata,
    ) -> tuple[Platform, str]:
        platform_metadata = metadata.model_copy(update={"platform": platform})

        if platform == Platform.YOUTUBE_SHORTS:
            publisher = YouTubeShortsPublisher(
                settings=self.settings,
                client=self._client,
            )
            return platform, await publisher.publish_short(video_path, platform_metadata)

        if platform == Platform.TIKTOK:
            publisher = TikTokPublisher(
                settings=self.settings,
                client=self._client,
            )
            return platform, await publisher.publish_video(video_path, platform_metadata)

        raise ValueError(f"unsupported publishing platform: {platform}")


def validate_local_video_source(output_path: str, settings: Settings) -> Path:
    """Validate a locally rendered video file before approval or publishing.

    Containment (resolve + is_relative_to the render output dir) rejects path
    traversal and symlink escapes: a symlink inside the runs directory pointing
    at an outside file resolves to a path outside the root and is refused.
    """

    root = settings.render_output_dir.resolve()
    resolved = Path(output_path).resolve()

    if not resolved.is_relative_to(root):
        raise ValueError("rendered video path escapes the configured render output directory")
    if not resolved.is_file():
        raise ValueError("rendered video path is not an existing regular file")

    size = resolved.stat().st_size
    if size == 0:
        raise ValueError("rendered video file is empty")
    if size > settings.publisher_max_video_bytes:
        raise ValueError("rendered video exceeds the configured maximum size")
    if resolved.suffix.lower() != ".mp4":
        raise ValueError("rendered video must be an .mp4 file")

    return resolved
