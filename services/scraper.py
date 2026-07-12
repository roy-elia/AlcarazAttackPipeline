"""Asynchronous scraping provider wrapper."""

from __future__ import annotations

import asyncio
import math
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from models import Platform, SourceVideoAsset
from services.scrape_cache import ScrapeResultCache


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
        self._cache = ScrapeResultCache(self.settings)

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
            return [self._mock_source(account=account, platform=platform)]

        if self.settings.scraper_provider == "apify":
            actor_id = (
                self.settings.apify_tiktok_actor_id
                if platform == Platform.TIKTOK
                else self.settings.apify_youtube_shorts_actor_id
            )
            cache_args = {
                "account": account,
                "platform": platform,
                "actor_id": actor_id,
            }
            async with self._cache.lock(**cache_args):
                cached = self._cache.load(**cache_args)
                if cached is not None:
                    return cached
                if platform == Platform.TIKTOK:
                    payload = await self._request_apify_tiktok_videos(account=account)
                elif platform == Platform.YOUTUBE_SHORTS:
                    payload = await self._request_apify_youtube_shorts(account=account)
                else:
                    raise ValueError(f"unsupported Apify source platform: {platform.value}")
                videos = self._parse_recent_videos_payload(
                    payload=payload,
                    account=account,
                    platform=platform,
                )
                self._cache.store(**cache_args, videos=videos)
                return videos

        response = await self._request_recent_videos(account=account, platform=platform)
        payload = response.json()
        return self._parse_recent_videos_payload(
            payload=payload,
            account=account,
            platform=platform,
        )

    async def fetch_recent_profiles(
        self,
        accounts: list[str],
        platform: Platform,
    ) -> list[SourceVideoAsset]:
        """Fetch several profiles in one charge-capped Actor run when supported."""

        normalized_accounts = list(
            dict.fromkeys(account.strip() for account in accounts if account.strip())
        )
        if not normalized_accounts:
            raise ValueError("profile discovery requires at least one account")
        if len(normalized_accounts) > 25:
            raise ValueError("profile discovery accepts at most 25 accounts")
        if self.settings.use_mock_scraper:
            await asyncio.sleep(1)
            return [
                self._mock_source(account=account, platform=platform)
                for account in normalized_accounts
            ]
        if self.settings.scraper_provider != "apify":
            semaphore = asyncio.Semaphore(self.settings.scraper_max_concurrency)

            async def fetch_one(account: str) -> list[SourceVideoAsset]:
                async with semaphore:
                    return await self.fetch_recent_videos(account, platform)

            results = await asyncio.gather(
                *(fetch_one(account) for account in normalized_accounts),
                return_exceptions=True,
            )
            return [
                video
                for result in results
                if isinstance(result, list)
                for video in result
            ]

        actor_id = (
            self.settings.apify_tiktok_actor_id
            if platform == Platform.TIKTOK
            else self.settings.apify_youtube_shorts_actor_id
        )
        cache_identity = "profiles:" + "|".join(sorted(normalized_accounts))
        cache_args = {
            "account": cache_identity,
            "platform": platform,
            "actor_id": actor_id,
        }
        async with self._cache.lock(**cache_args):
            cached = self._cache.load(**cache_args)
            if cached is not None:
                return cached
            if platform == Platform.TIKTOK:
                actor_input = self._apify_tiktok_profiles_input(normalized_accounts)
            elif platform == Platform.YOUTUBE_SHORTS:
                actor_input = self._apify_youtube_shorts_channels_input(normalized_accounts)
            else:
                raise ValueError(f"unsupported Apify source platform: {platform.value}")
            payload = await self._run_apify_actor(
                actor_id=actor_id,
                actor_input=actor_input,
            )
            videos = self._parse_recent_videos_payload(
                payload=payload,
                account=normalized_accounts[0],
                platform=platform,
            )
            self._cache.store(**cache_args, videos=videos)
            return videos

    async def search_recent_videos(
        self,
        queries: list[str],
        platform: Platform,
    ) -> list[SourceVideoAsset]:
        """Search a bounded set of TikTok tennis queries in one Actor run."""

        if platform != Platform.TIKTOK:
            raise ValueError("search discovery is currently supported only for TikTok")
        normalized_queries = list(
            dict.fromkeys(query.strip() for query in queries if query.strip())
        )
        if not normalized_queries:
            raise ValueError("search discovery requires at least one query")
        if len(normalized_queries) > 10 or any(
            len(query) > 100 for query in normalized_queries
        ):
            raise ValueError("search discovery accepts at most ten 100-character queries")
        if self.settings.use_mock_scraper:
            await asyncio.sleep(1)
            return [self._mock_source(account="tennis_search", platform=platform)]
        if self.settings.scraper_provider != "apify":
            raise ValueError("search discovery currently requires SCRAPER_PROVIDER=apify")

        cache_identity = "search:" + "|".join(sorted(normalized_queries))
        actor_id = self.settings.apify_tiktok_actor_id
        cache_args = {
            "account": cache_identity,
            "platform": platform,
            "actor_id": actor_id,
        }
        async with self._cache.lock(**cache_args):
            cached = self._cache.load(**cache_args)
            if cached is not None:
                return cached
            payload = await self._run_apify_actor(
                actor_id=actor_id,
                actor_input=self._apify_tiktok_search_input(normalized_queries),
            )
            videos = self._parse_recent_videos_payload(
                payload=payload,
                account="tiktok_search",
                platform=platform,
            )
            self._cache.store(**cache_args, videos=videos)
            return videos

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
                "limit": self.settings.apify_max_items,
            },
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        return response

    async def _request_apify_tiktok_videos(self, account: str) -> dict[str, Any]:
        """Run the configured Apify TikTok Actor and return dataset items."""

        return await self._run_apify_actor(
            actor_id=self.settings.apify_tiktok_actor_id,
            actor_input=self._apify_tiktok_input(account),
        )

    async def _request_apify_youtube_shorts(self, account: str) -> dict[str, Any]:
        """Run the configured Apify YouTube Shorts Actor and return dataset items."""

        return await self._run_apify_actor(
            actor_id=self.settings.apify_youtube_shorts_actor_id,
            actor_input=self._apify_youtube_shorts_input(account),
        )

    async def _run_apify_actor(
        self,
        *,
        actor_id: str,
        actor_input: dict[str, Any],
    ) -> dict[str, Any]:
        """Start one charge-capped Actor run, then poll that exact run and dataset."""

        if not self.settings.scraper_api_key:
            raise ValueError("SCRAPER_API_KEY is required to run the Apify scraper")
        encoded_actor_id = self._apify_actor_id(actor_id)
        response = await self._start_apify_actor(encoded_actor_id, actor_input)
        response.raise_for_status()
        payload = response.json()
        run = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(run, dict) or not run.get("id"):
            raise ValueError("Apify actor start response did not contain a run id")

        run = await self._wait_for_apify_run(run)
        dataset_id = run.get("defaultDatasetId")
        if not isinstance(dataset_id, str) or not dataset_id:
            raise ValueError("Apify actor run did not return a dataset id")
        status = str(run.get("status") or "").upper()
        items = await self._fetch_apify_dataset(dataset_id)
        if status == "SUCCEEDED":
            return {"items": items}
        if status in {"ABORTED", "TIMED-OUT"} and items:
            return {"items": items}
        raise RuntimeError(f"Apify actor run ended with status {status[:40] or 'unknown'}")

    async def _start_apify_actor(
        self,
        encoded_actor_id: str,
        actor_input: dict[str, Any],
    ) -> httpx.Response:
        """Start once; retry only an explicit 429 that confirms no usable response."""

        for attempt in range(3):
            response = await self._client.post(
                self._apify_url(f"/actors/{encoded_actor_id}/runs"),
                params={
                    "timeout": self.settings.apify_run_timeout_seconds,
                    "waitForFinish": min(60, self.settings.apify_run_timeout_seconds),
                    "maxItems": self.settings.apify_max_items,
                    "maxTotalChargeUsd": self.settings.apify_max_total_charge_usd,
                    "restartOnError": "false",
                },
                headers={
                    "Authorization": f"Bearer {self.settings.scraper_api_key}",
                    "Content-Type": "application/json; charset=UTF-8",
                },
                json=actor_input,
                timeout=httpx.Timeout(
                    connect=self.settings.request_timeout_seconds,
                    read=min(75.0, self.settings.apify_run_timeout_seconds + 15.0),
                    write=self.settings.request_timeout_seconds,
                    pool=self.settings.request_timeout_seconds,
                ),
            )
            if response.status_code != 429 or attempt == 2:
                return response
            retry_after = response.headers.get("Retry-After", "1")
            try:
                delay = min(30.0, max(1.0, float(retry_after)))
            except ValueError:
                delay = float(2**attempt)
            await asyncio.sleep(delay)
        raise RuntimeError("unreachable Apify start retry state")

    async def _wait_for_apify_run(self, run: dict[str, Any]) -> dict[str, Any]:
        terminal_statuses = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
        deadline = time.monotonic() + self.settings.apify_run_timeout_seconds + 30
        current = run
        while str(current.get("status") or "").upper() not in terminal_statuses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Apify actor run did not finish before the local deadline")
            current = await self._fetch_apify_run(
                str(current["id"]),
                wait_seconds=min(30, max(1, int(remaining))),
            )
        return current

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _fetch_apify_run(self, run_id: str, *, wait_seconds: int) -> dict[str, Any]:
        response = await self._client.get(
            self._apify_url(f"/actor-runs/{quote(run_id, safe='')}"),
            params={"waitForFinish": wait_seconds},
            headers={"Authorization": f"Bearer {self.settings.scraper_api_key}"},
            timeout=wait_seconds + 10,
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        payload = response.json()
        current = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(current, dict):
            raise ValueError("Apify run status response was invalid")
        return current

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _fetch_apify_dataset(self, dataset_id: str) -> list[dict[str, Any]]:
        response = await self._client.get(
            self._apify_url(f"/datasets/{quote(dataset_id, safe='')}/items"),
            params={"clean": "true", "limit": self.settings.apify_max_items},
            headers={"Authorization": f"Bearer {self.settings.scraper_api_key}"},
        )
        _raise_for_retryable_status(response)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("Apify dataset response must be a JSON list")
        return [item for item in payload if isinstance(item, dict)][
            : self.settings.apify_max_items
        ]

    def _apify_tiktok_input(self, account: str) -> dict[str, Any]:
        """Build a tiny, capped TikTok profile scrape input."""

        return self._apify_tiktok_profiles_input([account])

    def _apify_tiktok_profiles_input(self, accounts: list[str]) -> dict[str, Any]:
        handles = [account.lstrip("@").strip() for account in accounts]
        return {
            "profiles": handles,
            "profileScrapeSections": ["videos"],
            "profileSorting": "latest",
            "excludePinnedPosts": True,
            "resultsPerPage": self.settings.apify_max_items,
            "shouldDownloadVideos": False,
            "shouldDownloadCovers": False,
            "shouldDownloadSlideshowImages": False,
            "downloadSubtitlesOptions": "NEVER_DOWNLOAD_SUBTITLES",
        }

    def _apify_tiktok_search_input(self, queries: list[str]) -> dict[str, Any]:
        """Build one low-cost TikTok video-search request for several tennis queries."""

        return {
            "searchQueries": queries,
            "searchSection": "/video",
            "resultsPerPage": self.settings.apify_max_items,
            "scrapeRelatedSearchWords": False,
            "scrapeAdditionalAuthorMeta": False,
            "shouldDownloadVideos": False,
            "shouldDownloadCovers": False,
            "shouldDownloadSlideshowImages": False,
            "downloadSubtitlesOptions": "NEVER_DOWNLOAD_SUBTITLES",
            "commentsPerPost": 0,
            "maxRepliesPerComment": 0,
        }

    def _apify_youtube_shorts_input(self, account: str) -> dict[str, Any]:
        """Build a tiny, capped YouTube Shorts scrape input."""

        return self._apify_youtube_shorts_channels_input([account])

    def _apify_youtube_shorts_channels_input(
        self,
        accounts: list[str],
    ) -> dict[str, Any]:
        channels = [
            handle if handle.startswith(("http://", "https://")) else handle.lstrip("@")
            for handle in (account.strip() for account in accounts)
        ]
        per_channel_limit = max(
            1,
            math.ceil(self.settings.apify_max_items / len(channels)),
        )
        return {
            "channels": channels,
            "maxResultsShorts": per_channel_limit,
            "oldestPostDate": f"{self.settings.apify_oldest_post_age_days} days",
            "sortChannelShortsBy": "POPULAR",
        }

    @staticmethod
    def _mock_source(account: str, platform: Platform) -> SourceVideoAsset:
        return SourceVideoAsset(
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

    def _url(self, path: str) -> str:
        base_url = str(self.settings.scraper_base_url).rstrip("/")
        return f"{base_url}/{path.lstrip('/')}"

    def _apify_url(self, path: str) -> str:
        base_url = str(self.settings.apify_api_base_url).rstrip("/")
        return f"{base_url}/{path.lstrip('/')}"

    @staticmethod
    def _apify_actor_id(actor_id: str) -> str:
        return quote(actor_id.replace("/", "~"), safe="~")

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
        for item in items[: self.settings.apify_max_items]:
            if not isinstance(item, dict) or item.get("error"):
                continue
            try:
                asset = self._parse_video_item(item, account=account, platform=platform)
            except (TypeError, ValueError):
                continue
            if asset is not None:
                assets.append(asset)

        return assets

    def _parse_video_item(
        self,
        item: dict[str, Any],
        *,
        account: str,
        platform: Platform,
    ) -> SourceVideoAsset | None:
        video_url = self._optional_string(
            item,
            "video_url",
            "raw_mp4_url",
            "download_url",
            "media_url",
            "videoUrl",
            "videoMeta.downloadAddr",
            "videoMeta.playAddr",
            "downloadUrl",
            "downloadURL",
            "mediaUrls.0",
            "webVideoUrl",
            "shortUrl",
            "url",
            "shareUrl",
            "link",
        )
        if video_url is None:
            return None
        source_id = self._optional_string(
            item,
            "source_id",
            "videoId",
            "aweme_id",
            "id",
        )
        audio_id = self._optional_string(
            item,
            "audio_id",
            "sound_id",
            "track_id",
            "musicMeta.musicId",
            "musicMeta.musicName",
            "music.title",
            "title",
            "id",
        ) or "unknown-audio"
        headline = self._optional_string(item, "title", "caption")
        description = self._optional_string(
            item,
            "raw_transcript",
            "transcript",
            "captions",
            "text",
            "description",
        )
        transcript_parts = list(
            dict.fromkeys(
                part.strip()
                for part in (headline, description)
                if part is not None and part.strip()
            )
        )
        raw_transcript = "\n".join(transcript_parts)[:10_000] or "No transcript available."
        return SourceVideoAsset(
            platform=platform,
            origin_account=self._string_value(
                self._first_present(
                    item,
                    "origin_account",
                    "account",
                    "authorMeta.name",
                    "author.uniqueId",
                    "author.username",
                    "channelName",
                    "channel.name",
                    "channelTitle",
                    "username",
                )
            )
            or account,
            video_url=video_url,
            source_id=source_id,
            published_at=self._coerce_datetime(
                self._first_present(
                    item,
                    "published_at",
                    "publishedAt",
                    "createTimeISO",
                    "createTime",
                    "timestamp",
                    "uploadDate",
                    "date",
                )
            ),
            duration_seconds=self._coerce_duration_seconds(
                self._first_present(
                    item,
                    "duration_seconds",
                    "durationSeconds",
                    "duration_sec",
                    "durationSec",
                    "lengthSeconds",
                    "length_seconds",
                    "videoMeta.duration",
                    "video.duration",
                    "video_duration",
                    "duration",
                )
            ),
            view_count=self._coerce_int(
                self._first_present(
                    item,
                    "view_count",
                    "views",
                    "playCount",
                    "viewCount",
                    "statistics.viewCount",
                )
                or 0
            ),
            like_count=self._coerce_int(
                self._first_present(
                    item,
                    "like_count",
                    "likes",
                    "likeCount",
                    "diggCount",
                    "diggs",
                    "statistics.likeCount",
                )
                or 0
            ),
            comment_count=self._coerce_int(
                self._first_present(
                    item,
                    "comment_count",
                    "comments",
                    "commentCount",
                    "commentsCount",
                    "statistics.commentCount",
                )
                or 0
            ),
            share_count=self._coerce_int(
                self._first_present(
                    item,
                    "share_count",
                    "shares",
                    "shareCount",
                    "statistics.shareCount",
                )
                or 0
            ),
            save_count=self._coerce_int(
                self._first_present(
                    item,
                    "save_count",
                    "saves",
                    "collectCount",
                    "statistics.favoriteCount",
                )
                or 0
            ),
            audio_id=audio_id,
            raw_transcript=raw_transcript,
            source_width=self._coerce_optional_int(
                self._first_present(item, "width", "videoMeta.width", "video.width")
            ),
            source_height=self._coerce_optional_int(
                self._first_present(item, "height", "videoMeta.height", "video.height")
            ),
        )

    @staticmethod
    def _required_string(item: dict[str, Any], *keys: str) -> str:
        value = ScraperService._optional_string(item, *keys)
        if value is not None:
            return value
        raise ValueError(f"scraper response missing required field; expected one of {keys}")

    @staticmethod
    def _optional_string(item: dict[str, Any], *keys: str) -> str | None:
        for key in keys:
            value = ScraperService._nested_value(item, key)
            value = ScraperService._string_value(value)
            if value is not None and value.strip():
                return value
        return None

    @staticmethod
    def _coerce_int(value: Any) -> int:
        if isinstance(value, str):
            normalized = value.strip().replace(",", "")
            multiplier = 1
            if normalized.lower().endswith("k"):
                normalized = normalized[:-1]
                multiplier = 1_000
            elif normalized.lower().endswith("m"):
                normalized = normalized[:-1]
                multiplier = 1_000_000
            try:
                return int(float(normalized) * multiplier)
            except ValueError as exc:
                raise ValueError(f"expected integer-compatible value, got {value!r}") from exc
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"expected integer-compatible value, got {value!r}") from exc

    @staticmethod
    def _coerce_optional_int(value: Any) -> int | None:
        if value is None or value == "":
            return None
        parsed = ScraperService._coerce_int(value)
        return parsed if parsed > 0 else None

    @staticmethod
    def _coerce_datetime(value: Any) -> datetime | None:
        if value is None or value == "":
            return None
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        if isinstance(value, (int, float)):
            timestamp = float(value)
            if timestamp > 10_000_000_000:
                timestamp /= 1000.0
            return datetime.fromtimestamp(timestamp, tz=timezone.utc)

        text = str(value).strip()
        if re.fullmatch(r"\d{8}", text):
            return datetime.strptime(text, "%Y%m%d").replace(tzinfo=timezone.utc)
        if re.fullmatch(r"\d{10,13}(?:\.\d+)?", text):
            timestamp = float(text)
            if timestamp > 10_000_000_000:
                timestamp /= 1000.0
            return datetime.fromtimestamp(timestamp, tz=timezone.utc)
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"expected datetime-compatible value, got {value!r}") from exc
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

    @staticmethod
    def _coerce_duration_seconds(value: Any) -> float | None:
        if value is None or value == "":
            return None
        if isinstance(value, (int, float)):
            return float(value)

        text = str(value).strip()
        if not text:
            return None
        if ":" in text:
            parts = [float(part) for part in text.split(":")]
            total = 0.0
            for part in parts:
                total = (total * 60.0) + part
            return total
        iso_match = re.fullmatch(
            r"PT(?:(?P<hours>\d+(?:\.\d+)?)H)?"
            r"(?:(?P<minutes>\d+(?:\.\d+)?)M)?"
            r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?",
            text.upper(),
        )
        if iso_match:
            hours = float(iso_match.group("hours") or 0)
            minutes = float(iso_match.group("minutes") or 0)
            seconds = float(iso_match.group("seconds") or 0)
            return (hours * 3600.0) + (minutes * 60.0) + seconds
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError(f"expected duration-compatible value, got {value!r}") from exc

    @staticmethod
    def _first_present(item: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            value = ScraperService._nested_value(item, key)
            if value is not None:
                return value
        return None

    @staticmethod
    def _nested_value(item: dict[str, Any], key: str) -> Any:
        value: Any = item
        for part in key.split("."):
            if isinstance(value, dict):
                value = value.get(part)
                continue
            if isinstance(value, list) and part.isdigit():
                index = int(part)
                if index >= len(value):
                    return None
                value = value[index]
                continue
            return None
        return value

    @staticmethod
    def _string_value(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, list):
            for item in value:
                string_item = ScraperService._string_value(item)
                if string_item:
                    return string_item
            return None
        if isinstance(value, dict):
            return None
        return str(value)
