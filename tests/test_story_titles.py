"""Story, rivalry and stakes titles (``youtube_rule_story_titles``).

Evidence and design: ``services/title_angles.py`` and the 2026-12-17 entry in
``docs/field-notes.md``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import graph as pipeline_graph
from config import Settings
from models import (
    CreativeBrief,
    OptimizedMetadata,
    PipelineState,
    Platform,
    RenderedAsset,
    RenderProvider,
    SourceVideoAsset,
    VideoEditClip,
)
from services.title_angles import (
    TitleAngle,
    choose_angle,
    is_generic_title,
    template_title,
)
from services.youtube_metadata_rules import youtube_rules

STORY_ON = youtube_rules(None)
STORY_OFF = youtube_rules(SimpleNamespace(youtube_rule_story_titles=False))


def _state(transcript: str, hook: str = "Rally replay") -> PipelineState:
    source = SourceVideoAsset(
        platform=Platform.TIKTOK,
        origin_account="example_creator_s",
        video_url="https://cdn.example.com/source.mp4",
        view_count=100_000,
        comment_count=2_000,
        save_count=3_000,
        audio_id="original sound",
        raw_transcript=transcript,
    )
    brief = CreativeBrief(
        source=source,
        hook_text=hook,
        clips=[VideoEditClip(start_time=0, end_time=30, overlay_text=None)],
        fact_checks=[],
    )
    return PipelineState(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        target_accounts=["example_creator_s"],
        scouted_videos=[source],
        active_brief=brief,
        render_output=RenderedAsset(
            provider=RenderProvider.REMOTION,
            render_id="render-story",
            output_path="runs/render-story/video.mp4",
            content_sha256="e" * 64,
        ),
    )


# --- angle choice --------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"content_type": "interview"}, TitleAngle.STORY),
        ({"content_type": "reaction", "players": ["federer", "nadal"]}, TitleAngle.STORY),
        ({"source_text": "Federer reveals why he retired"}, TitleAngle.STORY),
        ({"players": ["alcaraz", "sinner"]}, TitleAngle.RIVALRY),
        ({"players": ["alcaraz"], "has_event": True}, TitleAngle.STAKES),
        ({"players": ["alcaraz"], "has_stakes_term": True}, TitleAngle.STAKES),
        ({"players": ["alcaraz"]}, TitleAngle.SHOT),
        ({}, TitleAngle.PLAIN),
        # A smash is a shot and quick reactions are reflexes, not a story.
        ({"players": ["alcaraz"], "source_text": "Alcaraz smash and quick reaction"}, TitleAngle.SHOT),
    ],
)
def test_angle_follows_the_grounded_facts(kwargs: dict[str, Any], expected: TitleAngle) -> None:
    arguments: dict[str, Any] = {
        "players": [],
        "has_event": False,
        "has_stakes_term": False,
        "content_type": None,
        "source_text": "",
        **kwargs,
    }
    assert choose_angle(**arguments) is expected


@pytest.mark.parametrize(
    ("title", "names", "generic"),
    [
        # Studio's worst stayed-to-watch titles, Sep-Dec 2026.
        ("Nadal's Epic Rally tennis", ["Nadal"], True),
        ("Federer US Open Rally", ["Federer", "US Open"], True),
        ("Alcaraz rally tennis point", ["Alcaraz"], True),
        ("Tennis point worth watching", [], True),
        # The channel's biggest Short and its best story titles.
        ("Alcaraz slices forehand crosscourt", ["Alcaraz"], False),
        ("Tsitsipas Backhand So Bad It Deserves an Apology", ["Tsitsipas"], False),
        ("Sinner vs Alcaraz: Watch the Finish", ["Sinner", "Alcaraz"], False),
    ],
)
def test_generic_titles_are_only_names_and_filler(
    title: str, names: list[str], generic: bool
) -> None:
    assert is_generic_title(title, names=names) is generic


def test_templates_lead_with_the_player_and_fit_the_word_limit() -> None:
    long_pair = template_title(
        TitleAngle.RIVALRY,
        players=["Auger-Aliassime", "De Minaur"],
        event="Australian Open",
    )
    assert long_pair == "Auger-Aliassime vs De Minaur: Watch the Finish"
    assert len(long_pair.split()) <= 8
    assert template_title(TitleAngle.STORY, players=["Federer"], event=None) == (
        "Federer: The Story Behind This"
    )
    assert template_title(TitleAngle.STAKES, players=["Alcaraz"], event="US Open") == (
        "Alcaraz at US Open: Watch the Finish"
    )
    assert template_title(TitleAngle.PLAIN, players=[], event=None) == (
        "Watch How This Point Ends"
    )


# --- title shaping ---------------------------------------------------------------


def test_a_story_title_keeps_its_length_and_its_emoji() -> None:
    state = _state("Tsitsipas backhand so bad, he reacts #tennis #tsitsipas")

    title = pipeline_graph._shape_youtube_title(
        "Tsitsipas Backhand So Bad It Deserves an Apology \U0001f480", state=state
    )

    assert title == "Tsitsipas Backhand So Bad It Deserves an Apology \U0001f480"


def test_quotation_marks_never_reach_a_title() -> None:
    state = _state("Tomic called Federer old and slow #federer #tomic")

    title = pipeline_graph._shape_youtube_title(
        'Tomic called Federer "old and slow" \U0001f633', state=state
    )

    assert '"' not in title
    assert title == "Tomic called Federer old and slow \U0001f633"


def test_an_emoji_outside_the_set_becomes_the_angle_default() -> None:
    state = _state("Alcaraz and Sinner trade shots #alcaraz #sinner")

    title = pipeline_graph._shape_youtube_title(
        "Alcaraz answers Sinner at the net \U0001f631\U0001f631", state=state
    )

    assert title == "Alcaraz answers Sinner at the net \U0001f525"


def test_a_generic_title_is_replaced_by_the_angle_template() -> None:
    state = _state("Federer reveals why he retired #federer")

    title = pipeline_graph._shape_youtube_title("Federer rally point \U0001f525", state=state)

    assert title == "Federer: The Story Behind This \U0001f633"


def test_story_titles_off_keeps_the_old_shape() -> None:
    state = _state("Tsitsipas backhand #tsitsipas")

    title = pipeline_graph._shape_youtube_title(
        "Tsitsipas Backhand So Bad It Deserves an Apology \U0001f480",
        state=state,
        rules=STORY_OFF,
    )

    assert title == "Tsitsipas Backhand So Bad It \U0001f525"


def test_rule_checks_accept_the_emoji_set_and_refuse_quotes() -> None:
    state = _state("Tsitsipas backhand #tsitsipas")

    def failures(title: str, rules: Any = STORY_ON) -> list[str]:
        metadata = OptimizedMetadata(
            platform=Platform.YOUTUBE_SHORTS,
            title=title,
            caption="Line one.\nLine two.",
            hashtags=["#shorts"],
        )
        return pipeline_graph._metadata_platform_rule_failures(metadata, state, rules=rules)

    assert failures("Tsitsipas Backhand So Bad It Deserves an Apology \U0001f480") == []
    assert "youtube_title_word_count" in failures(
        "Tsitsipas Backhand So Bad It Deserves an Apology \U0001f480", STORY_OFF
    )
    assert "youtube_title_emoji" in failures("Tsitsipas Backhand So Bad \U0001f480", STORY_OFF)
    assert "youtube_title_quote" in failures('Tomic called Federer "slow" \U0001f633')
    assert "youtube_title_emoji" in failures("Tomic \U0001f480 called Federer slow \U0001f633")
    assert "youtube_title_word_count" in failures(
        "one two three four five six seven eight nine \U0001f525"
    )


# --- search tags -----------------------------------------------------------------


def test_edit_search_terms_join_the_tags_only_with_story_titles_on() -> None:
    state = _state("Federer and Nadal trade shots #federer #nadal")
    thin = OptimizedMetadata(
        platform=Platform.YOUTUBE_SHORTS,
        title="Federer answers Nadal",
        caption="A rally.",
        tags=[],
        hashtags=["#tennis"],
    )

    on = pipeline_graph._expand_metadata_for_reach(thin, state, rules=STORY_ON)
    off = pipeline_graph._expand_metadata_for_reach(thin, state, rules=STORY_OFF)

    # Two players leave room for two edit terms after the name spellings.
    assert {"tennis edit", "federer edit"} <= set(on.tags)
    assert {"roger federer", "rafael nadal", "fed", "rafa nadal"} <= set(on.tags)
    assert len(on.tags) <= pipeline_graph.YOUTUBE_TAG_COUNT
    assert not any(tag.endswith(" edit") for tag in off.tags)


# --- the optimizer node ----------------------------------------------------------


class ScriptedLlm:
    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.prompts: list[Any] = []

    async def ainvoke(self, prompt: Any) -> OptimizedMetadata:
        self.prompts.append(prompt)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return OptimizedMetadata(platform=Platform.YOUTUBE_SHORTS, **reply)


def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    state: PipelineState,
    replies: list[dict[str, Any]],
) -> tuple[dict[str, Any], ScriptedLlm]:
    llm = ScriptedLlm(replies)
    monkeypatch.setattr(pipeline_graph, "create_structured_llm", lambda *_a, **_k: llm)
    monkeypatch.setattr(
        pipeline_graph,
        "get_settings",
        lambda: Settings(
            mock_mode=True,
            mock_optimizer=False,
            llm_provider="ollama",
            audit_enabled=False,
            audit_runs_dir=tmp_path,
            _env_file=None,
        ),
    )
    update = asyncio.run(pipeline_graph.optimize_node(state))
    return update["optimized_metadata"][Platform.YOUTUBE_SHORTS.value], llm


def _reply(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "caption": "Alcaraz and Sinner trade shots.\nThe last one decides it.",
        "tags": ["alcaraz"],
        "hashtags": ["#tennis", "#shorts"],
    }


def test_the_prompt_carries_the_angle_and_the_new_title_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state("Alcaraz and Sinner trade shots #alcaraz #sinner", hook="Alcaraz Sinner rally")

    metadata, llm = _run(
        monkeypatch, tmp_path, state, [_reply("Alcaraz answers Sinner from the baseline \U0001f525")]
    )

    human_turn = llm.prompts[0][-1][1]
    assert "Title angle: rivalry." in human_turn
    assert "4 to 8 words" in human_turn
    assert "4-5 words and about 30" not in human_turn
    assert len(llm.prompts) == 1
    assert metadata["title"] == "Alcaraz answers Sinner from the baseline \U0001f525"


def test_a_generic_title_gets_one_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state("Alcaraz and Sinner trade shots #alcaraz #sinner", hook="Alcaraz Sinner rally")

    metadata, llm = _run(
        monkeypatch,
        tmp_path,
        state,
        [
            _reply("Alcaraz Sinner rally point \U0001f525"),
            _reply("Sinner Has No Answer for Alcaraz \U0001f525"),
        ],
    )

    assert len(llm.prompts) == 2
    assert "generic_title" in llm.prompts[1][-1][1]
    assert metadata["title"] == "Sinner Has No Answer for Alcaraz \U0001f525"
    # The caption is the model's, not the deterministic fallback's.
    assert metadata["caption"].startswith("Alcaraz and Sinner trade shots.")


def test_a_second_generic_title_ships_the_template_with_the_model_caption(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state("Alcaraz and Sinner trade shots #alcaraz #sinner", hook="Alcaraz Sinner rally")

    metadata, llm = _run(
        monkeypatch, tmp_path, state, [_reply("Alcaraz Sinner rally point \U0001f525")]
    )

    assert len(llm.prompts) == 2
    assert metadata["title"] == "Alcaraz vs Sinner: Watch the Finish \U0001f525"
    assert metadata["caption"].startswith("Alcaraz and Sinner trade shots.")
