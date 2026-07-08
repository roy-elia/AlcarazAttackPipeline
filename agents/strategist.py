"""Agent 2: Creative strategist."""

from __future__ import annotations

from config import get_settings
from models import (
    CreativeBrief,
    PipelineStage,
    PipelineState,
    SourceVideoAsset,
    VideoEditClip,
)
from services.llm import create_structured_llm, structured_output_instructions


def _highest_engagement_video(videos: list[SourceVideoAsset]) -> SourceVideoAsset:
    """Return the scouted source asset with the highest engagement score."""

    if not videos:
        raise ValueError("run_strategist requires at least one scouted video")
    return max(videos, key=lambda video: video.engagement_score)


async def run_strategist(state: PipelineState) -> dict:
    """Generate a CreativeBrief from the strongest scouted source video."""

    state = PipelineState.model_validate(state)
    selected_video = _highest_engagement_video(state.scouted_videos)
    settings = get_settings()
    if settings.use_mock_strategist:
        generated_brief = CreativeBrief(
            source=selected_video,
            hook_text="Alcaraz return winner",
            clips=[
                VideoEditClip(
                    start_time=float(index * 2),
                    end_time=float((index + 1) * 2),
                    overlay_text=f"Beat {index + 1}",
                )
                for index in range(15)
            ],
            fact_checks=[],
        )
        return {
            "active_brief": generated_brief.model_dump(
                mode="json",
                exclude_computed_fields=True,
            ),
            "current_stage": PipelineStage.STRATEGY.value,
            "logs": [
                *state.logs,
                (
                    "Mock strategist generated CreativeBrief from "
                    f"{selected_video.origin_account}."
                ),
            ],
        }

    structured_llm = create_structured_llm(CreativeBrief, settings=settings)
    schema_instructions = (
        "\n\n" + structured_output_instructions(CreativeBrief)
        if settings.llm_provider == "ollama"
        else ""
    )
    # NOTE: SourceVideoAsset carries no per-moment timestamps or source duration,
    # so the strategist cannot truly locate the best moments in the source video.
    # v1 plans a fixed contiguous timeline over the opening seconds. Genuinely
    # smart clip selection needs a timestamped transcript or shot detection from
    # the scraper (tracked as a follow-up).
    clip_planning_instructions = (
        "Create exactly 20 VideoEditClip entries. Each clip must be exactly "
        "1.5 seconds long, contiguous, and cover this 30.0 second timeline: "
        "0.0-1.5, 1.5-3.0, 3.0-4.5, 4.5-6.0, 6.0-7.5, 7.5-9.0, "
        "9.0-10.5, 10.5-12.0, 12.0-13.5, 13.5-15.0, 15.0-16.5, "
        "16.5-18.0, 18.0-19.5, 19.5-21.0, 21.0-22.5, 22.5-24.0, "
        "24.0-25.5, 25.5-27.0, 27.0-28.5, and 28.5-30.0. "
        "Add overlay_text to every clip. If the transcript describes a short "
        "moment, plan repeated angles, punch-ins, freezes, or slow-motion beats "
        "instead of shortening the edit."
        if settings.llm_provider == "ollama"
        else (
            "Create VideoEditClip entries whose combined duration is between "
            "30.0 and 45.0 seconds. Every clip duration must be between 1.5 "
            "and 2.0 seconds."
        )
    )

    generated_brief = await structured_llm.ainvoke(
        [
            (
                "system",
                "You are Agent 2, The Creative Strategist, for a short-form "
                "tennis editing pipeline. Return only a valid CreativeBrief. "
                "Do not invent player statistics, match history, scores, or "
                "quotes; ground the hook and every overlay in the supplied "
                "transcript. If factual claims cannot be verified from supplied "
                "inputs, omit them from fact_checks. Lead with the single most "
                "dramatic moment in the transcript as a precise 3-second hook, "
                "then keep 30-45 seconds of clip blocks paced every 1.5 to 2.0 "
                "seconds, each overlay naming the visible beat in a few punchy "
                f"words.{schema_instructions}",
            ),
            (
                "human",
                "Create a CreativeBrief for this selected source asset.\n\n"
                f"Target platform: {state.target_platform.value}\n"
                f"Source asset JSON:\n{selected_video.model_dump_json()}\n\n"
                "Instructions:\n"
                "1. Set source to exactly the provided SourceVideoAsset.\n"
                "2. Identify a compelling visual hook for the first 3 seconds.\n"
                f"3. {clip_planning_instructions}\n"
                "4. Write punchy overlay_text drawn from the transcript that "
                "names each visible beat.\n"
                "5. Do not include unverified or rejected fact checks.",
            ),
        ]
    )

    if not isinstance(generated_brief, CreativeBrief):
        generated_brief = CreativeBrief.model_validate(generated_brief)
    generated_brief = _brief_with_selected_source(generated_brief, selected_video)

    return {
        "active_brief": generated_brief.model_dump(
            mode="json",
            exclude_computed_fields=True,
        ),
        "current_stage": PipelineStage.STRATEGY.value,
        "logs": [
            *state.logs,
            (
                "Strategist generated CreativeBrief from "
                f"{selected_video.origin_account} with engagement score "
                f"{selected_video.engagement_score}."
            ),
        ],
    }


def _brief_with_selected_source(
    brief: CreativeBrief,
    selected_video: SourceVideoAsset,
) -> CreativeBrief:
    """Force the LLM-generated brief to retain the trusted source asset."""

    payload = brief.model_dump(mode="json", exclude_computed_fields=True)
    payload["source"] = selected_video.model_dump(
        mode="json",
        exclude_computed_fields=True,
    )
    return CreativeBrief.model_validate(payload)
