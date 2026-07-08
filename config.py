"""Environment-backed configuration for external service wrappers."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, HttpUrl, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from models import RenderProvider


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
    scraper_base_url: HttpUrl = Field(
        default="https://api.sociavault.com",
        description="Base URL for the scraping provider API.",
    )
    scraper_recent_videos_path: str = Field(
        default="/videos/recent",
        description="Endpoint path for recent account video discovery.",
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

    request_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        description="Default HTTP client timeout for outbound API calls.",
    )
    publisher_allowed_video_hosts: Annotated[frozenset[str], NoDecode] = Field(
        default_factory=frozenset,
        description="Allowed hostnames for rendered video URLs used by live publishers.",
    )
    publisher_max_video_bytes: int = Field(
        default=500 * 1024 * 1024,
        ge=1_000_000,
        description="Maximum rendered video download size accepted by live publishers.",
    )

    youtube_access_token: str | None = Field(
        default=None,
        description="OAuth access token for YouTube Data API v3 publishing.",
    )
    youtube_upload_base_url: HttpUrl = Field(
        default="https://www.googleapis.com/upload/youtube/v3",
        description="Base URL for YouTube resumable video uploads.",
    )
    youtube_chunk_size_bytes: int = Field(
        default=8 * 1024 * 1024,
        ge=256 * 1024,
        description="Chunk size used for YouTube resumable video upload PUTs.",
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

    @field_validator("publisher_allowed_video_hosts", mode="before")
    @classmethod
    def parse_publisher_allowed_video_hosts(cls, value: object) -> object:
        """Accept comma-separated hostnames from environment variables."""

        if value is None or value == "":
            return frozenset()
        if isinstance(value, str):
            return frozenset(
                part.strip().lower()
                for part in value.split(",")
                if part.strip()
            )
        return value

    @model_validator(mode="after")
    def validate_live_runtime_safety(self) -> "Settings":
        """Reject mock/live combinations that can bypass the human gate."""

        if self.use_mock_telegram and not self.use_mock_publisher:
            raise ValueError(
                "MOCK_TELEGRAM=true cannot be combined with MOCK_PUBLISHER=false; "
                "live publishing requires a real human approval service"
            )

        if not self.use_mock_telegram and not self.telegram_allowed_user_ids:
            raise ValueError(
                "TELEGRAM_ALLOWED_USER_IDS is required when Telegram approval is live"
            )

        if not self.use_mock_publisher and not self.publisher_allowed_video_hosts:
            raise ValueError(
                "PUBLISHER_ALLOWED_VIDEO_HOSTS is required when publishing is live"
            )

        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached runtime settings."""

    return Settings()
