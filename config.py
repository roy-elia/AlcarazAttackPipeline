"""Environment-backed configuration for external service wrappers."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, HttpUrl, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from models import RenderProvider, TikTokPrivacyLevel


class Settings(BaseSettings):
    """Application settings loaded from environment variables or a local .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    mock_mode: bool = Field(
        default=True,
        description="When true, external side-effecting API calls return mock results.",
    )
    mock_scraper: bool | None = Field(
        default=None,
        description="Override mock behavior for the scraping service.",
    )
    mock_strategist: bool | None = Field(
        default=None,
        description="Override mock behavior for the strategist LLM agent.",
    )
    mock_renderer: bool | None = Field(
        default=None,
        description="Override mock behavior for the video rendering service.",
    )
    mock_telegram: bool | None = Field(
        default=None,
        description="Override mock behavior for the Telegram approval service.",
    )
    mock_optimizer: bool | None = Field(
        default=None,
        description="Override mock behavior for the optimizer LLM agent.",
    )
    mock_publisher: bool | None = Field(
        default=None,
        description="Override mock behavior for publishing services.",
    )
    environment: Literal["development", "staging", "production"] = Field(
        default="development",
        description="Runtime environment used for safety validation.",
    )
    audit_enabled: bool = Field(
        default=True,
        description="When true, write local JSONL audit events and latest state files.",
    )
    audit_runs_dir: Path = Field(
        default=Path("runs"),
        description="Directory where per-thread audit artifacts are written.",
    )
    audit_include_state_snapshots: bool = Field(
        default=False,
        description="Include a full state copy in every JSONL event in addition to latest_state.json.",
    )
    audit_max_event_bytes: int = Field(
        default=64 * 1024,
        ge=4 * 1024,
        le=1024 * 1024,
        description="Maximum serialized size of one redacted audit event.",
    )
    audit_max_file_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=64 * 1024,
        description="Maximum JSONL event-file size before local rotation.",
    )
    audit_retention_days: int = Field(
        default=30,
        ge=1,
        le=3650,
        description="Age after which run artifact directories may be pruned at startup.",
    )
    publish_ledger_path: Path = Field(
        default=Path("runs/publish_ledger.sqlite"),
        description="Private SQLite ledger used for atomic publish and source deduplication claims.",
    )
    rights_ledger_path: Path = Field(
        default=Path("runs/rights_ledger.sqlite"),
        description="Private SQLite ledger containing documented source reuse permissions.",
    )
    quality_benchmark_path: Path = Field(
        default=Path("runs/quality_reviews.sqlite"),
        description="Private local database of human-reviewed quality calibration examples.",
    )
    quality_benchmark_max_examples: int = Field(
        default=1_000,
        ge=10,
        le=100_000,
        description="Maximum number of reviewed examples retained for calibration.",
    )
    quality_benchmark_retention_days: int = Field(
        default=365,
        ge=1,
        le=3650,
        description="Maximum age of locally retained quality reviews.",
    )
    quality_benchmark_cases_dir: Path = Field(
        default=Path("runs/quality_benchmark_cases"),
        description="Local directory of labeled gate-benchmark cases used for calibration.",
    )
    preflight_enabled: bool = Field(
        default=True,
        description="Validate the selected route and live dependencies before discovery starts.",
    )
    run_budget_enabled: bool = Field(
        default=True,
        description="Enforce the shared daily credit ceiling on direct run_pipeline.py runs.",
    )
    run_budget_path: Path = Field(
        default=Path("runs/run_budget.sqlite"),
        description="Shared SQLite budget ledger enforced by run_pipeline.py and scheduler.py.",
    )
    run_budget_max_daily_scraper_usd: Decimal = Field(
        default=Decimal("1.00"), ge=Decimal("0"),
        description="Hard per-UTC-day paid scraper charge ceiling across all runs.",
    )
    run_budget_max_daily_scraper_runs: int = Field(
        default=20, ge=0,
        description="Hard per-UTC-day paid scraper run-count ceiling across all runs.",
    )
    run_budget_max_daily_renders: int = Field(
        default=10, ge=0,
        description="Hard per-UTC-day live render ceiling across all runs.",
    )
    run_budget_max_daily_publish_attempts: int = Field(
        default=10, ge=0,
        description="Hard per-UTC-day publish-attempt ceiling across all runs.",
    )
    scheduler_runs_per_day: int = Field(
        default=1,
        ge=1,
        le=2,
        description="Discovery cycles the scheduler runs per UTC day (once or twice daily).",
    )
    max_daily_posts_per_destination: int = Field(
        default=2,
        ge=0,
        description="Per-destination daily post cap; 0 disables the scheduler frequency pre-gate.",
    )
    openai_api_key: str | None = Field(
        default=None,
        description="OpenAI API key used by LangChain OpenAI clients.",
    )
    llm_provider: Literal["openai", "ollama"] = Field(
        default="openai",
        description="LLM backend used for live strategist and optimizer agents.",
    )
    openai_model: str = Field(
        default="gpt-4o-mini",
        description="OpenAI model used for live strategist and optimizer canaries.",
    )
    openai_temperature: float = Field(
        default=0.2,
        ge=0,
        le=2,
        description="Sampling temperature for live strategist and optimizer calls.",
    )
    ollama_model: str = Field(
        default="qwen2.5:7b",
        description="Local Ollama model used when LLM_PROVIDER=ollama.",
    )
    ollama_base_url: HttpUrl = Field(
        default="http://localhost:11434",
        description="Base URL for the local Ollama server.",
    )

    scraper_api_key: str | None = Field(
        default=None,
        description="API key for the selected scraping provider.",
    )
    scraper_provider: Literal["generic", "apify"] = Field(
        default="generic",
        description="Scraping provider adapter used by ScraperService.",
    )
    scraper_base_url: HttpUrl = Field(
        default="https://api.sociavault.com",
        description="Base URL for the scraping provider API.",
    )
    scraper_recent_videos_path: str = Field(
        default="/videos/recent",
        description="Endpoint path for recent account video discovery.",
    )
    apify_api_base_url: HttpUrl = Field(
        default="https://api.apify.com/v2",
        description="Base URL for the Apify API.",
    )
    apify_tiktok_actor_id: str = Field(
        default="clockworks/tiktok-scraper",
        description="Apify Actor ID used for TikTok discovery.",
    )
    apify_youtube_shorts_actor_id: str = Field(
        default="streamers/youtube-shorts-scraper",
        description="Apify Actor ID used for YouTube Shorts discovery.",
    )
    apify_max_items: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Maximum videos requested from Apify per account canary run.",
    )
    apify_run_timeout_seconds: int = Field(
        default=120,
        ge=30,
        le=600,
        description="Maximum seconds Apify should wait for synchronous Actor results.",
    )
    apify_max_total_charge_usd: float = Field(
        default=0.05,
        gt=0,
        le=5,
        description="Hard Apify charge ceiling applied independently to every Actor run.",
    )
    apify_oldest_post_age_days: int = Field(
        default=30,
        ge=1,
        le=3650,
        description="Discovery freshness window supplied to actors that support it.",
    )
    scraper_max_concurrency: int = Field(
        default=1,
        ge=1,
        le=5,
        description="Maximum concurrent paid scraper runs across target accounts.",
    )
    scraper_cache_enabled: bool = Field(
        default=True,
        description="Reuse recent normalized discovery results to avoid duplicate paid runs.",
    )
    scraper_cache_ttl_seconds: int = Field(
        default=6 * 60 * 60,
        ge=0,
        description="Lifetime of a local discovery result before Apify is called again.",
    )
    scraper_cache_dir: Path = Field(
        default=Path("runs/.cache/scraper"),
        description="Private local cache for normalized scraper results.",
    )
    min_source_view_count: int = Field(
        default=100_000,
        ge=0,
        description="Minimum view count required before a source candidate can be selected.",
    )
    preferred_source_view_count: int = Field(
        default=500_000,
        ge=0,
        description="View-count target that receives ranking priority during source selection.",
    )
    min_source_action_score: int = Field(
        default=3,
        ge=0,
        description="Minimum tennis-action keyword score required for source selection.",
    )
    reject_preedited_source_formats: bool = Field(
        default=True,
        description="Reject ranking, countdown, and compilation edits with baked graphics.",
    )
    min_source_weighted_engagement_rate: float = Field(
        default=0.01,
        ge=0,
        le=1,
        description="Minimum weighted interaction rate when engagement metrics are present.",
    )
    min_source_duration_seconds: float = Field(
        default=30.0,
        ge=0,
        description="Minimum known source duration accepted for a candidate video.",
    )
    max_source_duration_seconds: float = Field(
        default=90.0,
        gt=0,
        description="Maximum known source duration accepted for a candidate video.",
    )
    max_source_age_days: int = Field(
        default=30,
        ge=1,
        le=3650,
        description="Maximum known source age accepted for current-trend discovery.",
    )
    source_download_timeout_seconds: float = Field(
        default=300.0,
        gt=0,
        description="Maximum wall-clock seconds for downloading one source video.",
    )
    source_cache_enabled: bool = Field(
        default=True,
        description="Cache acquired source media so probing and rendering share one download.",
    )
    source_cache_dir: Path = Field(
        default=Path("runs/.cache/sources"),
        description="Private local cache for acquired source MP4 files.",
    )
    source_cache_ttl_seconds: int = Field(
        default=24 * 60 * 60,
        ge=0,
        description="Lifetime of a locally cached source media file.",
    )
    source_url_dns_validation_enabled: bool = Field(
        default=True,
        description="Resolve source hosts and reject private-network destinations.",
    )
    provider_upload_dns_validation_enabled: bool = Field(
        default=True,
        description="Resolve provider-supplied upload hosts and reject private destinations.",
    )
    youtube_source_host_suffixes: Annotated[frozenset[str], NoDecode] = Field(
        default_factory=lambda: frozenset(
            {"youtube.com", "youtu.be", "googlevideo.com"}
        ),
        description="Trusted hostname suffixes accepted for YouTube source acquisition.",
    )
    tiktok_source_host_suffixes: Annotated[frozenset[str], NoDecode] = Field(
        default_factory=lambda: frozenset(
            {
                "tiktok.com",
                "tiktokcdn.com",
                "tiktokcdn-us.com",
                "byteoversea.com",
                "ibytedtos.com",
                "musical.ly",
            }
        ),
        description="Trusted hostname suffixes accepted for TikTok source acquisition.",
    )
    source_analysis_enabled: bool = Field(
        default=True,
        description="Probe top source candidates locally before strategy and rendering.",
    )
    source_analysis_candidate_limit: int = Field(
        default=2,
        ge=1,
        le=10,
        description="Maximum metadata-ranked candidates downloaded for local analysis.",
    )
    source_analysis_accepted_limit: int = Field(
        default=1,
        ge=1,
        le=5,
        description="Stop local analysis after this many candidates pass every quality gate.",
    )
    source_analysis_min_score: float = Field(
        default=55.0,
        ge=0,
        le=100,
        description="Minimum combined media quality score accepted for unattended editing.",
    )
    source_min_short_edge_pixels: int = Field(
        default=720,
        ge=240,
        description="Minimum probed resolution on the shorter source-video edge.",
    )
    source_min_long_edge_pixels: int = Field(
        default=1280,
        ge=320,
        description="Minimum probed resolution on the longer source-video edge.",
    )
    source_min_fps: float = Field(
        default=23.5,
        gt=0,
        description="Minimum probed frame rate accepted by the local media gate.",
    )
    source_reject_ambiguous_aspect_ratios: bool = Field(
        default=True,
        description="Reject square and 3:4/4:5 social crops that may already distort match footage.",
    )
    source_vertical_max_aspect_ratio: float = Field(
        default=0.65,
        gt=0,
        lt=1,
        description="Largest width/height ratio treated as a clean vertical source.",
    )
    source_landscape_min_aspect_ratio: float = Field(
        default=1.3,
        gt=1,
        description="Smallest width/height ratio treated as clean landscape footage.",
    )
    source_max_black_frame_ratio: float = Field(
        default=0.05,
        ge=0,
        le=1,
        description="Maximum fully black duration allowed in a source candidate.",
    )
    source_min_mean_motion: float = Field(
        default=1.5, ge=0, le=100,
        description="Reject static or slideshow footage whose mean sampled motion is below this floor.",
    )
    source_analysis_timeout_seconds: float = Field(
        default=120.0,
        gt=0,
        description="Maximum time for each local ffprobe or FFmpeg analysis pass.",
    )
    source_motion_sample_fps: float = Field(
        default=2.0,
        gt=0,
        le=10,
        description="Low-resolution sample rate used for inexpensive motion analysis.",
    )
    ffmpeg_bin: str = Field(
        default="ffmpeg",
        description="FFmpeg executable used for local source analysis.",
    )
    ffprobe_bin: str = Field(
        default="ffprobe",
        description="FFprobe executable used for media validation.",
    )
    source_vision_enabled: bool = Field(
        default=False,
        description="Use a local Ollama vision model to verify visible tennis action.",
    )
    source_vision_required: bool = Field(
        default=False,
        description="Reject candidates when local semantic vision assessment is unavailable.",
    )
    source_vision_model: str = Field(
        default="qwen2.5vl:3b",
        description="Local Ollama vision model used for sampled-frame assessment.",
    )
    source_vision_frame_count: int = Field(
        default=8,
        ge=4,
        le=16,
        description="Number of timestamp-spaced JPEG frames sent to local vision.",
    )
    source_vision_timeout_seconds: float = Field(
        default=240.0,
        gt=0,
        description="Maximum time allowed for one local Ollama vision assessment.",
    )
    source_vision_context_tokens: int = Field(
        default=8192,
        ge=4096,
        le=32768,
        description="Ollama context window reserved for sampled frames and structured output.",
    )
    ytdlp_format: str = Field(
        default="bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        description="yt-dlp format selector used for source video downloads.",
    )

    render_api_key: str | None = Field(
        default=None,
        description="API key for the selected cloud rendering provider.",
    )
    render_provider: RenderProvider = Field(
        default=RenderProvider.REMOTION,
        description="Default rendering provider used by the renderer service.",
    )
    render_base_url: HttpUrl = Field(
        default="https://api.shotstack.io",
        description="Base URL for the cloud rendering provider API.",
    )
    render_submit_path: str = Field(
        default="/render",
        description="Endpoint path for submitting render jobs.",
    )
    render_output_dir: Path = Field(
        default=Path("runs"),
        description="Root directory the Remotion renderer writes MP4s into; also the "
        "containment root validated before local approval and publishing.",
    )
    remotion_project_dir: Path = Field(
        default=Path("watermark"),
        description="Directory of the Remotion project used for self-hosted rendering.",
    )
    remotion_composition_id: str = Field(
        default="AlcarazEdit",
        description="Remotion composition id rendered for the final edit.",
    )
    remotion_render_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        description="Maximum wall-clock seconds for a single Remotion render invocation.",
    )
    remotion_node_bin: str = Field(
        default="node",
        description="Node.js executable used to run the Remotion render script.",
    )
    remotion_bundle_cache_dir: Path = Field(
        default=Path("watermark/.cache/remotion-bundle"),
        description="Persistent Remotion bundle directory reused between local renders.",
    )
    remotion_render_lock_path: Path = Field(
        default=Path("watermark/.cache/render.lock"),
        description="Cross-process lock that prevents concurrent bundle-cache corruption.",
    )
    remotion_render_concurrency: int = Field(
        default=2,
        ge=1,
        le=8,
        description="Maximum Chromium render concurrency passed to Remotion.",
    )
    render_burn_hook_text: bool = Field(
        default=False,
        description="Burn strategist hook text into the video; disabled to keep match footage clean.",
    )

    telegram_bot_token: str | None = Field(
        default=None,
        description="Telegram bot token used by the human approval service.",
    )
    telegram_chat_id: str | None = Field(
        default=None,
        description="Telegram chat ID that receives approval requests.",
    )
    telegram_allowed_user_ids: Annotated[frozenset[int], NoDecode] = Field(
        default_factory=frozenset,
        description="Telegram user IDs allowed to approve or reject videos.",
    )
    telegram_api_base_url: HttpUrl = Field(
        default="https://api.telegram.org",
        description="Base URL for Telegram Bot API calls.",
    )
    telegram_poll_timeout_seconds: int = Field(
        default=25,
        ge=1,
        le=50,
        description="Long-poll timeout for Telegram callback updates.",
    )
    telegram_approval_timeout_seconds: float = Field(
        default=900.0,
        gt=0,
        description="Maximum time to wait for human approval before timing out.",
    )
    telegram_max_video_bytes: int = Field(
        default=50 * 1024 * 1024,
        ge=1,
        description="Maximum rendered video size sent to Telegram; larger files fail approval closed.",
    )
    telegram_poll_lock_path: Path = Field(
        default=Path("runs/.telegram-poll.lock"),
        description="Local lock preventing multiple workers from consuming one bot update stream.",
    )

    request_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        description="Default HTTP client timeout for outbound API calls.",
    )
    publisher_max_video_bytes: int = Field(
        default=500 * 1024 * 1024,
        ge=1_000_000,
        description="Maximum rendered video size accepted for approval and publishing.",
    )

    oauth_refresh_enabled: bool = Field(
        default=False,
        description="Refresh publisher OAuth access tokens from a private token store "
        "before use; when false, publishers use the static *_ACCESS_TOKEN env values.",
    )
    oauth_token_store_path: Path = Field(
        default=Path("runs/.secrets/oauth_tokens.json"),
        description="Private 0600 JSON store of refreshable YouTube/TikTok OAuth token pairs.",
    )
    oauth_expiry_skew_seconds: int = Field(
        default=300,
        ge=0,
        le=3600,
        description="Refresh an access token this many seconds before it actually expires.",
    )

    youtube_access_token: str | None = Field(
        default=None,
        description="OAuth access token for YouTube Data API v3 publishing.",
    )
    youtube_upload_base_url: HttpUrl = Field(
        default="https://www.googleapis.com/upload/youtube/v3",
        description="Base URL for YouTube resumable video uploads.",
    )
    youtube_api_base_url: HttpUrl = Field(
        default="https://www.googleapis.com/youtube/v3",
        description="Base URL for YouTube video status queries.",
    )
    youtube_privacy_status: Literal["private", "unlisted", "public"] = Field(
        default="private",
        description="Visibility for a YouTube upload; private is the safe canary default.",
    )
    youtube_chunk_size_bytes: int = Field(
        default=8 * 1024 * 1024,
        ge=256 * 1024,
        description="Chunk size used for YouTube resumable video upload PUTs.",
    )
    youtube_upload_host_suffixes: Annotated[frozenset[str], NoDecode] = Field(
        default_factory=lambda: frozenset({"googleapis.com"}),
        description="Trusted hosts allowed to receive YouTube media and bearer tokens.",
    )
    youtube_processing_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        description="Maximum time to wait for YouTube to finish processing an upload.",
    )
    youtube_processing_poll_interval_seconds: float = Field(
        default=5.0,
        ge=1.0,
        le=30.0,
        description="Delay between YouTube processing status requests.",
    )

    tiktok_access_token: str | None = Field(
        default=None,
        description="OAuth access token for TikTok Content Posting API.",
    )
    tiktok_api_base_url: HttpUrl = Field(
        default="https://open.tiktokapis.com",
        description="Base URL for TikTok Content Posting API.",
    )
    tiktok_publish_path: str = Field(
        default="/v2/post/publish/video/init/",
        description="Endpoint path for TikTok video publish initialization.",
    )
    tiktok_creator_info_path: str = Field(
        default="/v2/post/publish/creator_info/query/",
        description="Endpoint path for current TikTok account publishing permissions.",
    )
    tiktok_publish_status_path: str = Field(
        default="/v2/post/publish/status/fetch/",
        description="Endpoint path used to poll TikTok processing and moderation status.",
    )
    tiktok_video_query_path: str = Field(
        default="/v2/video/query/",
        description="Endpoint path used to resolve a confirmed TikTok share URL.",
    )
    tiktok_upload_host_suffixes: Annotated[frozenset[str], NoDecode] = Field(
        default_factory=lambda: frozenset({"tiktokapis.com"}),
        description="Trusted host suffixes accepted for TikTok pre-signed media uploads.",
    )
    tiktok_publish_status_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        description="Maximum time to wait for TikTok processing and moderation.",
    )
    tiktok_publish_poll_interval_seconds: float = Field(
        default=5.0,
        ge=2.0,
        le=30.0,
        description="Delay between TikTok status requests, respecting rate limits.",
    )
    tiktok_publish_enabled: bool = Field(
        default=False,
        description="Gate live TikTok publishing until the FILE_UPLOAD flow is verified "
        "with real credentials; when false a live TikTok target fails fast.",
    )
    tiktok_privacy_level: TikTokPrivacyLevel = Field(
        default=TikTokPrivacyLevel.SELF_ONLY,
        description="Explicit privacy choice shown at approval and validated against creator info.",
    )
    tiktok_post_options_confirmed: bool = Field(
        default=False,
        description="Explicit per-run confirmation that the displayed TikTok post choices were selected.",
    )
    tiktok_client_audited: bool = Field(
        default=False,
        description="Whether TikTok has approved the client for non-private Direct Post visibility.",
    )
    tiktok_allow_comment: bool = Field(
        default=False,
        description="Request comments when the current creator account allows them.",
    )
    tiktok_allow_duet: bool = Field(
        default=False,
        description="Request Duets when the current creator account allows them.",
    )
    tiktok_allow_stitch: bool = Field(
        default=False,
        description="Request Stitches when the current creator account allows them.",
    )
    source_rights_confirmed: bool = Field(
        default=False,
        description="Explicit operator confirmation that source footage/audio may be republished.",
    )
    approved_source_accounts: Annotated[frozenset[str], NoDecode] = Field(
        default_factory=frozenset,
        description="Source accounts for which the operator has documented reuse rights.",
    )
    allow_public_posts: bool = Field(
        default=False,
        description="Master opt-in for public/non-private visibility. When false, every "
        "live post is forced to a private/unlisted (YouTube) or SELF_ONLY (TikTok) "
        "audience; even when true the first authorized post to a platform stays "
        "private so the first live post is never public.",
    )

    @property
    def use_mock_scraper(self) -> bool:
        """Resolve scraper mock behavior from service override or global default."""

        return self.mock_mode if self.mock_scraper is None else self.mock_scraper

    @property
    def use_mock_strategist(self) -> bool:
        """Resolve strategist mock behavior from service override or global default."""

        return self.mock_mode if self.mock_strategist is None else self.mock_strategist

    @property
    def use_mock_renderer(self) -> bool:
        """Resolve renderer mock behavior from service override or global default."""

        return self.mock_mode if self.mock_renderer is None else self.mock_renderer

    @property
    def use_mock_telegram(self) -> bool:
        """Resolve Telegram mock behavior from service override or global default."""

        return self.mock_mode if self.mock_telegram is None else self.mock_telegram

    @property
    def use_mock_optimizer(self) -> bool:
        """Resolve optimizer mock behavior from service override or global default."""

        return self.mock_mode if self.mock_optimizer is None else self.mock_optimizer

    @property
    def use_mock_publisher(self) -> bool:
        """Resolve publisher mock behavior from service override or global default."""

        return self.mock_mode if self.mock_publisher is None else self.mock_publisher

    @field_validator("telegram_allowed_user_ids", mode="before")
    @classmethod
    def parse_telegram_allowed_user_ids(cls, value: object) -> object:
        """Accept comma-separated Telegram user IDs from environment variables."""

        if value is None or value == "":
            return frozenset()
        if isinstance(value, str):
            return frozenset(
                int(part.strip())
                for part in value.split(",")
                if part.strip()
            )
        return value

    @field_validator(
        "youtube_source_host_suffixes",
        "tiktok_source_host_suffixes",
        "youtube_upload_host_suffixes",
        "tiktok_upload_host_suffixes",
        "approved_source_accounts",
        mode="before",
    )
    @classmethod
    def parse_host_suffixes(cls, value: object) -> object:
        """Accept comma-separated trusted hostname suffixes from environment variables."""

        if isinstance(value, str):
            return frozenset(
                part.strip().casefold().lstrip(".@")
                for part in value.split(",")
                if part.strip()
            )
        return value

    @field_validator("approved_source_accounts")
    @classmethod
    def normalize_approved_source_accounts(
        cls,
        value: frozenset[str],
    ) -> frozenset[str]:
        return frozenset(account.casefold().lstrip("@") for account in value)

    @model_validator(mode="after")
    def validate_live_runtime_safety(self) -> "Settings":
        """Reject mock/live combinations that can bypass the human gate."""

        if self.use_mock_telegram and not self.use_mock_publisher:
            raise ValueError(
                "MOCK_TELEGRAM=true cannot be combined with MOCK_PUBLISHER=false; "
                "live publishing requires a real human approval service"
            )

        if self.use_mock_renderer and not self.use_mock_publisher:
            raise ValueError(
                "MOCK_RENDERER=true cannot be combined with MOCK_PUBLISHER=false; "
                "an unvalidated mock render must never reach a live destination"
            )

        if not self.use_mock_publisher and not self.source_rights_confirmed:
            raise ValueError(
                "SOURCE_RIGHTS_CONFIRMED=true is required before live publishing"
            )
        if not self.use_mock_publisher and not self.approved_source_accounts:
            raise ValueError(
                "APPROVED_SOURCE_ACCOUNTS is required before live publishing"
            )

        if not self.use_mock_telegram and not self.telegram_allowed_user_ids:
            raise ValueError(
                "TELEGRAM_ALLOWED_USER_IDS is required when Telegram approval is live"
            )

        if self.tiktok_publish_enabled and not self.tiktok_post_options_confirmed:
            raise ValueError(
                "TIKTOK_POST_OPTIONS_CONFIRMED=true is required for live Direct Post"
            )
        if (
            self.tiktok_publish_enabled
            and not self.tiktok_client_audited
            and self.tiktok_privacy_level != TikTokPrivacyLevel.SELF_ONLY
        ):
            raise ValueError("unaudited TikTok clients may only publish with SELF_ONLY privacy")

        if not self.use_mock_publisher and not self.allow_public_posts:
            if self.youtube_privacy_status == "public":
                raise ValueError(
                    "YOUTUBE_PRIVACY_STATUS=public requires ALLOW_PUBLIC_POSTS=true"
                )
            if self.tiktok_privacy_level != TikTokPrivacyLevel.SELF_ONLY:
                raise ValueError(
                    "a non-SELF_ONLY TIKTOK_PRIVACY_LEVEL requires ALLOW_PUBLIC_POSTS=true"
                )

        if self.youtube_chunk_size_bytes % (256 * 1024) != 0:
            raise ValueError("YOUTUBE_CHUNK_SIZE_BYTES must be a multiple of 256 KiB")

        if self.preferred_source_view_count < self.min_source_view_count:
            raise ValueError(
                "PREFERRED_SOURCE_VIEW_COUNT must be greater than or equal to "
                "MIN_SOURCE_VIEW_COUNT"
            )

        if self.max_source_duration_seconds <= self.min_source_duration_seconds:
            raise ValueError(
                "MAX_SOURCE_DURATION_SECONDS must be greater than "
                "MIN_SOURCE_DURATION_SECONDS"
            )

        if self.source_vision_required and not self.source_vision_enabled:
            raise ValueError(
                "SOURCE_VISION_REQUIRED=true requires SOURCE_VISION_ENABLED=true"
            )
        if self.source_vision_enabled and not self.source_analysis_enabled:
            raise ValueError(
                "SOURCE_VISION_ENABLED=true requires SOURCE_ANALYSIS_ENABLED=true; "
                "vision runs only inside local media analysis"
            )
        if self.source_analysis_accepted_limit > self.source_analysis_candidate_limit:
            raise ValueError(
                "SOURCE_ANALYSIS_ACCEPTED_LIMIT cannot exceed SOURCE_ANALYSIS_CANDIDATE_LIMIT"
            )

        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached runtime settings."""

    return Settings()
