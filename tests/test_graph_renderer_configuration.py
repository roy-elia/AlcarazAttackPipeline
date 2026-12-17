"""Regression tests for renderer configuration passed through the graph."""

from __future__ import annotations

import os

import pytest

import graph as pipeline_graph
from config import Settings
from models import (
    CreativeBrief,
    PipelineState,
    Platform,
    RenderProvider,
    RenderedAsset,
    SourceVideoAsset,
    VideoEditClip,
)


def _brief() -> CreativeBrief:
    source = SourceVideoAsset(
        platform=Platform.YOUTUBE_SHORTS,
        origin_account="example_creator_a",
        video_url="https://www.youtube.com/shorts/example123",
        source_id="example123",
        view_count=100,
        comment_count=10,
        save_count=5,
        audio_id="audio-1",
        raw_transcript="A complete tennis rally ends with a passing shot winner.",
    )
    return CreativeBrief(
        source=source,
        hook_text="A complete rally ends in a passing shot winner",
        clips=[VideoEditClip(start_time=0, end_time=30, overlay_text=None)],
        fact_checks=[],
    )


@pytest.mark.asyncio
async def test_render_node_bridges_settings_mock_mode_to_renderer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    observed: list[str | None] = []
    observed_ledger: list[object] = []

    class FakeVideoRenderService:
        def __init__(self, *, settings: Settings) -> None:
            self.settings = settings

        async def __aenter__(self) -> "FakeVideoRenderService":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def render_video(self, brief: CreativeBrief, **_kwargs: object) -> RenderedAsset:
            observed.append(os.environ.get("MOCK_MODE"))
            observed_ledger.append(getattr(self, "rights_ledger", None))
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id="render-bridge-test",
                output_path=str(tmp_path / "render.mp4"),
                content_sha256="a" * 64,
            )

    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        audit_enabled=False,
        _env_file=None,
    )
    monkeypatch.setenv("MOCK_MODE", "false")
    monkeypatch.setattr(pipeline_graph, "get_settings", lambda: settings)
    monkeypatch.setattr(
        pipeline_graph,
        "VideoRenderService",
        FakeVideoRenderService,
    )

    brief = _brief()
    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_a"],
        scouted_videos=[brief.source],
        active_brief=brief,
    )

    await pipeline_graph.render_node(state)

    assert observed == ["true"]
    assert len(observed_ledger) == 1
    assert observed_ledger[0].__class__.__name__ == "RightsLedger"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prior", "animated_day", "expect_voiced", "expect_flag"),
    [
        (None, True, True, True),
        (None, False, False, False),
        # A revision on the next day keeps the format the run started with.
        (True, False, True, True),
        (False, True, False, False),
    ],
)
async def test_render_node_decides_the_animated_edit_once_per_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    prior: bool | None,
    animated_day: bool,
    expect_voiced: bool,
    expect_flag: bool,
) -> None:
    requests: list[object] = []

    class FakeVideoRenderService:
        def __init__(self, *, settings: Settings) -> None:
            self.settings = settings

        async def __aenter__(self) -> "FakeVideoRenderService":
            return self

        async def __aexit__(self, *_exc_info: object) -> None:
            return None

        async def render_video(self, brief: CreativeBrief, **kwargs: object) -> RenderedAsset:
            requests.append(kwargs.get("voiced"))
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id="render-animated-test",
                output_path=str(tmp_path / "render.mp4"),
                content_sha256="a" * 64,
            )

    settings = Settings(
        mock_mode=True,
        render_output_dir=tmp_path,
        audit_enabled=False,
        animated_edit_alternate_days=True,
        _env_file=None,
    )
    monkeypatch.setattr(pipeline_graph, "get_settings", lambda: settings)
    monkeypatch.setattr(pipeline_graph, "VideoRenderService", FakeVideoRenderService)
    monkeypatch.setattr(
        pipeline_graph, "_is_animated_edit_day", lambda *_a, **_k: animated_day
    )
    brief = _brief()
    state = PipelineState(
        source_platform=Platform.YOUTUBE_SHORTS,
        destination_platform=Platform.TIKTOK,
        target_accounts=["example_creator_a"],
        scouted_videos=[brief.source],
        active_brief=brief,
        animated_edit=prior,
    )

    update = await pipeline_graph.render_node(state)

    assert (requests[0] is not None) is expect_voiced
    assert update["animated_edit"] is expect_flag
