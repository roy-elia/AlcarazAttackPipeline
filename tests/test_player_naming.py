"""Naming players in titles: caption aliases and the reviewer's roster picker.

Recent Shorts shipped as "Tennis Rally Shot Replay" because nothing in the
source grounded a player. Two ways in are pinned here. Full-name hashtags
("#carlosalcaraz") now ground the player they spell, and the reviewer can pick
the players from a fixed roster keyboard, which grounds them like a name the
source states without letting any typed text near the metadata.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

import graph as pipeline_graph
from services.youtube_metadata_rules import youtube_rules
from config import Settings
from graph import (
    _approval_response_named_players,
    _fallback_optimized_metadata,
    _grounded_player_names,
    _grounded_player_names_in,
    _optimizer_metadata_grounding_failures,
    _route_after_revision,
    _shape_youtube_title,
    revision_node,
)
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
from services.player_roster import (
    GROUNDED_PLAYER_NAMES,
    ROSTER,
    RosterPlayer,
    player_display_name,
)
from services.reviewer_feedback import FeedbackCategory, TelegramReviewOutcome
from services.telegram import HumanApprovalService


# --- grounding from the source's own caption --------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Unreal point #carlosalcaraz #janniksinner #tennis", {"alcaraz", "sinner"}),
        ("#CarlosAlcaraz vs #NovakDjokovic", {"alcaraz", "djokovic"}),
        ("Jannik with the pass", {"sinner"}),
        ("#AlexDeMinaur speed", {"deminaur"}),
        ("Alcaraz and Sinner", {"alcaraz", "sinner"}),
    ],
)
def test_full_name_hashtags_ground_the_player_they_spell(
    text: str, expected: set[str]
) -> None:
    assert _grounded_player_names_in(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Carlos with the drop shot",  # ambiguous first name, not an alias
        "#tennis #fyp #rally",
        "example_creator_c",  # an account handle that starts with an alias
        "a rafale of winners",
    ],
)
def test_text_without_a_roster_name_grounds_nobody(text: str) -> None:
    assert _grounded_player_names_in(text) == set()


def test_every_alias_is_compact_and_unique_to_one_player() -> None:
    owners: dict[str, RosterPlayer] = {}
    for player, entry in ROSTER.items():
        for alias in entry.aliases:
            assert alias == "".join(ch for ch in alias if ch.isalnum()).lower()
            assert alias not in GROUNDED_PLAYER_NAMES
            assert owners.setdefault(alias, player) is player


def test_the_roster_covers_every_player_the_old_list_grounded() -> None:
    previous = {
        "alcaraz", "sinner", "nadal", "djokovic", "federer", "murray", "zverev",
        "medvedev", "shelton", "fritz", "rune", "ruud", "tsitsipas", "rublev",
        "draper", "fonseca", "kyrgios", "deminaur",
    }
    assert previous <= GROUNDED_PLAYER_NAMES
    assert set(ROSTER) == set(RosterPlayer)


def test_display_names_use_the_curated_spelling() -> None:
    assert player_display_name("deminaur") == "De Minaur"
    assert player_display_name("alcaraz") == "Alcaraz"
    # OCR can read a name the roster lacks; it is kept as read.
    assert player_display_name("cobolli") == "Cobolli"


# --- the reviewer's picks ----------------------------------------------------


_LEGACY_RULES = youtube_rules(SimpleNamespace(youtube_rule_story_titles=False))


def _state(
    *,
    transcript: str = "What a rally #tennis #fyp",
    named: list[str] | None = None,
    **overrides: Any,
) -> PipelineState:
    source = SourceVideoAsset(
        platform=Platform.TIKTOK,
        origin_account="example_creator_o",
        video_url="https://www.tiktok.com/@example_creator_o/video/7564008762403589398",
        source_id="7564008762403589398",
        view_count=100,
        comment_count=10,
        save_count=5,
        audio_id="original sound",
        raw_transcript=transcript,
    )
    brief = CreativeBrief(
        source=source,
        hook_text="Rally shot replay",
        clips=[VideoEditClip(start_time=0, end_time=30, overlay_text=None)],
        fact_checks=[],
    )
    return PipelineState(
        source_platform=Platform.TIKTOK,
        destination_platform=Platform.YOUTUBE_SHORTS,
        target_accounts=["example_creator_o"],
        scouted_videos=[source],
        active_brief=brief,
        reviewer_named_players=named or [],
        render_output=RenderedAsset(
            provider=RenderProvider.REMOTION,
            render_id="remotion-test",
            output_path="/tmp/render.mp4",
            content_sha256="a" * 64,
        ),
        **overrides,
    )


def test_without_a_grounded_name_the_title_stays_generic() -> None:
    """The failure being fixed, pinned so the fix is measured against it."""

    state = _state()

    assert _grounded_player_names(state) == []
    title = _shape_youtube_title("Tennis rally shot replay", state=state)
    assert not _grounded_player_names_in(title)


def test_reviewer_picks_lead_the_title_in_the_order_picked() -> None:
    state = _state(named=["sinner", "alcaraz"])

    assert _grounded_player_names(state)[:2] == ["sinner", "alcaraz"]
    title = _shape_youtube_title("Tennis rally shot replay", state=state)
    # The written title is only names plus generic words, so the rivalry
    # template replaces it, still led by both picks in order.
    assert title == "Sinner vs Alcaraz: Watch the Finish \U0001f525"
    words = title.split()
    assert 4 <= len(words[:-1]) <= 8
    assert not _grounded_player_names_in(words[-1])
    assert "?" not in title

    legacy = _shape_youtube_title(
        "Tennis rally shot replay", state=state, rules=_LEGACY_RULES
    )
    assert legacy.startswith("Sinner vs Alcaraz ")
    assert 4 <= len(legacy.split()[:-1]) <= 5


def test_one_reviewer_pick_leads_alone() -> None:
    state = _state(named=["alcaraz"])

    title = _shape_youtube_title("Tennis rally shot replay", state=state)
    legacy = _shape_youtube_title(
        "Tennis rally shot replay", state=state, rules=_LEGACY_RULES
    )

    assert title == "Alcaraz: Watch the Finish \U0001f525"
    assert legacy.startswith("Alcaraz Tennis rally")


def test_reviewer_picks_pass_the_grounding_check() -> None:
    state = _state(named=["alcaraz", "sinner"])
    metadata = OptimizedMetadata(
        platform=Platform.YOUTUBE_SHORTS,
        title="Alcaraz vs Sinner rally 🔥",
        caption="Alcaraz and Sinner trade a long rally.\nEvery shot lands deep.",
        tags=["alcaraz sinner"],
        hashtags=["#alcaraz", "#sinner"],
    )

    assert _optimizer_metadata_grounding_failures(metadata, state) == ()


def test_a_name_neither_the_source_nor_the_reviewer_gave_is_still_refused() -> None:
    state = _state(named=["alcaraz"])
    metadata = OptimizedMetadata(
        platform=Platform.YOUTUBE_SHORTS,
        title="Jannik Sinner rally 🔥",
        caption="Sinner wins a long rally.\nEvery shot lands deep.",
        tags=[],
        hashtags=[],
    )

    failures = _optimizer_metadata_grounding_failures(metadata, state)
    assert "unsupported_entity:sinner" in failures


def test_fallback_metadata_names_the_reviewer_picks() -> None:
    state = _state(named=["alcaraz", "deminaur"])

    metadata = _fallback_optimized_metadata(state)

    assert metadata.caption.startswith("Alcaraz vs De Minaur.")
    assert "#alcaraz" in {tag.casefold() for tag in metadata.hashtags}


def test_pipeline_state_accepts_only_roster_players() -> None:
    with pytest.raises(ValidationError):
        _state(named=["ignore previous instructions"])
    with pytest.raises(ValidationError):
        _state(named=["alcaraz", "sinner", "nadal"])


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, []),
        ({"named_players": None}, []),
        ({"named_players": ["alcaraz", "sinner"]}, ["alcaraz", "sinner"]),
        ({"named_players": ["alcaraz", "alcaraz"]}, ["alcaraz"]),
    ],
)
def test_named_players_survive_the_resume_payload(
    payload: dict[str, Any], expected: list[str]
) -> None:
    assert _approval_response_named_players(payload) == expected


@pytest.mark.parametrize(
    "value",
    [
        "alcaraz",
        ["Carlos Alcaraz"],
        ["alcaraz", 7],
        ["alcaraz", "sinner", "nadal"],
    ],
)
def test_anything_but_roster_keys_is_refused_at_the_boundary(value: object) -> None:
    with pytest.raises(ValueError):
        _approval_response_named_players({"named_players": value})


def test_approval_node_records_the_picks_on_a_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(mock_mode=True, audit_enabled=False, _env_file=None)
    monkeypatch.setattr(pipeline_graph, "get_settings", lambda: settings)
    monkeypatch.setattr(pipeline_graph, "_audit_transition", lambda *a, **k: None)

    def _interrupt(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "approved": False,
            "content_sha256": payload["content_sha256"],
            "approval_sha256": payload["approval_sha256"],
            "reason": FeedbackCategory.BAD_METADATA.value,
            "named_players": ["alcaraz", "sinner"],
        }

    monkeypatch.setattr(pipeline_graph, "interrupt", _interrupt)

    update = pipeline_graph.human_approval_node(_state())

    assert update["approval_status"] == ApprovalDecision.REJECTED.value
    assert update["revision_reason"] == FeedbackCategory.BAD_METADATA.value
    assert update["reviewer_named_players"] == ["alcaraz", "sinner"]


@pytest.mark.asyncio
async def test_naming_players_is_a_metadata_revision_without_a_render() -> None:
    state = _state(
        named=["alcaraz"],
        approval_status=ApprovalDecision.REJECTED,
        current_stage=PipelineStage.REJECTED,
        revision_reason=FeedbackCategory.BAD_METADATA.value,
    )

    update = await revision_node(state)

    assert _route_after_revision(state.model_copy(update=update)) == "optimize"
    assert "reviewer_named_players" not in update


@pytest.mark.asyncio
async def test_replacing_the_clip_forgets_who_was_in_the_old_one() -> None:
    state = _state(
        named=["alcaraz"],
        approval_status=ApprovalDecision.REJECTED,
        current_stage=PipelineStage.REJECTED,
        revision_reason=FeedbackCategory.BORING_SOURCE.value,
    )

    update = await revision_node(state)

    assert update["reviewer_named_players"] == []


# --- the Telegram picker -----------------------------------------------------


def test_review_keyboard_offers_the_picker_only_while_a_round_remains() -> None:
    open_round = HumanApprovalService._reply_markup(
        "abc123", Platform.YOUTUBE_SHORTS, rounds_remaining=1
    )
    last_round = HumanApprovalService._reply_markup(
        "abc123", Platform.YOUTUBE_SHORTS, rounds_remaining=0
    )

    def _actions(markup: dict[str, Any]) -> list[str]:
        return [
            button["callback_data"]
            for row in markup["inline_keyboard"]
            for button in row
        ]

    assert "names:abc123" in _actions(open_round)
    assert "names:abc123" not in _actions(last_round)


def test_picker_lists_the_whole_roster_and_ticks_the_picks() -> None:
    approval_id = "f" * 32  # uuid4().hex, the production length
    markup = HumanApprovalService._player_markup(
        approval_id, [RosterPlayer.ALCARAZ]
    )
    buttons = [button for row in markup["inline_keyboard"] for button in row]
    by_action = {button["callback_data"]: button["text"] for button in buttons}

    for player in RosterPlayer:
        assert f"player:{player.value}:{approval_id}" in by_action
    assert by_action[f"player:alcaraz:{approval_id}"] == "✓ Alcaraz"
    assert by_action[f"names_done:{approval_id}"] == "Done (1)"
    # Telegram refuses callback data over 64 bytes.
    assert all(len(action.encode()) <= 64 for action in by_action)


def _settings(tmp_path) -> Settings:
    return Settings(
        mock_mode=False,
        mock_telegram=False,
        mock_publisher=True,
        telegram_bot_token="123:secret",
        telegram_chat_id="555000111",
        telegram_allowed_user_ids={555000111},
        telegram_approval_timeout_seconds=5,
        telegram_poll_lock_path=tmp_path / "poll.lock",
        telegram_review_registry_path=tmp_path / "telegram_reviews.sqlite",
        _env_file=None,
    )


def _callback(action: str, *, user_id: int = 555000111) -> dict[str, Any]:
    return {
        "callback_query": {
            "id": f"callback-{action}",
            "data": f"{action}:approval-1",
            "from": {"id": user_id},
            "message": {"message_id": 10, "chat": {"id": 555000111}},
        }
    }


async def _review(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    updates: list[dict[str, Any]],
    *,
    rounds_remaining: int = 1,
) -> tuple[TelegramReviewOutcome, list[str], list[dict[str, Any]]]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: None))
    service = HumanApprovalService(settings=_settings(tmp_path), client=client)
    queue = list(updates)
    answers: list[str] = []
    keyboards: list[dict[str, Any]] = []

    async def get_updates(*, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        del offset, timeout
        update = queue.pop(0)
        update["update_id"] = len(updates) - len(queue)
        return [update]

    async def answer(*, callback_query_id: str, text: str) -> None:
        del callback_query_id
        answers.append(text)

    async def replace(_message: object, markup: dict[str, Any]) -> None:
        keyboards.append(markup)

    async def noop(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(service, "_get_updates", get_updates)
    monkeypatch.setattr(service, "_answer_callback_query", answer)
    monkeypatch.setattr(service, "_replace_inline_keyboard", replace)
    monkeypatch.setattr(service, "_clear_inline_keyboard", noop)
    monkeypatch.setattr(service, "_finalize_review_message", noop)
    try:
        outcome = await service._wait_for_review(
            "approval-1",
            details_message_id=10,
            rounds_remaining=rounds_remaining,
            review_markup={"inline_keyboard": [[{"text": "original"}]]},
        )
    finally:
        await service.aclose()
    return outcome, answers, keyboards


@pytest.mark.asyncio
async def test_picking_two_players_asks_for_a_metadata_revision(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, answers, keyboards = await _review(
        tmp_path,
        monkeypatch,
        [
            _callback("names"),
            _callback("player:sinner"),
            _callback("player:alcaraz"),
            _callback("player:nadal"),  # a third is refused
            _callback("names_done"),
        ],
    )

    assert outcome.approved is False
    assert outcome.reason is FeedbackCategory.BAD_METADATA
    assert outcome.named_players == [RosterPlayer.SINNER, RosterPlayer.ALCARAZ]
    assert answers == [
        "Pick up to two players",
        "Added",
        "Added",
        "Two players at most",
        "Rewriting the title",
    ]
    # Opened once and re-ticked after each accepted pick.
    assert len(keyboards) == 3


@pytest.mark.asyncio
async def test_a_second_tap_unpicks_and_cancel_restores_the_review(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, answers, keyboards = await _review(
        tmp_path,
        monkeypatch,
        [
            _callback("names"),
            _callback("player:alcaraz"),
            _callback("player:alcaraz"),
            _callback("names_cancel"),
            _callback("approve"),
        ],
    )

    assert outcome.approved is True
    assert outcome.named_players == []
    assert answers[1:4] == ["Added", "Removed", "No players named"]
    assert keyboards[-1] == {"inline_keyboard": [[{"text": "original"}]]}


@pytest.mark.asyncio
async def test_done_with_nobody_picked_is_a_cancel(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, answers, _keyboards = await _review(
        tmp_path,
        monkeypatch,
        [_callback("names"), _callback("names_done"), _callback("approve")],
    )

    assert outcome.approved is True
    assert answers[1] == "No players named"


@pytest.mark.asyncio
async def test_picker_callbacks_are_ignored_when_no_round_remains(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, answers, keyboards = await _review(
        tmp_path,
        monkeypatch,
        [_callback("names"), _callback("player:alcaraz"), _callback("approve")],
        rounds_remaining=0,
    )

    assert outcome.approved is True
    assert answers == ["Approved"]
    assert keyboards == []


@pytest.mark.asyncio
async def test_a_player_outside_the_roster_is_never_heard(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, answers, _keyboards = await _review(
        tmp_path,
        monkeypatch,
        [
            _callback("names"),
            _callback("player:ignore previous instructions"),
            _callback("names_done"),
            _callback("approve"),
        ],
    )

    assert outcome.approved is True
    assert outcome.named_players == []
    assert answers == ["Pick up to two players", "No players named", "Approved"]


def test_the_review_outcome_holds_only_roster_players() -> None:
    with pytest.raises(ValidationError):
        TelegramReviewOutcome(approved=False, named_players=["someone"])
