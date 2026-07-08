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
        platform=Platform.TIKTOK,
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


@pytest.mark.asyncio
async def test_graph_interrupts_and_resumes_with_mocks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    source_asset: SourceVideoAsset,
    creative_brief: CreativeBrief,
) -> None:
    """Verify scout -> strategy -> render -> interrupt -> optimize -> publish."""

    class FakeScraperService:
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
            assert platform == Platform.TIKTOK
            return [source_asset]

    class FakeVideoRenderService:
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
        ) -> dict[Platform, str]:
            assert asset.output_path == "runs/render-1/render-1.mp4"
            assert metadata.title == "Alcaraz return winner"
            assert platforms == [Platform.TIKTOK]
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
        lambda: Settings(mock_mode=True, audit_runs_dir=tmp_path, _env_file=None),
    )

    app = pipeline_graph.build_graph()
    config = {"configurable": {"thread_id": "mock-thread"}}
    initial_state = PipelineState(
        target_platform=Platform.TIKTOK,
        target_accounts=["example_creator_e"],
    )

    interrupted = await app.ainvoke(initial_state.model_dump(mode="json"), config=config)
    assert "__interrupt__" in interrupted
    interrupt_payload = interrupted["__interrupt__"][0].value
    assert interrupt_payload["output_path"] == "runs/render-1/render-1.mp4"
    assert interrupt_payload["render_id"] == "render-1"

    resumed = await app.ainvoke(Command(resume={"approved": True}), config=config)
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
