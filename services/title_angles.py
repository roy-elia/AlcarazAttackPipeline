"""Choose a story, rivalry or stakes angle for a YouTube Shorts title.

YouTube Studio, 2026-09-18 to 2026-12-16 (Shorts with at least 500 views):
the two worst stayed-to-watch ratios were generic rally titles ("Djokovic
slices past Sinner", 36.7%; "Nadal's Epic Rally tennis", 36.8%), while every
Short above 90% carried a story hook (a retirement, a trash-talk line, a shot
"so bad it deserves an apology"). The three best subscriber converters per
1,000 views were story or rivalry titles too. Recorded in
``docs/field-notes.md``.

The angle is picked here, in code, from facts the pipeline already grounds:
the players and tournaments the source names, the vision model's content type,
and a fixed keyword list matched against the source text. Only the angle and
fixed instruction text leave this module. Source text is read, never copied.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from enum import StrEnum


class TitleAngle(StrEnum):
    STORY = "story"
    RIVALRY = "rivalry"
    STAKES = "stakes"
    SHOT = "shot"
    PLAIN = "plain"


# Vision content types that are a story rather than a single live point.
STORY_CONTENT_TYPES = frozenset({"reaction", "interview", "behind_the_scenes"})

# Words in the source text that mark an off-court or emotional moment. Matched
# as whole words; only the fact that one matched crosses into the prompt.
# "Smash" and "reaction" are left out: in a rally caption they name a shot or
# a reflex. The vision model's "reaction" content type covers the story case.
STORY_WORDS = frozenset(
    {
        "angry", "apology", "apologises", "apologizes", "argue", "argues",
        "argument", "celebrates", "celebrating", "celebration", "celebrations",
        "conference", "crying", "emotional", "farewell", "furious", "goodbye",
        "heated", "interview", "laughs", "presser", "rant", "retire",
        "retired", "retirement", "retires", "reveals", "tears", "trash",
        "umpire",
    }
)

# Words that by themselves say nothing about why a clip is worth watching.
# A title made only of these (plus names and small words) is generic.
GENERIC_TITLE_WORDS = frozenset(
    {
        "amazing", "awesome", "best", "builds", "clip", "crazy", "edit", "epic",
        "great", "highlight", "highlights", "incredible", "insane", "match",
        "moment", "moments", "nice", "payoff", "play", "point", "points",
        "rallies", "rally", "replay", "shot", "shots", "tennis", "unreal",
        "video", "wild", "worth", "watching",
    }
)
STOP_WORDS = frozenset(
    {
        "a", "an", "and", "at", "by", "for", "from", "in", "is", "it", "of",
        "on", "s", "the", "this", "to", "vs", "with",
    }
)

# One trailing emoji, chosen from this set. Fire stays the default because 40
# of 40 reference titles and the channel's two biggest Shorts end in one
# emoji; the others are the ones Studio's best story titles used.
ALLOWED_TITLE_EMOJI = ("\U0001f525", "\U0001f480", "\U0001f633", "\U0001f410", "\U0001f92f", "\U0001f3be")
ANGLE_EMOJI = {
    TitleAngle.STORY: "\U0001f633",
    TitleAngle.RIVALRY: "\U0001f525",
    TitleAngle.STAKES: "\U0001f525",
    TitleAngle.SHOT: "\U0001f525",
    TitleAngle.PLAIN: "\U0001f525",
}

ANGLE_GUIDANCE = {
    TitleAngle.STORY: (
        "Title angle: story. The source shows a reaction, celebration, interview "
        "or other moment away from a plain rally. Lead with the player and say, "
        "in your own words, what happens in that moment. Paraphrase; never quote "
        "anyone, and use no quotation marks."
    ),
    TitleAngle.RIVALRY: (
        "Title angle: rivalry. Two players are named. Put both in the title, for "
        "example 'A vs B' or 'A answers B', then what happens between them."
    ),
    TitleAngle.STAKES: (
        "Title angle: stakes. Lead with the player, then the tournament or the "
        "stake the source states, then the payoff."
    ),
    TitleAngle.SHOT: (
        "Title angle: named shot. Lead with the player, then the exact shot and "
        "what makes it unusual. 'Rally', 'point' or 'shot' alone is not a hook."
    ),
    TitleAngle.PLAIN: (
        "Title angle: what happens. Name the exact action and what makes it "
        "unusual. 'Rally', 'point' or 'shot' alone is not a hook."
    ),
}

_WORD = re.compile(r"[a-z0-9]+")


def _words(value: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WORD.findall(plain)


def choose_angle(
    *,
    players: Sequence[str],
    has_event: bool,
    has_stakes_term: bool,
    content_type: str | None,
    source_text: str,
) -> TitleAngle:
    """Pick the strongest angle the grounded facts support.

    Story first: it had the best stayed-to-watch and subscriber conversion.
    Rivalry next, because a second grounded name is a hook by itself.
    """

    if content_type in STORY_CONTENT_TYPES or STORY_WORDS.intersection(
        _words(source_text)
    ):
        return TitleAngle.STORY
    if len(players) >= 2:
        return TitleAngle.RIVALRY
    if has_event or has_stakes_term:
        return TitleAngle.STAKES
    if players:
        return TitleAngle.SHOT
    return TitleAngle.PLAIN


def is_generic_title(title: str, *, names: Iterable[str]) -> bool:
    """Whether a title says nothing beyond names and generic words.

    ``names`` are display names of grounded players and events; their words
    are ignored. "Federer US Open Rally" is generic, "Alcaraz slices forehand
    crosscourt" is not.
    """

    ignored = set(STOP_WORDS)
    for name in names:
        ignored.update(_words(name))
    content = [word for word in _words(title) if word not in ignored]
    return all(word in GENERIC_TITLE_WORDS for word in content)


def template_title(
    angle: TitleAngle,
    *,
    players: Sequence[str],
    event: str | None,
    max_words: int = 8,
) -> str:
    """A grounded title with no emoji, used when the written one is generic.

    Built only from display names the pipeline grounded and fixed words, and
    it leads with the player. It makes no claim about who won or what was
    said. The longest candidate that fits ``max_words`` wins.
    """

    lead = players[0] if players else None
    candidates: list[str] = []
    if angle is TitleAngle.RIVALRY and len(players) >= 2:
        pair = f"{players[0]} vs {players[1]}"
        if event:
            candidates.append(f"{pair} at {event}: Watch the Finish")
        candidates += [f"{pair}: Watch the Finish", f"{pair} Rivalry"]
    if angle is TitleAngle.STORY:
        if lead:
            candidates.append(f"{lead}: The Story Behind This")
        candidates.append("The Story Behind This Moment")
    if angle is TitleAngle.STAKES and lead and event:
        candidates.append(f"{lead} at {event}: Watch the Finish")
    if lead:
        candidates.append(f"{lead}: Watch the Finish")
    candidates.append("Watch How This Point Ends")
    for candidate in candidates:
        if len(candidate.split()) <= max_words:
            return candidate
    return candidates[-1]


def trailing_emoji(title: str) -> str | None:
    """The last allowed emoji in a title, if the writer used one."""

    found = None
    for character in title:
        if character in ALLOWED_TITLE_EMOJI:
            found = character
    return found
