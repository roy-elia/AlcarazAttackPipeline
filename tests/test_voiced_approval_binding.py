"""The voiced format must not change any plain edit's approval digest, and must bind its take."""

from __future__ import annotations

import hashlib
import json

import graph as pipeline_graph
from models import OptimizedMetadata, PipelineState, Platform, VoiceTake, VoiceWord


def _state() -> PipelineState:
    return PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_e"],
        optimized_metadata={
            Platform.TIKTOK: OptimizedMetadata(
                platform=Platform.TIKTOK,
                title="Alcaraz return winner",
                caption="Timing or movement?",
                hashtags=["#tennis"],
            )
        },
    )


def _take(sha: str) -> VoiceTake:
    return VoiceTake(
        voice_sha256=sha,
        script_sha256="e" * 64,
        duration_sec=24.0,
        words=[VoiceWord(word="Djokovic", start_sec=0.1, end_sec=0.6)],
        match_score=0.9,
        caption_source="transcript",
    )


def _pre_voice_digest(state: PipelineState) -> str:
    """The digest formula exactly as it was before the voiced format (TikTok route)."""
    metadata = state.optimized_metadata[state.destination_platform]
    payload = {
        "destination_platform": state.destination_platform.value,
        "content_sha256": None,
        "metadata": metadata.model_dump(mode="json"),
        "tiktok_creator_options": None,
        "tiktok_post_consent": None,
        "youtube_channel_identity": None,
        "youtube_post_disclosure": None,
        "youtube_privacy_status": None,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_plain_edit_digest_is_unchanged() -> None:
    state = _state()
    assert pipeline_graph._approval_payload_sha256(state) == _pre_voice_digest(state)


def test_voice_take_is_bound_into_the_digest() -> None:
    state = _state()
    plain = pipeline_graph._approval_payload_sha256(state)
    take_a = state.model_copy(update={"voice_take": _take("a" * 64)})
    take_b = state.model_copy(update={"voice_take": _take("b" * 64)})
    digest_a = pipeline_graph._approval_payload_sha256(take_a)
    assert digest_a != plain
    assert pipeline_graph._approval_payload_sha256(take_b) != digest_a


def test_music_track_is_bound_into_the_digest() -> None:
    state = _state().model_copy(update={"voice_take": _take("a" * 64)})
    without = pipeline_graph._approval_payload_sha256(state)
    with_a = state.model_copy(update={"music_track_sha256": "c" * 64})
    with_b = state.model_copy(update={"music_track_sha256": "d" * 64})
    assert pipeline_graph._approval_payload_sha256(with_a) != without
    assert pipeline_graph._approval_payload_sha256(with_a) != pipeline_graph._approval_payload_sha256(with_b)
