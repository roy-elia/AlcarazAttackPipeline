"""Mocked orchestration tests for the LangGraph pipeline."""

from __future__ import annotations

import pytest
from langgraph.types import Command

import graph as pipeline_graph
from config import Settings
from models import (
    ApprovalDecision,
    CreativeBrief,
    OptimizedMetadata,
    PipelineStage,
    PipelineState,
    Platform,
    RenderProvider,
    RenderedAsset,
    SourceVideoAsset,
    VideoEditClip,
)


@pytest.fixture
def source_asset() -> SourceVideoAsset:
    return SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_e",
        video_url="https://cdn.example.com/source.mp4",
        view_count=100_000,
        comment_count=2_000,
        save_count=3_000,
        audio_id="sound-1",
        raw_transcript="Alcaraz steps inside the baseline and rips a return winner.",
    )


@pytest.fixture
def creative_brief(source_asset: SourceVideoAsset) -> CreativeBrief:
    return CreativeBrief(
        source=source_asset,
        hook_text="Alcaraz return winner",
        clips=[VideoEditClip(start_time=0, end_time=30, overlay_text=None)],
        fact_checks=[],
    )


@pytest.mark.asyncio
async def test_graph_interrupts_and_resumes_with_mocks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    source_asset: SourceVideoAsset,
    creative_brief: CreativeBrief,
) -> None:
    """Verify YouTube source -> TikTok destination cross-posting."""

    class FakeScraperService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def __aenter__(self) -> "FakeScraperService":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def fetch_recent_videos(
            self,
            account: str,
            platform: Platform,
        ) -> list[SourceVideoAsset]:
            assert account == "example_creator_e"
            assert platform == Platform.YOUTUBE_SHORTS
            return [source_asset]

        async def fetch_recent_profiles(
            self,
            accounts: list[str],
            platform: Platform,
        ) -> list[SourceVideoAsset]:
            assert accounts == ["example_creator_e"]
            assert platform == Platform.YOUTUBE_SHORTS
            return [source_asset]

    class FakeVideoRenderService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def __aenter__(self) -> "FakeVideoRenderService":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def render_video(
            self,
            brief: CreativeBrief,
            *,
            run_dir: object = None,
        ) -> RenderedAsset:
            assert brief == creative_brief
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id="render-1",
                output_path="runs/render-1/render-1.mp4",
                content_sha256="a" * 64,
            )

    class FakePublishingService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def __aenter__(self) -> "FakePublishingService":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def dispatch_to_platforms(
            self,
            asset: RenderedAsset,
            metadata: OptimizedMetadata,
            platforms: list[Platform],
            *,
            tiktok_creator_options: object = None,
            is_first_post_for: object = None,
            revalidate_rights: object = None,
        ) -> dict[Platform, str]:
            assert asset.output_path == "runs/render-1/render-1.mp4"
            assert metadata.title == "Alcaraz return winner"
            assert platforms == [Platform.TIKTOK]
            assert tiktok_creator_options is not None
            return {Platform.TIKTOK: "https://www.tiktok.com/@mock/video/final"}

    async def fake_run_strategist(state: PipelineState) -> dict:
        state = PipelineState.model_validate(state)
        assert state.scouted_videos == [source_asset]
        return {
            "active_brief": creative_brief.model_dump(
                mode="json",
                exclude_computed_fields=True,
            ),
            "current_stage": PipelineStage.STRATEGY.value,
            "logs": [*state.logs, "mock strategist generated brief"],
        }

    monkeypatch.setattr(pipeline_graph, "ScraperService", FakeScraperService)
    monkeypatch.setattr(pipeline_graph, "VideoRenderService", FakeVideoRenderService)
    monkeypatch.setattr(pipeline_graph, "PublishingService", FakePublishingService)
    monkeypatch.setattr(pipeline_graph, "run_strategist", fake_run_strategist)
    monkeypatch.setattr(
        pipeline_graph,
        "get_settings",
        lambda: Settings(
            mock_mode=True,
            audit_runs_dir=tmp_path,
            publish_ledger_path=tmp_path / "ledger.sqlite",
            _env_file=None,
        ),
    )

    app = pipeline_graph.build_graph()
    config = {"configurable": {"thread_id": "mock-thread"}}
    initial_state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_e"],
    )

    interrupted = await app.ainvoke(initial_state.model_dump(mode="json"), config=config)
    assert "__interrupt__" in interrupted
    interrupt_payload = interrupted["__interrupt__"][0].value
    assert interrupt_payload["output_path"] == "runs/render-1/render-1.mp4"
    assert interrupt_payload["render_id"] == "render-1"
    assert interrupt_payload["content_sha256"] == "a" * 64
    assert len(interrupt_payload["approval_sha256"]) == 64
    assert interrupt_payload["source_platform"] == "youtube_shorts"
    assert interrupt_payload["destination_platform"] == "tiktok"
    assert "Title: Alcaraz return winner" in interrupt_payload["brief_summary"]
    assert "TikTok account: Mock TikTok Account (@mock)" in interrupt_payload[
        "brief_summary"
    ]

    resumed = await app.ainvoke(
        Command(
            resume={
                "approved": True,
                "content_sha256": "a" * 64,
                "approval_sha256": interrupt_payload["approval_sha256"],
            }
        ),
        config=config,
    )
    assert resumed["approval_status"] == ApprovalDecision.APPROVED
    assert resumed["current_stage"] == PipelineStage.PUBLISHED
    metadata_by_platform = resumed["optimized_metadata"]
    metadata = metadata_by_platform.get(Platform.TIKTOK) or metadata_by_platform.get(
        Platform.TIKTOK.value
    )
    assert metadata is not None
    title = metadata.title if isinstance(metadata, OptimizedMetadata) else metadata["title"]
    assert title == "Alcaraz return winner"
    published_urls = resumed["published_urls"]
    published_url = published_urls.get(Platform.TIKTOK) or published_urls.get(
        Platform.TIKTOK.value
    )
    assert published_url == "https://www.tiktok.com/@mock/video/final"


