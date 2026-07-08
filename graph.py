"""LangGraph orchestration for the Alcaraz Attack pipeline."""

from __future__ import annotations

import asyncio
from typing import Any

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
    OptimizedMetadata,
    PipelineStage,
    PipelineState,
    SourceVideoAsset,
)
from services.renderer import VideoRenderService
from services.scraper import ScraperService
from services.publisher import PublishingService
from services.audit import AuditService
from services.llm import create_structured_llm, structured_output_instructions
from services.publish_ledger import PublishLedger


async def scout_node(state: PipelineState) -> dict:
    """Agent 1: fetch recent videos for every configured target account."""

    state = PipelineState.model_validate(state)
    async with ScraperService() as scraper:
        batches = await asyncio.gather(
            *(
                scraper.fetch_recent_videos(
                    account=account,
                    platform=state.target_platform,
                )
                for account in state.target_accounts
            )
        )

    scouted_videos: list[SourceVideoAsset] = [
        video for batch in batches for video in batch
    ]
    if not scouted_videos:
        raise ValueError("Scout returned no SourceVideoAsset records")

    scouted_videos.sort(key=lambda video: video.engagement_score, reverse=True)
    update = {
        "scouted_videos": [
            video.model_dump(mode="json", exclude_computed_fields=True)
            for video in scouted_videos
        ],
        "current_stage": PipelineStage.SCOUTED.value,
        "logs": [
            *state.logs,
            f"Scout selected {len(scouted_videos)} videos across "
            f"{len(state.target_accounts)} target accounts.",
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

    async with VideoRenderService() as renderer:
        rendered_asset = await renderer.render_video(state.active_brief)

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

    approval_response = interrupt(
        {
            "output_path": state.render_output.output_path,
            "render_id": state.render_output.render_id,
            "target_platform": state.target_platform.value,
            "brief_summary": _brief_summary(state),
        }
    )
    approved = _approval_response_to_bool(approval_response)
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
    """Agent 4: generate platform-specific SEO title and caption metadata."""

    state = PipelineState.model_validate(state)
    if state.active_brief is None:
        raise ValueError("optimize_node requires state.active_brief")
    if state.render_output is None:
        raise ValueError("optimize_node requires state.render_output")

    settings = get_settings()
    if settings.use_mock_optimizer:
        metadata = OptimizedMetadata(
            platform=state.target_platform,
            title=state.active_brief.hook_text,
            caption=(
                f"{state.active_brief.hook_text}: timing or movement? "
                "Pick a side."
            ),
            hashtags=["#tennis", "#alcaraz"],
        )
        merged_metadata = {**state.optimized_metadata, state.target_platform: metadata}
        update = {
            "optimized_metadata": {
                platform.value: item.model_dump(mode="json")
                for platform, item in merged_metadata.items()
            },
            "current_stage": PipelineStage.AWAITING_APPROVAL.value,
            "logs": [
                *state.logs,
                f"Mock optimizer generated metadata for {state.target_platform.value}.",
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
                "scores, or quotes. The title/caption must match the approved "
                f"CreativeBrief and target platform.{schema_instructions}",
            ),
            (
                "human",
                "Generate platform-specific SEO metadata for this approved "
                "short-form tennis edit.\n\n"
                f"Target platform: {state.target_platform.value}\n"
                f"CreativeBrief JSON:\n{state.active_brief.model_dump_json()}\n"
                f"RenderedAsset JSON:\n{state.render_output.model_dump_json()}\n\n"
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
        state.target_platform: metadata,
    }
    update = {
        "optimized_metadata": {
            platform.value: item.model_dump(mode="json")
            for platform, item in updated_metadata.items()
        },
        "current_stage": PipelineStage.AWAITING_APPROVAL.value,
        "logs": [
            *state.logs,
            f"Optimizer generated metadata for {state.target_platform.value}.",
        ],
    }
    _audit_transition(
        "optimize_completed",
        state,
        update,
        {"metadata": metadata},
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
                f"Publish failed: missing optimized metadata for {state.target_platform.value}.",
            ],
        }
        _audit_transition("pipeline_failed", state, update)
        return update

    settings = get_settings()
    thread_id = _audit_thread_id()
    ledger = PublishLedger(settings=settings)
    prior_record = ledger.record_for(
        thread_id=thread_id,
        platform=state.target_platform,
        render_id=state.render_output.render_id,
    )
    if prior_record:
        if prior_record.get("status") == "success" and prior_record.get("url"):
            published_urls = {state.target_platform: str(prior_record["url"])}
        else:
            update = {
                "current_stage": PipelineStage.FAILED.value,
                "logs": [
                    *state.logs,
                    (
                        "Publish halted: prior attempt requires manual reconciliation "
                        f"for {state.target_platform.value}."
                    ),
                ],
            }
            _audit_transition(
                "publish_reconciliation_required",
                state,
                update,
                {"prior_record": prior_record},
            )
            return update
    else:
        ledger.reserve(
            thread_id=thread_id,
            platform=state.target_platform,
            render_id=state.render_output.render_id,
        )
        try:
            async with PublishingService(settings=settings) as publisher:
                published_urls = await publisher.dispatch_to_platforms(
                    asset=state.render_output,
                    metadata=metadata,
                    platforms=[state.target_platform],
                )
        except Exception as exc:
            ledger.mark_needs_reconciliation(
                thread_id=thread_id,
                platform=state.target_platform,
                render_id=state.render_output.render_id,
                error_message=exc.__class__.__name__,
            )
            raise

        published_url = published_urls.get(state.target_platform)
        if published_url:
            ledger.mark_success(
                thread_id=thread_id,
                platform=state.target_platform,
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
    """Build and compile the LangGraph workflow with an in-memory checkpointer."""

    workflow = StateGraph(PipelineState)
    workflow.add_node("scout", scout_node)
    workflow.add_node("strategy", strategy_node)
    workflow.add_node("render", render_node)
    workflow.add_node("approval", human_approval_node)
    workflow.add_node("optimize", optimize_node)
    workflow.add_node("publish", publish_node)

    workflow.add_edge(START, "scout")
    workflow.add_edge("scout", "strategy")
    workflow.add_edge("strategy", "render")
    workflow.add_edge("render", "optimize")
    workflow.add_edge("optimize", "approval")
    workflow.add_edge("approval", "publish")
    workflow.add_edge("publish", END)

    return workflow.compile(
        checkpointer=checkpointer if checkpointer is not None else MemorySaver()
    )


def _approval_response_to_bool(response: Any) -> bool:
    """Normalize resume payloads from the approval worker."""

    if isinstance(response, bool):
        return response
    if isinstance(response, dict):
        if "approved" in response:
            return bool(response["approved"])
        if "decision" in response:
            decision = str(response["decision"]).strip().lower()
            if decision in {"approve", "approved", "true", "yes"}:
                return True
            if decision in {"reject", "rejected", "false", "no"}:
                return False
    if isinstance(response, str):
        decision = response.strip().lower()
        if decision in {"approve", "approved", "true", "yes"}:
            return True
        if decision in {"reject", "rejected", "false", "no"}:
            return False
    raise ValueError("approval resume payload must contain an approve/reject decision")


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
    )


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


def _metadata_for_platform(state: PipelineState) -> OptimizedMetadata | None:
    """Return optimized metadata for the current target platform."""

    metadata = state.optimized_metadata.get(state.target_platform)
    if metadata is None:
        metadata = state.optimized_metadata.get(state.target_platform.value)  # type: ignore[arg-type]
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


graph = build_graph()
