"""LangGraph orchestration for the Alcaraz Attack pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any, Callable

from langgraph.config import get_config
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from config import get_settings

try:
    from langgraph.checkpoint.memory import MemorySaver
except ImportError:  # pragma: no cover - compatibility for newer LangGraph aliases
    from langgraph.checkpoint.memory import InMemorySaver as MemorySaver

from agents.strategist import run_strategist
from models import (
    ApprovalDecision,
    DiscoveryMode,
    OptimizedMetadata,
    Platform,
    PipelineStage,
    PipelineState,
    SourceVideoAsset,
)
from services.renderer import VideoRenderService
from services.scraper import ScraperService
from services.publisher import PublishingService, TikTokPublisher
from services.audit import AuditService
from services.downloader import SourceDownloadService
from services.llm import create_structured_llm, structured_output_instructions
from services.media_analysis import SourceMediaAnalysisService
from services.preflight import PreflightService
from services.rights_ledger import RightsLedger
from services.publish_ledger import PublishLedger
from services.source_quality import (
    canonical_source_key,
    filter_source_quality,
    source_quality_sort_key,
)


SAFE_THREAD_ID_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")
SCOUT_NO_CANDIDATES_LOG = "Scout found no source videos that met the quality gates."


async def preflight_node(state: PipelineState) -> dict:
    """Validate this route before a scraper can launch a paid Actor run."""

    state = PipelineState.model_validate(state)
    settings = get_settings()
    if not settings.preflight_enabled:
        return {"logs": [*state.logs, "Preflight checks are disabled."]}
    try:
        async with PreflightService(settings=settings) as preflight:
            checks = await preflight.validate(state)
    except Exception as exc:  # noqa: BLE001 - converted into a safe graph failure
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                *state.logs,
                f"Preflight failed: {str(exc)[:500]}",
            ],
        }
        _audit_transition("preflight_failed", state, update)
        return update

    update = {
        "logs": [*state.logs, f"Preflight passed: {', '.join(checks)}."],
    }
    _audit_transition("preflight_completed", state, update)
    return update


async def scout_node(state: PipelineState) -> dict:
    """Agent 1: fetch recent videos for every configured target account."""

    state = PipelineState.model_validate(state)
    settings = get_settings()

    async with ScraperService(settings=settings) as scraper:
        try:
            if state.discovery_mode == DiscoveryMode.SEARCH:
                scouted_videos = await scraper.search_recent_videos(
                    queries=state.target_accounts,
                    platform=state.source_platform,
                )
            else:
                scouted_videos = await scraper.fetch_recent_profiles(
                    accounts=state.target_accounts,
                    platform=state.source_platform,
                )
        except Exception as exc:  # noqa: BLE001 - redact provider details at graph boundary
            update = {
                "current_stage": PipelineStage.FAILED.value,
                "logs": [
                    *state.logs,
                    f"Scout discovery failed with {exc.__class__.__name__}.",
                ],
            }
            _audit_transition("scout_failed", state, update)
            return update

    scouted_videos, quality_logs = filter_source_quality(
        scouted_videos,
        settings=settings,
    )
    if not settings.use_mock_publisher:
        before_rights_count = len(scouted_videos)
        rights_ledger = RightsLedger(settings.rights_ledger_path)
        scouted_videos = [
            video
            for video in scouted_videos
            if video.origin_account.casefold().lstrip("@")
            in settings.approved_source_accounts
            and rights_ledger.active_grant_for(
                source_account=video.origin_account,
                source_platform=video.platform,
                destination_platform=state.destination_platform,
            )
            is not None
        ]
        if before_rights_count != len(scouted_videos):
            quality_logs.append(
                f"Filtered {before_rights_count - len(scouted_videos)} sources outside "
                "the approved reuse-rights account list."
            )
    published_source_keys = PublishLedger(settings=settings).successful_source_keys(
        source_platform=state.source_platform,
        destination_platform=state.destination_platform,
    )
    before_history_count = len(scouted_videos)
    scouted_videos = [
        video
        for video in scouted_videos
        if canonical_source_key(video) not in published_source_keys
    ]
    if before_history_count != len(scouted_videos):
        quality_logs.append(
            f"Filtered {before_history_count - len(scouted_videos)} sources already "
            f"published to {state.destination_platform.value}."
        )
    scouted_videos.sort(
        key=lambda video: source_quality_sort_key(video, settings=settings),
        reverse=True,
    )
    discovered_count = len(scouted_videos)
    scouted_videos = scouted_videos[: settings.source_analysis_candidate_limit]

    download_filter_count = len(scouted_videos)
    if scouted_videos:
        if settings.source_analysis_enabled and not settings.use_mock_scraper:
            async with SourceMediaAnalysisService(settings=settings) as analyzer:
                scouted_videos, analysis_logs = await analyzer.analyze_candidates(
                    scouted_videos
                )
            quality_logs.extend(analysis_logs)
        elif not settings.use_mock_renderer:
            scouted_videos = await _filter_downloadable_videos(
                scouted_videos,
                settings=settings,
            )

    if not scouted_videos:
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                *state.logs,
                *quality_logs,
                SCOUT_NO_CANDIDATES_LOG,
            ],
        }
        _audit_transition("scout_failed", state, update)
        return update

    scouted_videos.sort(
        key=lambda video: source_quality_sort_key(video, settings=settings),
        reverse=True,
    )
    update = {
        "scouted_videos": [
            video.model_dump(mode="json", exclude_computed_fields=True)
            for video in scouted_videos
        ],
        "current_stage": PipelineStage.SCOUTED.value,
        "logs": [
            *state.logs,
            f"Scout selected {len(scouted_videos)} {state.source_platform.value} "
            f"videos using {state.discovery_mode.value} discovery.",
            *quality_logs,
            *(
                [
                    f"Bounded local analysis to the top {len(scouted_videos)} of "
                    f"{discovered_count} metadata-qualified candidates."
                ]
                if discovered_count > len(scouted_videos)
                else []
            ),
            *(
                [
                    f"Filtered {download_filter_count - len(scouted_videos)} candidates "
                    "during local media validation."
                ]
                if download_filter_count != len(scouted_videos)
                else []
            ),
        ],
    }
    _audit_transition(
        "scout_completed",
        state,
        update,
        {
            "selected_count": len(scouted_videos),
            "top_video": scouted_videos[0],
        },
    )
    return update


async def _filter_downloadable_videos(
    videos: list[SourceVideoAsset],
    *,
    settings: Any,
) -> list[SourceVideoAsset]:
    """Keep only source candidates that resolve to a video stream."""

    async with SourceDownloadService(settings=settings) as downloader:
        checks = await asyncio.gather(
            *(downloader.has_video_stream(video) for video in videos),
            return_exceptions=True,
        )
    return [
        video
        for video, check in zip(videos, checks)
        if check is True
    ]


async def strategy_node(state: PipelineState) -> dict:
    """Agent 2: generate the CreativeBrief."""

    state = PipelineState.model_validate(state)
    update = await run_strategist(state)
    active_brief = update.get("active_brief") or {}
    _audit_transition(
        "strategy_completed",
        state,
        update,
        {
            "hook_text": active_brief.get("hook_text"),
            "clips": active_brief.get("clips", []),
            "fact_checks": active_brief.get("fact_checks", []),
        },
    )
    return update


async def render_node(state: PipelineState) -> dict:
    """Agent 3: render the active CreativeBrief through the render service."""

    state = PipelineState.model_validate(state)
    if state.active_brief is None:
        raise ValueError("render_node requires state.active_brief")

    settings = get_settings()
    render_parent = settings.render_output_dir / _safe_thread_component(
        _audit_thread_id()
    )
    async with VideoRenderService(settings=settings) as renderer:
        rendered_asset = await renderer.render_video(
            state.active_brief,
            run_dir=render_parent,
        )

    current_stage = (
        PipelineStage.FAILED
        if rendered_asset.error_message
        else PipelineStage.RENDERING
    )
    update = {
        "render_output": rendered_asset.model_dump(
            mode="json",
            exclude_computed_fields=True,
        ),
        "current_stage": current_stage.value,
        "logs": [
            *state.logs,
            f"Renderer submitted job {rendered_asset.render_id} via "
            f"{rendered_asset.provider.value}.",
        ],
    }
    _audit_transition(
        "render_completed",
        state,
        update,
        {
            "render_id": rendered_asset.render_id,
            "output_path": rendered_asset.output_path,
            "provider": rendered_asset.provider.value,
            "error_message": rendered_asset.error_message,
        },
    )
    return update


def human_approval_node(state: PipelineState) -> dict:
    """Pause the graph until an external worker resumes with approval input."""

    state = PipelineState.model_validate(state)
    if state.render_output is None:
        raise ValueError("human_approval_node requires state.render_output")
    if state.render_output.output_path is None:
        raise ValueError("human_approval_node requires render_output.output_path")
    if state.render_output.content_sha256 is None:
        raise ValueError("human_approval_node requires render_output.content_sha256")

    approval_sha256 = _approval_payload_sha256(state)
    approval_response = interrupt(
        {
            "output_path": state.render_output.output_path,
            "render_id": state.render_output.render_id,
            "content_sha256": state.render_output.content_sha256,
            "approval_sha256": approval_sha256,
            "source_platform": state.source_platform.value,
            "destination_platform": state.destination_platform.value,
            "target_platform": state.destination_platform.value,
            "brief_summary": _brief_summary(state),
            "quality_context": _quality_context(state),
        }
    )
    approved = _approval_response_to_bool(
        approval_response,
        expected_sha256=state.render_output.content_sha256,
        expected_approval_sha256=approval_sha256,
    )
    approval_status = (
        ApprovalDecision.APPROVED if approved else ApprovalDecision.REJECTED
    )
    current_stage = PipelineStage.APPROVED if approved else PipelineStage.REJECTED

    update = {
        "approval_status": approval_status.value,
        "current_stage": current_stage.value,
        "logs": [
            *state.logs,
            f"Human approval returned {approval_status.value}.",
        ],
    }
    _audit_transition(
        "approval_completed",
        state,
        update,
        {"approved": approved, "decision": approval_status.value},
    )
    return update


async def optimize_node(state: PipelineState) -> dict:
    """Agent 4: generate metadata that the reviewer will approve with the video."""

    state = PipelineState.model_validate(state)
    if state.active_brief is None:
        raise ValueError("optimize_node requires state.active_brief")
    if state.render_output is None:
        raise ValueError("optimize_node requires state.render_output")

    settings = get_settings()
    if settings.use_mock_optimizer:
        metadata = OptimizedMetadata(
            platform=state.destination_platform,
            title=state.active_brief.hook_text,
            caption=(
                f"{state.active_brief.hook_text}: timing or movement? "
                "Pick a side."
            ),
            hashtags=["#tennis", "#alcaraz"],
        )
        merged_metadata = {**state.optimized_metadata, state.destination_platform: metadata}
        update = {
            "optimized_metadata": {
                platform.value: item.model_dump(mode="json")
                for platform, item in merged_metadata.items()
            },
            "current_stage": PipelineStage.RENDERING.value,
            "logs": [
                *state.logs,
                f"Mock optimizer generated metadata for {state.destination_platform.value}.",
            ],
        }
        _audit_transition(
            "optimize_completed",
            state,
            update,
            {"metadata": metadata},
        )
        return update

    structured_llm = create_structured_llm(OptimizedMetadata, settings=settings)
    schema_instructions = (
        "\n\n" + structured_output_instructions(OptimizedMetadata)
        if settings.llm_provider == "ollama"
        else ""
    )
    metadata = await structured_llm.ainvoke(
        [
            (
                "system",
                "You are Agent 4, The Platform Optimizer. Return only valid "
                "OptimizedMetadata. Do not invent factual stats, match history, "
                "scores, or quotes. The title/caption must match the rendered "
                f"CreativeBrief and target platform.{schema_instructions}",
            ),
            (
                "human",
                "Generate platform-specific SEO metadata for this rendered "
                "short-form tennis edit.\n\n"
                f"Source platform: {state.source_platform.value}\n"
                f"Destination platform: {state.destination_platform.value}\n"
                f"Hook: {state.active_brief.hook_text}\n"
                f"Source account: {state.active_brief.source.origin_account[:200]}\n"
                f"Source description: {state.active_brief.source.raw_transcript[:1000]}\n\n"
                "YouTube Shorts rules: title must lead with the player name and "
                "a specific action or tournament context, and open a curiosity "
                "gap without clickbait.\n"
                "TikTok rules: caption must open with a low-friction side-pick "
                "debate question to drive comments; include 3-5 tightly relevant "
                "hashtags mixing one broad (#tennis) and specific (#alcaraz) tags.",
            ),
        ]
    )
    if not isinstance(metadata, OptimizedMetadata):
        metadata = OptimizedMetadata.model_validate(metadata)

    updated_metadata = {
        **state.optimized_metadata,
        state.destination_platform: metadata,
    }
    update = {
        "optimized_metadata": {
            platform.value: item.model_dump(mode="json")
            for platform, item in updated_metadata.items()
        },
        "current_stage": PipelineStage.RENDERING.value,
        "logs": [
            *state.logs,
            f"Optimizer generated metadata for {state.destination_platform.value}.",
        ],
    }
    _audit_transition(
        "optimize_completed",
        state,
        update,
        {"metadata": metadata},
    )
    return update


async def publication_options_node(state: PipelineState) -> dict:
    """Load destination options that must be displayed at the approval gate."""

    state = PipelineState.model_validate(state)
    settings = get_settings()
    if state.destination_platform != Platform.TIKTOK:
        update = {"current_stage": PipelineStage.AWAITING_APPROVAL.value}
        _audit_transition("publication_options_completed", state, update)
        return update

    try:
        async with TikTokPublisher(settings=settings) as publisher:
            creator_options = await publisher.fetch_creator_options()
    except Exception as exc:  # noqa: BLE001 - provider details stay outside graph state
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                *state.logs,
                "TikTok publication options could not be loaded "
                f"({exc.__class__.__name__}).",
            ],
        }
        _audit_transition("publication_options_failed", state, update)
        return update
    target_duration = sum(
        clip.duration_seconds for clip in state.active_brief.clips
    ) if state.active_brief is not None else 0.0
    if target_duration > creator_options.max_video_post_duration_sec:
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                *state.logs,
                "TikTok account does not allow a video of the rendered duration.",
            ],
        }
        _audit_transition("publication_options_failed", state, update)
        return update
    if settings.tiktok_privacy_level not in creator_options.privacy_level_options:
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                *state.logs,
                "Configured TikTok privacy level is unavailable for this account.",
            ],
        }
        _audit_transition("publication_options_failed", state, update)
        return update

    update = {
        "tiktok_creator_options": creator_options.model_dump(mode="json"),
        "current_stage": PipelineStage.AWAITING_APPROVAL.value,
        "logs": [
            *state.logs,
            "Loaded current TikTok creator permissions for human review.",
        ],
    }
    _audit_transition(
        "publication_options_completed",
        state,
        update,
        {"creator_username": creator_options.creator_username},
    )
    return update


async def publish_node(state: PipelineState) -> dict:
    """Agent 5: publish approved, optimized output to target platforms."""

    state = PipelineState.model_validate(state)
    if state.approval_status != ApprovalDecision.APPROVED:
        update = {
            "current_stage": PipelineStage.REJECTED.value,
            "logs": [
                *state.logs,
                "Publish skipped because the render was not approved.",
            ],
        }
        _audit_transition("publish_skipped", state, update)
        return update
    if state.render_output is None or state.render_output.output_path is None:
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                *state.logs,
                "Publish failed: missing rendered asset file.",
            ],
        }
        _audit_transition("pipeline_failed", state, update)
        return update

    metadata = _metadata_for_platform(state)
    if metadata is None:
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [
                *state.logs,
                f"Publish failed: missing optimized metadata for {state.destination_platform.value}.",
            ],
        }
        _audit_transition("pipeline_failed", state, update)
        return update

    settings = get_settings()
    thread_id = _audit_thread_id()
    ledger = PublishLedger(settings=settings)
    if state.active_brief is None or state.render_output.content_sha256 is None:
        update = {
            "current_stage": PipelineStage.FAILED.value,
            "logs": [*state.logs, "Publish failed: missing source or approved digest."],
        }
        _audit_transition("pipeline_failed", state, update)
        return update

    is_first_post = True
    revalidate_rights: Callable[[], None] | None = None
    if not settings.use_mock_publisher:
        grant = RightsLedger(settings.rights_ledger_path).require_active_grant(
            source_account=state.active_brief.source.origin_account,
            source_platform=state.active_brief.source.platform,
            destination_platform=state.destination_platform,
        )
        _audit_transition(
            "publish_rights_verified",
            state,
            {},
            {"grant_id": grant.grant_id},
        )
        is_first_post = not ledger.has_successful_post(
            destination_platform=state.destination_platform
        )
        _rights_source_account = state.active_brief.source.origin_account
        _rights_source_platform = state.active_brief.source.platform
        _rights_destination_platform = state.destination_platform

        def revalidate_rights() -> None:
            """Re-verify the exact-source grant immediately before the upload."""

            RightsLedger(settings.rights_ledger_path).require_active_grant(
                source_account=_rights_source_account,
                source_platform=_rights_source_platform,
                destination_platform=_rights_destination_platform,
            )

    claim = ledger.claim(
        thread_id=thread_id,
        source_platform=state.active_brief.source.platform,
        source_key=canonical_source_key(state.active_brief.source),
        destination_platform=state.destination_platform,
        render_id=state.render_output.render_id,
        content_sha256=state.render_output.content_sha256,
    )
    if not claim.get("claimed"):
        if claim.get("status") == "success" and claim.get("url"):
            published_urls = {state.destination_platform: str(claim["url"])}
        else:
            update = {
                "current_stage": PipelineStage.FAILED.value,
                "logs": [
                    *state.logs,
                    (
                        "Publish halted: prior attempt requires manual reconciliation "
                        f"for {state.destination_platform.value}."
                    ),
                ],
            }
            _audit_transition(
                "publish_reconciliation_required",
                state,
                update,
                {"prior_status": claim.get("status")},
            )
            return update
    else:
        try:
            async with PublishingService(settings=settings) as publisher:
                published_urls = await publisher.dispatch_to_platforms(
                    asset=state.render_output,
                    metadata=metadata,
                    platforms=[state.destination_platform],
                    tiktok_creator_options=state.tiktok_creator_options,
                    is_first_post_for=lambda _platform: is_first_post,
                    revalidate_rights=revalidate_rights,
                )
        except Exception as exc:
            ledger.mark_needs_reconciliation(
                thread_id=thread_id,
                platform=state.destination_platform,
                render_id=state.render_output.render_id,
                error_message=exc.__class__.__name__,
            )
            raise

        published_url = published_urls.get(state.destination_platform)
        if not published_url:
            ledger.mark_needs_reconciliation(
                thread_id=thread_id,
                platform=state.destination_platform,
                render_id=state.render_output.render_id,
                error_message="publisher_returned_no_url",
            )
            update = {
                "current_stage": PipelineStage.FAILED.value,
                "logs": [
                    *state.logs,
                    "Publish failed: provider returned no confirmed permalink.",
                ],
            }
            _audit_transition("publish_reconciliation_required", state, update)
            return update
        ledger.mark_success(
            thread_id=thread_id,
            platform=state.destination_platform,
            render_id=state.render_output.render_id,
            url=str(published_url),
        )

    update = {
        "published_urls": {
            platform.value: url for platform, url in published_urls.items()
        },
        "current_stage": PipelineStage.PUBLISHED.value,
        "logs": [
            *state.logs,
            "Successfully published to "
            f"{[platform.value for platform in published_urls.keys()]}.",
        ],
    }
    _audit_transition(
        "publish_completed",
        state,
        update,
        {"published_urls": update["published_urls"]},
    )
    return update


def build_graph(checkpointer: Any | None = None):
    """Build and compile the LangGraph workflow with the configured checkpointer."""

    workflow = StateGraph(PipelineState)
    workflow.add_node("preflight", preflight_node)
    workflow.add_node("scout", scout_node)
    workflow.add_node("strategy", strategy_node)
    workflow.add_node("render", render_node)
    workflow.add_node("approval", human_approval_node)
    workflow.add_node("optimize", optimize_node)
    workflow.add_node("publication_options", publication_options_node)
    workflow.add_node("publish", publish_node)

    workflow.add_edge(START, "preflight")
    workflow.add_conditional_edges(
        "preflight",
        _route_after_preflight,
        {
            "scout": "scout",
            "end": END,
        },
    )
    workflow.add_conditional_edges(
        "scout",
        _route_after_scout,
        {
            "strategy": "strategy",
            "end": END,
        },
    )
    workflow.add_edge("strategy", "render")
    workflow.add_conditional_edges(
        "render",
        _route_after_render,
        {
            "optimize": "optimize",
            "end": END,
        },
    )
    workflow.add_edge("optimize", "publication_options")
    workflow.add_conditional_edges(
        "publication_options",
        _route_after_publication_options,
        {
            "approval": "approval",
            "end": END,
        },
    )
    workflow.add_conditional_edges(
        "approval",
        _route_after_approval,
        {
            "publish": "publish",
            "end": END,
        },
    )
    workflow.add_edge("publish", END)

    return workflow.compile(
        checkpointer=checkpointer if checkpointer is not None else MemorySaver()
    )


def _route_after_render(state: PipelineState) -> str:
    """Optimize metadata only when the renderer produced a valid asset."""

    state = PipelineState.model_validate(state)
    if state.current_stage == PipelineStage.FAILED:
        return "end"
    if state.render_output is not None and state.render_output.error_message:
        return "end"
    return "optimize"


def _route_after_scout(state: PipelineState) -> str:
    """Stop cleanly when discovery or source-quality filtering fails."""

    state = PipelineState.model_validate(state)
    return "end" if state.current_stage == PipelineStage.FAILED else "strategy"


def _route_after_preflight(state: PipelineState) -> str:
    """Do not spend discovery credits after a dependency check fails."""

    state = PipelineState.model_validate(state)
    return "end" if state.current_stage == PipelineStage.FAILED else "scout"


def _route_after_publication_options(state: PipelineState) -> str:
    """Stop before consent when destination permissions are incompatible."""

    state = PipelineState.model_validate(state)
    return "end" if state.current_stage == PipelineStage.FAILED else "approval"


def _route_after_approval(state: PipelineState) -> str:
    """Continue only after an explicit human approval decision."""

    state = PipelineState.model_validate(state)
    if state.approval_status != ApprovalDecision.APPROVED:
        return "end"
    return "publish"


def _approval_response_to_bool(
    response: Any,
    *,
    expected_sha256: str,
    expected_approval_sha256: str,
) -> bool:
    """Require a strict boolean decision bound to the reviewed render digest."""

    if not isinstance(response, dict):
        raise ValueError("approval resume payload must be a JSON object")
    approved = response.get("approved")
    if type(approved) is not bool:
        raise ValueError("approval resume payload approved value must be a boolean")
    reviewed_sha256 = response.get("content_sha256")
    if reviewed_sha256 != expected_sha256:
        raise ValueError("approval resume payload does not match the reviewed render")
    if response.get("approval_sha256") != expected_approval_sha256:
        raise ValueError("approval resume payload does not match the reviewed post details")
    return approved


def _approval_payload_sha256(state: PipelineState) -> str:
    metadata = _metadata_for_platform(state)
    settings = get_settings()
    is_tiktok = state.destination_platform == Platform.TIKTOK
    payload = {
        "destination_platform": state.destination_platform.value,
        "content_sha256": (
            state.render_output.content_sha256 if state.render_output is not None else None
        ),
        "metadata": metadata.model_dump(mode="json") if metadata is not None else None,
        "tiktok_creator_options": (
            state.tiktok_creator_options.model_dump(mode="json")
            if state.tiktok_creator_options is not None
            else None
        ),
        "tiktok_privacy_level": (
            settings.tiktok_privacy_level.value if is_tiktok else None
        ),
        "tiktok_allow_comment": settings.tiktok_allow_comment if is_tiktok else None,
        "tiktok_allow_duet": settings.tiktok_allow_duet if is_tiktok else None,
        "tiktok_allow_stitch": settings.tiktok_allow_stitch if is_tiktok else None,
        "youtube_privacy_status": (
            settings.youtube_privacy_status
            if state.destination_platform == Platform.YOUTUBE_SHORTS
            else None
        ),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _brief_summary(state: PipelineState) -> str:
    """Create a compact JSON-safe summary for the human approval interrupt."""

    if state.active_brief is None:
        return "No active CreativeBrief is available."

    source = state.active_brief.source
    total_duration = round(
        sum(clip.duration_seconds for clip in state.active_brief.clips),
        3,
    )
    return (
        f"Hook: {state.active_brief.hook_text}\n"
        f"Source: {source.origin_account} on {source.platform.value}\n"
        f"Engagement score: {source.engagement_score}\n"
        f"Clip count: {len(state.active_brief.clips)}\n"
        f"Target duration: {total_duration}s"
        f"{_metadata_summary(state)}"
        f"{_destination_options_summary(state)}"
    )


def _quality_context(state: PipelineState) -> dict[str, Any]:
    """Return bounded, transcript-free source metrics for human calibration."""

    if state.active_brief is None:
        return {}
    source = state.active_brief.source
    context: dict[str, Any] = {
        "platform": source.platform.value,
        "source_id": source.source_id,
        "source_url": str(source.video_url),
        "origin_account": source.origin_account,
        "published_at": source.published_at.isoformat() if source.published_at else None,
        "duration_seconds": source.duration_seconds,
        "view_count": source.view_count,
        "scores": {},
    }
    analysis = source.media_analysis
    if analysis is None:
        return context
    scores: dict[str, float] = {
        "technical": analysis.technical_quality_score,
        "overall": analysis.quality_score,
    }
    visual = analysis.visual_assessment
    if visual is not None:
        scores.update(
            {
                "visual": visual.video_quality_score * 10.0,
                "action": visual.action_score * 10.0,
                "vertical_fit": visual.vertical_fit_score * 10.0,
                "viral_potential": visual.viral_moment_score * 10.0,
            }
        )
    context["scores"] = scores
    return context


def _metadata_summary(state: PipelineState) -> str:
    """Append platform metadata to the approval summary when available."""

    metadata = _metadata_for_platform(state)
    if metadata is None:
        return ""
    hashtags = " ".join(metadata.hashtags)
    return (
        "\n\n"
        f"Title: {metadata.title}\n"
        f"Caption: {metadata.caption}\n"
        f"Hashtags: {hashtags}"
    )


def _destination_options_summary(state: PipelineState) -> str:
    if state.destination_platform == Platform.YOUTUBE_SHORTS:
        return f"\n\nYouTube privacy: {get_settings().youtube_privacy_status}"
    if state.destination_platform != Platform.TIKTOK:
        return ""
    options = state.tiktok_creator_options
    if options is None:
        return "\n\nTikTok creator options are unavailable."
    settings = get_settings()
    comments_enabled = settings.tiktok_allow_comment and not options.comment_disabled
    duets_enabled = settings.tiktok_allow_duet and not options.duet_disabled
    stitches_enabled = settings.tiktok_allow_stitch and not options.stitch_disabled
    return (
        "\n\n"
        f"TikTok account: {options.creator_nickname} (@{options.creator_username})\n"
        f"Privacy: {settings.tiktok_privacy_level.value}\n"
        f"Comments: {'enabled' if comments_enabled else 'disabled'}\n"
        f"Duets: {'enabled' if duets_enabled else 'disabled'}\n"
        f"Stitches: {'enabled' if stitches_enabled else 'disabled'}"
    )


def _metadata_for_platform(state: PipelineState) -> OptimizedMetadata | None:
    """Return optimized metadata for the current target platform."""

    metadata = state.optimized_metadata.get(state.destination_platform)
    if metadata is None:
        metadata = state.optimized_metadata.get(state.destination_platform.value)  # type: ignore[arg-type]
    if metadata is None:
        return None
    return OptimizedMetadata.model_validate(metadata)


def _audit_transition(
    event_type: str,
    state: PipelineState,
    update: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> None:
    """Write an audit event for a graph node transition."""

    merged_state = _merged_state_payload(state, update)
    AuditService(settings=get_settings()).record_event(
        thread_id=_audit_thread_id(),
        event_type=event_type,
        stage=str(merged_state.get("current_stage", state.current_stage.value)),
        payload=payload,
        state=merged_state,
    )


def _merged_state_payload(state: PipelineState, update: dict[str, Any]) -> dict[str, Any]:
    """Merge a node update into the previous state as JSON-safe data."""

    state_payload = state.model_dump(mode="json", exclude_computed_fields=True)
    state_payload.update(update)
    return PipelineState.model_validate(state_payload).model_dump(
        mode="json",
        exclude_computed_fields=True,
    )


def _audit_thread_id() -> str:
    """Read the current LangGraph thread id for audit file routing."""

    try:
        config = get_config()
    except RuntimeError:
        return "local"

    configurable = config.get("configurable", {})
    thread_id = configurable.get("thread_id") or configurable.get("checkpoint_id")
    return str(thread_id or "local")


def _safe_thread_component(thread_id: str) -> str:
    safe_thread_id = SAFE_THREAD_ID_PATTERN.sub("_", thread_id).strip("._")
    return safe_thread_id or "unknown"


graph = build_graph()
