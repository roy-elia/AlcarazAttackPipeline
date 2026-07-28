"""Route-aware dependency checks that run before any paid discovery request."""

from __future__ import annotations

import importlib.util
import shutil

import httpx

from config import Settings, get_settings
from models import DiscoveryMode, PipelineState, Platform
from services.oauth_tokens import (
    OAuthTokenError,
    OAuthTokenStore,
    TikTokOAuthCredentials,
    YouTubeOAuthCredentials,
)
from services.publisher import YouTubeShortsPublisher, is_safe_visibility
from services.youtube_performance import REQUIRED_YOUTUBE_PERFORMANCE_SCOPES
from services.rights_ledger import RightsLedger
from services.gpu_tunnel import GpuTunnelError, GpuTunnelService


YOUTUBE_UPLOAD_SCOPES = frozenset(
    {
        "youtube.upload",
        "https://www.googleapis.com/auth/youtube.upload",
    }
)
TIKTOK_PUBLISH_SCOPE = "video.publish"
TIKTOK_PUBLIC_QUERY_SCOPE = "video.list"


class PreflightService:
    """Validate only the services selected by the current mock/live route."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=5.0)
        self._owns_client = client is None

    async def __aenter__(self) -> "PreflightService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def validate(self, state: PipelineState) -> list[str]:
        """Fail before discovery when a selected live dependency is unavailable."""

        if state.source_platform == state.destination_platform:
            raise ValueError("source and destination platforms must be different")

        checks: list[str] = []
        if not self.settings.use_mock_publisher:
            checks.append(self._validate_named_source_profiles(state))
        if not self.settings.use_mock_scraper:
            if self.settings.uses_local_youtube_discovery(state.source_platform):
                self._validate_local_youtube_discovery()
                checks.append("local YouTube discovery available")
            if self.settings.uses_local_tiktok_discovery(state.source_platform):
                self._validate_local_youtube_discovery()
                checks.append("local TikTok profile discovery available")
            if self.settings.discovery_may_use_paid_provider(state.source_platform):
                if not self.settings.scraper_api_key:
                    raise ValueError("paid discovery requires SCRAPER_API_KEY")
                checks.append("paid scraper credentials present")

        if not self.settings.use_mock_strategist or not self.settings.use_mock_optimizer:
            await self._validate_llm()
            checks.append(f"{self.settings.llm_provider} text model available")

        if not self.settings.use_mock_renderer:
            self._validate_local_renderer()
            checks.append("local media and Remotion executables available")
            if self.settings.gpu_tunnel_enabled:
                tunnel = GpuTunnelService(self.settings)
                try:
                    await tunnel.ensure_running()
                except GpuTunnelError as exc:
                    raise ValueError(str(exc)) from None
                finally:
                    await tunnel.aclose()
                checks.append("private GPU SSH tunnel available")
            if self.settings.source_vision_enabled:
                await self._validate_ollama_model(self.settings.source_vision_model)
                checks.append("local tennis vision model available")

        if not self.settings.use_mock_telegram:
            if not self.settings.telegram_bot_token or not self.settings.telegram_chat_id:
                raise ValueError("live approval requires Telegram bot token and chat id")
            if not self.settings.telegram_allowed_user_ids:
                raise ValueError("live approval requires an allowed Telegram reviewer")
            checks.append("Telegram approval configuration present")

        if not self.settings.use_mock_publisher:
            self._validate_publisher(state)
            if state.destination_platform == Platform.YOUTUBE_SHORTS:
                await self._validate_youtube_destination_identity()
            checks.append(f"live {state.destination_platform.value} publishing configured")

        return checks or ["all selected services are mocked"]

    def _validate_named_source_profiles(self, state: PipelineState) -> str:
        """Reject named profiles whose rights do not cover this exact route.

        Search discovery cannot know the originating account until results arrive,
        so it is still filtered in the Scout node. Named profile discovery is
        different: checking it here prevents a live provider request that could
        never produce a publishable asset.
        """

        if state.discovery_mode != DiscoveryMode.PROFILES or not state.target_accounts:
            return "source profile rights deferred until discovered assets are known"

        ledger = RightsLedger(self.settings.rights_ledger_path)
        missing_allowlist: list[str] = []
        missing_route: list[str] = []
        for account in state.target_accounts:
            normalized = account.casefold().lstrip("@")
            if normalized not in self.settings.approved_source_accounts:
                missing_allowlist.append(normalized)
                continue
            if (
                ledger.active_grant_for(
                    source_account=normalized,
                    source_platform=state.source_platform,
                    destination_platform=state.destination_platform,
                    destination_territory=self.settings.destination_territory,
                )
                is None
            ):
                missing_route.append(normalized)

        if missing_allowlist:
            raise ValueError(
                "named source profile(s) are not in APPROVED_SOURCE_ACCOUNTS: "
                + ", ".join(sorted(set(missing_allowlist)))
            )
        if missing_route:
            raise ValueError(
                "named source profile(s) lack an active rights grant for route "
                f"{state.source_platform.value} -> {state.destination_platform.value}: "
                + ", ".join(sorted(set(missing_route)))
                + ". No discovery request was started."
            )
        return (
            f"active rights cover {len(state.target_accounts)} named source profile(s) "
            f"for {state.source_platform.value} -> {state.destination_platform.value}"
        )

    @staticmethod
    def _validate_local_youtube_discovery() -> None:
        """Require the pinned local extractor before entering live discovery."""

        if importlib.util.find_spec("yt_dlp") is None:
            raise ValueError("local YouTube discovery requires the yt-dlp package")

    async def _validate_llm(self) -> None:
        if self.settings.llm_provider == "openai":
            if not self.settings.openai_api_key:
                raise ValueError("live OpenAI text generation requires OPENAI_API_KEY")
            return
        await self._validate_ollama_model(self.settings.ollama_model)

    async def _validate_ollama_model(self, model_name: str) -> None:
        url = f"{str(self.settings.ollama_base_url).rstrip('/')}/api/tags"
        try:
            response = await self._client.get(url)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ValueError("local Ollama server is unavailable") from exc
        models = payload.get("models") if isinstance(payload, dict) else None
        available = {
            str(item.get("name") or item.get("model"))
            for item in models or []
            if isinstance(item, dict)
        }
        if model_name not in available:
            raise ValueError(f"required local Ollama model is not installed: {model_name}")

    def _validate_local_renderer(self) -> None:
        for executable in (
            self.settings.remotion_node_bin,
            self.settings.ffmpeg_bin,
            self.settings.ffprobe_bin,
        ):
            if shutil.which(executable) is None:
                raise ValueError(f"required local executable is unavailable: {executable}")
        project_dir = self.settings.remotion_project_dir.resolve()
        required_paths = (
            project_dir / "package.json",
            project_dir / "scripts" / "renderEdit.mjs",
            project_dir / "src" / "index.ts",
        )
        if any(not path.is_file() for path in required_paths):
            raise ValueError("Remotion project files are incomplete")

    def _validate_publisher(self, state: PipelineState) -> None:
        if not self.settings.source_rights_confirmed:
            raise ValueError("live publishing requires SOURCE_RIGHTS_CONFIRMED=true")
        if not RightsLedger(self.settings.rights_ledger_path).has_any_active_route_grant(
            source_platform=state.source_platform,
            destination_platform=state.destination_platform,
            destination_territory=self.settings.destination_territory,
        ):
            raise ValueError(
                "live publishing requires an active permission record for this route"
            )
        platform = state.destination_platform
        if not is_safe_visibility(self.settings, platform) and not self.settings.allow_public_posts:
            raise ValueError(
                "live publishing requires ALLOW_PUBLIC_POSTS=true for public visibility"
            )
        if platform == Platform.YOUTUBE_SHORTS:
            if not self.settings.youtube_expected_channel_id:
                raise ValueError(
                    "live YouTube publishing requires YOUTUBE_EXPECTED_CHANNEL_ID"
                )
            if not self._provider_token_ready("youtube"):
                raise ValueError(
                    "live YouTube publishing requires YOUTUBE_ACCESS_TOKEN or a "
                    "bootstrapped OAuth refresh token"
                )
            return
        if not self.settings.tiktok_publish_enabled:
            raise ValueError("live TikTok publishing requires TIKTOK_PUBLISH_ENABLED=true")
        if not self.settings.tiktok_post_options_confirmed:
            raise ValueError("live TikTok publishing requires explicit post-option confirmation")
        if not self._provider_token_ready("tiktok"):
            raise ValueError(
                "live TikTok publishing requires TIKTOK_ACCESS_TOKEN or a "
                "bootstrapped OAuth refresh token"
            )

    def _provider_token_ready(self, provider: str) -> bool:
        """Local (no-network) check that a usable access-token path is configured."""
        if self.settings.oauth_refresh_enabled:
            record = OAuthTokenStore(self.settings.oauth_token_store_path).load(provider)
            if record is None or not record.refresh_token:
                raise ValueError(
                    f"OAUTH_REFRESH_ENABLED is set but no {provider} refresh token is bootstrapped"
                )
            self._validate_refresh_record_scopes(provider, record.scopes)
            creds_cls = (
                YouTubeOAuthCredentials if provider == "youtube" else TikTokOAuthCredentials
            )
            try:
                if provider == "tiktok":
                    TikTokOAuthCredentials.from_settings(self.settings)
                else:
                    YouTubeOAuthCredentials.from_settings(self.settings)
            except OAuthTokenError as exc:
                raise ValueError(str(exc)) from None
            return True
        static = (
            self.settings.youtube_access_token
            if provider == "youtube"
            else self.settings.tiktok_access_token
        )
        return bool(static)

    async def _validate_youtube_destination_identity(self) -> None:
        """Verify the OAuth token's channel before discovery or rendering starts."""

        async with YouTubeShortsPublisher(
            settings=self.settings,
            client=self._client,
        ) as publisher:
            await publisher.fetch_channel_identity()

    def _validate_refresh_record_scopes(
        self,
        provider: str,
        scopes: tuple[str, ...],
    ) -> None:
        """Fail on known-incomplete grants while allowing legacy scope-less records."""

        if not scopes:
            return
        granted = {scope.casefold() for scope in scopes}
        if provider == "youtube":
            if granted.isdisjoint(scope.casefold() for scope in YOUTUBE_UPLOAD_SCOPES):
                raise ValueError("YouTube OAuth refresh record lacks youtube.upload scope")
            if self.settings.youtube_performance_enabled:
                missing = {
                    scope
                    for scope in REQUIRED_YOUTUBE_PERFORMANCE_SCOPES
                    if scope.casefold() not in granted
                }
                if missing:
                    raise ValueError(
                        "YouTube OAuth refresh record lacks performance scope(s): "
                        + ", ".join(sorted(missing))
                    )
            return
        required = {TIKTOK_PUBLISH_SCOPE}
        if self.settings.tiktok_privacy_level != "SELF_ONLY":
            required.add(TIKTOK_PUBLIC_QUERY_SCOPE)
        missing = required - granted
        if missing:
            raise ValueError(
                "TikTok OAuth refresh record lacks required scope(s): "
                + ", ".join(sorted(missing))
            )
