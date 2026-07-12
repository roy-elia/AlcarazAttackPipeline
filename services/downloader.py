"""Local source video downloader for renderer inputs."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import os
import re
import shutil
import signal
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from models import Platform, SourceVideoAsset
from services.url_security import validate_public_source_url


RETRYABLE_HTTP_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
DIRECT_MEDIA_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
DIRECT_MEDIA_CONTENT_TYPES = {
    "application/octet-stream",
    "binary/octet-stream",
    "video/mp4",
    "video/quicktime",
    "video/webm",
    "video/x-m4v",
}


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


class SourceDownloadService:
    """Download a discovered source video into the renderer work directory."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None
        self._cache_locks: dict[str, asyncio.Lock] = {}

    async def __aenter__(self) -> "SourceDownloadService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def download_source_video(
        self,
        source: SourceVideoAsset,
        dest: Path,
    ) -> Path:
        """Download a source asset to a local MP4 path for Remotion."""

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.parent.chmod(0o700)
        if self.settings.source_cache_enabled:
            cached_path = await self.download_to_cache(source)
            shutil.copyfile(cached_path, dest)
            dest.chmod(0o600)
            return self._validate_downloaded_file(dest)

        await self._validate_source_url(source)
        return await self._download_uncached(str(source.video_url), dest)

    async def download_to_cache(self, source: SourceVideoAsset) -> Path:
        """Acquire a source once and return its private, reusable cache path."""

        await self._validate_source_url(source)
        cache_path = self._cache_path(source)
        if cache_path.is_symlink():
            raise ValueError("source cache entry must not be a symlink")
        cache_key = str(cache_path)
        lock = self._cache_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            async with self._cache_file_lock(cache_path):
                if self._cache_entry_is_fresh(cache_path):
                    return self._validate_downloaded_file(cache_path)

                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.parent.chmod(0o700)
                temp_path = cache_path.with_name(
                    f".{cache_path.stem}-{uuid4().hex}.tmp.mp4"
                )
                try:
                    await self._download_uncached(str(source.video_url), temp_path)
                    temp_path.chmod(0o600)
                    temp_path.replace(cache_path)
                    cache_path.chmod(0o600)
                finally:
                    temp_path.unlink(missing_ok=True)
                return self._validate_downloaded_file(cache_path)

    async def _download_uncached(self, url: str, dest: Path) -> Path:
        """Download a source without consulting the persistent media cache."""

        if self._looks_like_direct_media_url(url):
            try:
                return await self._download_direct_media(url, dest)
            except ValueError:
                dest.unlink(missing_ok=True)

        return await self._download_with_ytdlp(url, dest)

    async def has_video_stream(self, source: SourceVideoAsset) -> bool:
        """Return True when yt-dlp can resolve a video stream for this source."""

        try:
            await self._validate_source_url(source)
        except ValueError:
            return False
        url = str(source.video_url)
        if self._looks_like_direct_media_url(url):
            return True

        command = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--no-plugin-dirs",
            "--simulate",
            "--no-playlist",
            "--format",
            self.settings.ytdlp_format,
            "--match-filter",
            "vcodec!=none",
            "--print",
            "%(vcodec)s",
        ]
        ffmpeg_path = shutil.which(self.settings.ffmpeg_bin)
        if ffmpeg_path:
            command.extend(["--ffmpeg-location", str(Path(ffmpeg_path).parent)])
        command.append(url)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, _stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=self.settings.source_download_timeout_seconds,
            )
        except asyncio.TimeoutError:
            self._kill_process_group(process)
            await process.wait()
            return False

        if process.returncode != 0:
            return False
        codec_lines = [
            line.strip().lower()
            for line in stdout.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        return any(codec != "none" for codec in codec_lines)

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _download_direct_media(self, url: str, dest: Path) -> Path:
        """Stream a direct media URL to disk with size checks."""

        max_bytes = self.settings.publisher_max_video_bytes
        async with asyncio.timeout(self.settings.source_download_timeout_seconds):
            async with self._client.stream("GET", url) as response:
                _raise_for_retryable_status(response)
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
                if content_type and content_type not in DIRECT_MEDIA_CONTENT_TYPES:
                    raise ValueError(f"source URL did not return video media ({content_type})")

                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > max_bytes:
                    raise ValueError("source video exceeds configured maximum download size")

                total = 0
                with dest.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError("source video exceeds configured maximum download size")
                        handle.write(chunk)
        dest.chmod(0o600)

        return self._validate_downloaded_file(dest)

    async def _download_with_ytdlp(self, url: str, dest: Path) -> Path:
        """Download a page URL using the local yt-dlp module."""

        command = self._yt_dlp_command(url=url, dest=dest)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=self.settings.source_download_timeout_seconds,
            )
        except asyncio.TimeoutError:
            self._kill_process_group(process)
            await process.wait()
            raise TimeoutError("yt-dlp source download timed out") from None

        if process.returncode != 0:
            message = self._safe_process_error(stderr or stdout)
            raise RuntimeError(f"yt-dlp source download failed: {message}")

        downloaded = self._resolve_ytdlp_output(dest)
        return self._validate_downloaded_file(downloaded)

    def _yt_dlp_command(self, url: str, dest: Path) -> list[str]:
        """Build a shell-free yt-dlp command for one URL."""

        output_template = str(dest.with_suffix(".%(ext)s"))
        command = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--no-plugin-dirs",
            "--no-playlist",
            "--format",
            self.settings.ytdlp_format,
            "--merge-output-format",
            "mp4",
            "--remux-video",
            "mp4",
            "--match-filter",
            "vcodec!=none",
            "--max-filesize",
            str(self.settings.publisher_max_video_bytes),
            "--output",
            output_template,
        ]
        ffmpeg_path = shutil.which(self.settings.ffmpeg_bin)
        if ffmpeg_path:
            command.extend(["--ffmpeg-location", str(Path(ffmpeg_path).parent)])
        command.append(url)
        return command

    def _resolve_ytdlp_output(self, dest: Path) -> Path:
        """Find the MP4 created by yt-dlp and normalize it to dest."""

        if dest.exists():
            return dest

        candidates = sorted(dest.parent.glob(f"{dest.stem}.*"))
        mp4_candidates = [candidate for candidate in candidates if candidate.suffix == ".mp4"]
        if not mp4_candidates:
            raise FileNotFoundError("yt-dlp completed without producing an MP4 file")

        source_path = mp4_candidates[0]
        if source_path != dest:
            source_path.replace(dest)
        return dest

    def _validate_downloaded_file(self, path: Path) -> Path:
        """Validate a downloaded source file before handing it to Remotion."""

        if path.is_symlink():
            raise ValueError("downloaded source video must not be a symlink")
        if not path.exists() or not path.is_file():
            raise ValueError("downloaded source video is missing")
        size = path.stat().st_size
        if size == 0:
            raise ValueError("downloaded source video is empty")
        if size > self.settings.publisher_max_video_bytes:
            raise ValueError("downloaded source video exceeds configured maximum size")
        if path.suffix.lower() != ".mp4":
            raise ValueError("downloaded source video must be an .mp4 file")
        return path

    async def _validate_source_url(self, source: SourceVideoAsset) -> None:
        await validate_public_source_url(
            str(source.video_url),
            resolve_dns=self.settings.source_url_dns_validation_enabled,
            allowed_host_suffixes=(
                self.settings.youtube_source_host_suffixes
                if source.platform == Platform.YOUTUBE_SHORTS
                else self.settings.tiktok_source_host_suffixes
            ),
        )

    def _cache_path(self, source: SourceVideoAsset) -> Path:
        stable_identity = source.source_id or str(source.video_url)
        digest = hashlib.sha256(
            f"{source.platform.value}:{stable_identity}".encode("utf-8")
        ).hexdigest()
        cache_root = self.settings.source_cache_dir.expanduser()
        if cache_root.is_symlink():
            raise ValueError("source cache directory must not be a symlink")
        return cache_root.resolve() / f"{digest}.mp4"

    def _cache_entry_is_fresh(self, path: Path) -> bool:
        if path.is_symlink() or not path.exists() or not path.is_file():
            return False
        ttl = self.settings.source_cache_ttl_seconds
        if ttl <= 0:
            return False
        return (time.time() - path.stat().st_mtime) <= ttl

    @staticmethod
    @asynccontextmanager
    async def _cache_file_lock(cache_path: Path) -> AsyncIterator[None]:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.parent.chmod(0o700)
        lock_path = cache_path.with_suffix(".lock")
        if lock_path.is_symlink():
            raise ValueError("source cache lock must not be a symlink")
        lock_flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            lock_flags |= os.O_NOFOLLOW
        fd = os.open(lock_path, lock_flags, 0o600)
        try:
            await asyncio.to_thread(fcntl.flock, fd, fcntl.LOCK_EX)
            yield
        finally:
            await asyncio.to_thread(fcntl.flock, fd, fcntl.LOCK_UN)
            os.close(fd)

    @staticmethod
    def _safe_process_error(output: bytes) -> str:
        text = output.decode("utf-8", errors="replace").strip()
        text = re.sub(r"https?://\S+", "[redacted-url]", text)
        return text[-500:] or "unknown extractor error"

    @staticmethod
    def _kill_process_group(process: asyncio.subprocess.Process) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()

    @staticmethod
    def _looks_like_direct_media_url(url: str) -> bool:
        parsed = urlparse(url)
        path = Path(parsed.path.lower())
        return path.suffix in DIRECT_MEDIA_EXTENSIONS