@pytest.mark.asyncio
async def test_graph_stops_cleanly_when_render_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    source_asset: SourceVideoAsset,
    creative_brief: CreativeBrief,
) -> None:
    """Render failures should not continue into optimizer or approval."""

    class FakeScraperService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def __aenter__(self) -> "FakeScraperService":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def fetch_recent_videos(
            self,
            account: str,
            platform: Platform,
        ) -> list[SourceVideoAsset]:
            return [source_asset]

        async def fetch_recent_profiles(
            self,
            accounts: list[str],
            platform: Platform,
        ) -> list[SourceVideoAsset]:
            return [source_asset]

    class FailedVideoRenderService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def __aenter__(self) -> "FailedVideoRenderService":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def render_video(
            self,
            brief: CreativeBrief,
            *,
            run_dir: object = None,
        ) -> RenderedAsset:
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id="render-failed",
                error_message="render failed",
            )

    async def fake_run_strategist(state: PipelineState) -> dict:
        state = PipelineState.model_validate(state)
        return {
            "active_brief": creative_brief.model_dump(
                mode="json",
                exclude_computed_fields=True,
            ),
            "current_stage": PipelineStage.STRATEGY.value,
            "logs": [*state.logs, "mock strategist generated brief"],
        }

    monkeypatch.setattr(pipeline_graph, "ScraperService", FakeScraperService)
    monkeypatch.setattr(pipeline_graph, "VideoRenderService", FailedVideoRenderService)
    monkeypatch.setattr(pipeline_graph, "run_strategist", fake_run_strategist)
    monkeypatch.setattr(
        pipeline_graph,
        "get_settings",
        lambda: Settings(
            mock_mode=True,
            audit_runs_dir=tmp_path,
            publish_ledger_path=tmp_path / "ledger.sqlite",
            _env_file=None,
        ),
    )

    app = pipeline_graph.build_graph()
    result = await app.ainvoke(
        PipelineState(
            source_platform=Platform.YOUTUBE_SHORTS,
            destination_platform=Platform.TIKTOK,
            target_accounts=["example_creator_e"],
        ).model_dump(mode="json"),
        config={"configurable": {"thread_id": "failed-render-thread"}},
    )

    assert "__interrupt__" not in result
    assert result["current_stage"] == PipelineStage.FAILED
    render_output = result["render_output"]
    error_message = (
        render_output.error_message
        if isinstance(render_output, RenderedAsset)
        else render_output["error_message"]
    )
    assert error_message == "render failed"


def test_approval_resume_requires_boolean_and_matching_digest() -> None:
    digest = "d" * 64
    approval_digest = "f" * 64
    assert pipeline_graph._approval_response_to_bool(
        {
            "approved": True,
            "content_sha256": digest,
            "approval_sha256": approval_digest,
        },
        expected_sha256=digest,
        expected_approval_sha256=approval_digest,
    ) is True

    with pytest.raises(ValueError, match="boolean"):
        pipeline_graph._approval_response_to_bool(
            {
                "approved": "false",
                "content_sha256": digest,
                "approval_sha256": approval_digest,
            },
            expected_sha256=digest,
            expected_approval_sha256=approval_digest,
        )
    with pytest.raises(ValueError, match="does not match"):
        pipeline_graph._approval_response_to_bool(
            {
                "approved": True,
                "content_sha256": "e" * 64,
                "approval_sha256": approval_digest,
            },
            expected_sha256=digest,
            expected_approval_sha256=approval_digest,
        )
    with pytest.raises(ValueError, match="post details"):
        pipeline_graph._approval_response_to_bool(
            {
                "approved": True,
                "content_sha256": digest,
                "approval_sha256": "0" * 64,
            },
            expected_sha256=digest,
            expected_approval_sha256=approval_digest,
        )


def test_approval_digest_covers_tiktok_interaction_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = PipelineState(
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
    monkeypatch.setattr(
        pipeline_graph,
        "get_settings",
        lambda: Settings(
            mock_mode=True,
            tiktok_allow_comment=True,
            _env_file=None,
        ),
    )
    enabled_digest = pipeline_graph._approval_payload_sha256(state)
    monkeypatch.setattr(
        pipeline_graph,
        "get_settings",
        lambda: Settings(
            mock_mode=True,
            tiktok_allow_comment=False,
            _env_file=None,
        ),
    )

    assert pipeline_graph._approval_payload_sha256(state) != enabled_digest


@pytest.mark.asyncio
async def test_publication_options_failure_stops_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    class FailedTikTokPublisher:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def __aenter__(self) -> "FailedTikTokPublisher":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def fetch_creator_options(self) -> object:
            raise RuntimeError("provider secret details")

    monkeypatch.setattr(pipeline_graph, "TikTokPublisher", FailedTikTokPublisher)
    monkeypatch.setattr(
        pipeline_graph,
        "get_settings",
        lambda: Settings(mock_mode=True, audit_runs_dir=tmp_path, _env_file=None),
    )
    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_e"],
    )

    update = await pipeline_graph.publication_options_node(state)

    assert update["current_stage"] == PipelineStage.FAILED.value
    assert "RuntimeError" in update["logs"][-1]
    assert "secret details" not in update["logs"][-1]
