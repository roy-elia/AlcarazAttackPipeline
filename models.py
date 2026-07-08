"""Pydantic data contracts for the Alcaraz Attack pipeline.

This module defines only structural handoff schemas and graph state. It does
not contain API clients, orchestration nodes, or business workflow execution.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    ValidationInfo,
    computed_field,
    field_validator,
    model_validator,
)


MIN_ACCEPTABLE_SOURCE_SECONDS = 15.0
MIN_TARGET_RENDER_SECONDS = 30.0
MAX_TARGET_RENDER_SECONDS = 45.0
MIN_PACING_SECONDS = 1.5
MAX_PACING_SECONDS = 2.0
VERTICAL_ASPECT_RATIO = "9:16"
VERTICAL_WIDTH = 1080
VERTICAL_HEIGHT = 1920


class StrictSchema(BaseModel):
    """Base model for strict inter-agent contracts."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
        validate_assignment=True,
    )


class PipelineStage(str, Enum):
    """Canonical graph stages used to route LangGraph state."""

    DISCOVERY = "discovery"
    SCOUTED = "scouted"
    STRATEGY = "strategy"
    RENDERING = "rendering"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    PUBLISHED = "published"
    FAILED = "failed"


class Platform(str, Enum):
    """Supported source and publishing platforms."""

    YOUTUBE_SHORTS = "youtube_shorts"
    TIKTOK = "tiktok"


class ScrapingProvider(str, Enum):
    """Supported cloud scraping providers."""

    SOCIAVAULT = "sociavault"
    SCRAPEBADGER = "scrapebadger"


class RenderProvider(str, Enum):
    """Supported video rendering providers."""

    VEED = "veed"
    SHOTSTACK = "shotstack"
    REMOTION = "remotion"


