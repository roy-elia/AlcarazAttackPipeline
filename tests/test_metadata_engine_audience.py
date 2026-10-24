from metadata_engine.audience import AudienceSegment, audience_prompt, select_segment
from metadata_engine.writer import VideoContext


def test_two_players_is_matchup():
    assert select_segment(["alcaraz", "sinner"], "") is AudienceSegment.MATCHUP


def test_shot_word_with_player_is_shot_focus():
    assert select_segment(["alcaraz"], "Drop shot at the net") is AudienceSegment.SHOT_FOCUS


def test_alcaraz_only_is_fans():
    assert select_segment(["alcaraz"], "Great rally") is AudienceSegment.ALCARAZ_FANS


def test_no_players_is_general():
    assert select_segment([], "drop shot") is AudienceSegment.GENERAL


def test_prompt_carries_audience_line():
    ctx = VideoContext(players=["alcaraz"], audience=audience_prompt(AudienceSegment.GENERAL))
    assert "Target viewer: general." in ctx.as_prompt()
    assert "Target viewer" not in VideoContext(players=["alcaraz"]).as_prompt()