class ApprovalDecision(str, Enum):
    """Human approval gate decisions."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class FactVerificationStatus(str, Enum):
    """Verification status for a factual claim extracted from transcript text."""

    NOT_REQUIRED = "not_required"
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    REJECTED = "rejected"


class FactCheckItem(StrictSchema):
    """A transcript claim and its factual verification state."""

    claim: str = Field(
        ...,
        min_length=1,
        description="The statement extracted from the source video transcript.",
    )
    status: FactVerificationStatus = Field(
        ...,
        description="The verification outcome for the extracted claim.",
    )
    source_url: HttpUrl | None = Field(
        default=None,
        description="The URL proving or disproving the claim, when available.",
    )
    verified_at: datetime | None = Field(
        default=None,
        description="The timestamp when the claim was verified or rejected.",
    )

    @model_validator(mode="after")
    def verified_items_require_evidence(self) -> "FactCheckItem":
        """Require evidence metadata for claims marked as verified or rejected."""

        if self.status in {
            FactVerificationStatus.VERIFIED,
            FactVerificationStatus.REJECTED,
        }:
            if self.source_url is None:
                raise ValueError("verified or rejected fact checks require source_url")
            if self.verified_at is None:
                raise ValueError("verified or rejected fact checks require verified_at")
        return self


class SourceVideoAsset(StrictSchema):
    """Scout handoff describing one un-watermarked source video asset."""

    platform: Platform = Field(
        ...,
        description="The platform where the source video was discovered.",
    )
    origin_account: str = Field(
        ...,
        min_length=1,
        description="The AEP username or account identifier that posted the source video.",
    )
    video_url: HttpUrl = Field(
        ...,
        description="Direct link to the un-watermarked source media file.",
    )
    view_count: int = Field(
        ...,
        ge=0,
        description="Total view count reported by the scraping provider.",
    )
    comment_count: int = Field(
        ...,
        ge=0,
        description="Total comment count reported by the scraping provider.",
    )
    save_count: int = Field(
        ...,
        ge=0,
        description="Total save count reported by the scraping provider.",
    )
    audio_id: str = Field(
        ...,
        min_length=1,
        description="Source platform audio or sound identifier.",
    )
    raw_transcript: str = Field(
        ...,
        min_length=1,
        description="Transcript text returned by the scraping provider.",
    )

    @computed_field(return_type=int)
    @property
    def engagement_score(self) -> int:
        """Views + comments * 5 + saves * 10."""

        return self.view_count + (self.comment_count * 5) + (self.save_count * 10)


class VideoEditClip(StrictSchema):
    """One clip block in the planned short-form edit timeline."""

    start_time: float = Field(
        ...,
        ge=0,
        description="Clip start time in seconds within the source video.",
    )
    end_time: float = Field(
        ...,
        gt=0,
        description="Clip end time in seconds within the source video.",
    )
    overlay_text: str | None = Field(
        default=None,
        description="Optional burned-in text to display during this clip.",
    )

    @computed_field(return_type=float)
    @property
    def duration_seconds(self) -> float:
        """Clip duration in seconds."""

        return round(self.end_time - self.start_time, 3)

    @field_validator("end_time")
    @classmethod
    def end_time_must_follow_start_time(
        cls,
        value: float,
        info: ValidationInfo,
    ) -> float:
        """Ensure each edit block has a positive duration."""

        start_time = info.data.get("start_time")
        if start_time is not None and value <= start_time:
            raise ValueError("end_time must be greater than start_time")
        return value


class CreativeBrief(StrictSchema):
    """Strategist handoff consumed by the video editing agent."""

    source: SourceVideoAsset = Field(
        ...,
        description="The selected source asset this creative plan is based on.",
    )
    hook_text: str = Field(
        ...,
        min_length=1,
        description="The front-loaded hook text promised in the first three seconds.",
    )
    clips: list[VideoEditClip] = Field(
        ...,
        min_length=1,
        description="Sequential clip blocks that make up the final edit.",
    )
    fact_checks: list[FactCheckItem] = Field(
        default_factory=list,
        description="Verification records for transcript-derived factual claims.",
    )

    @model_validator(mode="after")
    def validate_total_duration(self) -> "CreativeBrief":
        """Require a 30-45 second aggregate edit duration."""

        total_duration = sum(clip.duration_seconds for clip in self.clips)
        if total_duration < MIN_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"combined clip duration must be at least {MIN_TARGET_RENDER_SECONDS} seconds"
            )
        if total_duration > MAX_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"combined clip duration must not exceed {MAX_TARGET_RENDER_SECONDS} seconds"
            )
        return self

    @model_validator(mode="after")
    def validate_visual_pacing_frequency(self) -> "CreativeBrief":
        """Enforce 1.5-2.0 second visual pacing intervals between edit events."""

        sorted_clips = sorted(self.clips, key=lambda clip: clip.start_time)
        previous_event_time = 0.0

        for clip in sorted_clips:
            clip_gap = clip.start_time - previous_event_time
            if clip_gap < 0:
                raise ValueError("clips must not overlap or move backward in time")
            if clip_gap and not (MIN_PACING_SECONDS <= clip_gap <= MAX_PACING_SECONDS):
                raise ValueError(
                    "gap between sequential clips must stay within the "
                    f"{MIN_PACING_SECONDS}-{MAX_PACING_SECONDS} second cadence"
                )

            if not (MIN_PACING_SECONDS <= clip.duration_seconds <= MAX_PACING_SECONDS):
                raise ValueError(
                    "each clip duration must stay within the "
                    f"{MIN_PACING_SECONDS}-{MAX_PACING_SECONDS} second visual cadence"
                )

            previous_event_time = clip.end_time

        overlay_times = [
            clip.start_time for clip in sorted_clips if clip.overlay_text is not None
        ]
        for previous_overlay, current_overlay in zip(overlay_times, overlay_times[1:]):
            overlay_gap = current_overlay - previous_overlay
            if not (MIN_PACING_SECONDS <= overlay_gap <= MAX_PACING_SECONDS):
                raise ValueError(
                    "gap between sequential text overlays must stay within the "
                    f"{MIN_PACING_SECONDS}-{MAX_PACING_SECONDS} second cadence"
                )

        return self

    @field_validator("fact_checks")
    @classmethod
    def disallow_unresolved_fact_checks(
        cls,
        value: list[FactCheckItem],
    ) -> list[FactCheckItem]:
        """Prevent unverified or rejected factual claims from entering a brief."""

        invalid_statuses = {
            FactVerificationStatus.UNVERIFIED,
            FactVerificationStatus.REJECTED,
        }
        if any(item.status in invalid_statuses for item in value):
            raise ValueError("CreativeBrief cannot contain unverified or rejected fact checks")
        return value


class RenderedAsset(StrictSchema):
    """Editor handoff describing a render provider job and result."""

    provider: RenderProvider = Field(
        ...,
        description="The cloud rendering provider used for this output.",
    )
    render_id: str = Field(
        ...,
        min_length=1,
        description="Provider render job identifier.",
    )
    cdn_url: HttpUrl | None = Field(
        default=None,
        description="CDN URL for the rendered MP4, once rendering succeeds.",
    )
    output_path: str | None = Field(
        default=None,
        description="Absolute local filesystem path to the rendered MP4 for self-hosted renders.",
    )
    error_message: str | None = Field(
        default=None,
        description="Provider error details when rendering fails.",
    )


class OptimizedMetadata(StrictSchema):
    """Optimizer handoff containing platform-specific SEO metadata."""

    platform: Platform = Field(
        ...,
        description="Publishing platform this metadata is optimized for.",
    )
    title: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="SEO-optimized title or title-equivalent metadata.",
    )
    caption: str = Field(
        ...,
        min_length=1,
        max_length=2200,
        description="Platform-specific caption or description text.",
    )
    hashtags: list[str] = Field(
        default_factory=list,
        max_length=12,
        description="Platform-specific hashtag payload.",
    )

    @field_validator("hashtags")
    @classmethod
    def hashtags_must_not_be_blank(cls, value: list[str]) -> list[str]:
        """Reject empty hashtag tokens."""

        if any(not hashtag.strip() for hashtag in value):
            raise ValueError("hashtags cannot contain blank entries")
        return value


class PipelineState(StrictSchema):
    """Central LangGraph state container for the full execution flow."""

    current_stage: PipelineStage = Field(
        default=PipelineStage.DISCOVERY,
        description="Current stage of the LangGraph execution flow.",
    )
    target_platform: Platform = Field(
        ...,
        description="Primary publishing platform for this pipeline run.",
    )
    target_accounts: list[str] = Field(
        ...,
        min_length=1,
        description="AEP usernames or account identifiers to scrape.",
    )
    scouted_videos: list[SourceVideoAsset] = Field(
        default_factory=list,
        description="Source assets selected by the Scout agent.",
    )
    active_brief: CreativeBrief | None = Field(
        default=None,
        description="Creative strategy currently selected for rendering.",
    )
    render_output: RenderedAsset | None = Field(
        default=None,
        description="Rendered video asset returned by the editing provider.",
    )
    approval_status: ApprovalDecision = Field(
        default=ApprovalDecision.PENDING,
        description="Human approval state for the rendered asset.",
    )
    published_urls: dict[Platform, HttpUrl] = Field(
        default_factory=dict,
        description="Published URLs keyed by platform after successful upload.",
    )
    optimized_metadata: dict[Platform, OptimizedMetadata] = Field(
        default_factory=dict,
        description="SEO metadata generated by the optimizer, keyed by platform.",
    )
    logs: list[str] = Field(
        default_factory=list,
        description="Human-readable execution notes accumulated by graph nodes.",
    )

    @field_validator("target_accounts")
    @classmethod
    def target_accounts_must_be_unique(cls, value: list[str]) -> list[str]:
        """Avoid duplicate Scout requests for the same source account."""

        normalized_accounts = [account.lower() for account in value]
        if len(set(normalized_accounts)) != len(normalized_accounts):
            raise ValueError("target_accounts must be unique")
        return value

    @model_validator(mode="after")
    def validate_stage_requirements(self) -> "PipelineState":
        """Ensure graph state does not advance without required handoffs."""

        if self.current_stage in {
            PipelineStage.SCOUTED,
            PipelineStage.STRATEGY,
            PipelineStage.RENDERING,
            PipelineStage.AWAITING_APPROVAL,
            PipelineStage.APPROVED,
            PipelineStage.PUBLISHED,
        } and not self.scouted_videos:
            raise ValueError(f"{self.current_stage.value} state requires scouted_videos")

        if self.current_stage in {
            PipelineStage.STRATEGY,
            PipelineStage.RENDERING,
            PipelineStage.AWAITING_APPROVAL,
            PipelineStage.APPROVED,
            PipelineStage.PUBLISHED,
        } and self.active_brief is None:
            raise ValueError(f"{self.current_stage.value} state requires active_brief")

        if self.current_stage in {
            PipelineStage.AWAITING_APPROVAL,
            PipelineStage.APPROVED,
            PipelineStage.PUBLISHED,
        } and self.render_output is None:
            raise ValueError(f"{self.current_stage.value} state requires render_output")

        if self.current_stage in {
            PipelineStage.PUBLISHED,
        } and self.approval_status != ApprovalDecision.APPROVED:
            raise ValueError(f"{self.current_stage.value} state requires approval_status=approved")

        if self.current_stage in {
            PipelineStage.AWAITING_APPROVAL,
            PipelineStage.APPROVED,
            PipelineStage.PUBLISHED,
        } and not self.optimized_metadata:
            raise ValueError(f"{self.current_stage.value} state requires optimized_metadata")

        return self
