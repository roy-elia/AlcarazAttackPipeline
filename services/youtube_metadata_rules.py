"""The pipeline's YouTube Shorts formatting rules, as data.

One source for three readers: ``graph.py`` enforces these rules, the Claude
writer is told them, and the analyst is shown them so the playbook separates
what the pipeline can produce from what would need a rule change.

Five rules can be switched off one at a time with Settings flags. Every flag
defaults to on, which is the pipeline's behaviour before the flags existed.
The always-on constraints below are platform limits and grounding, not house
style, and have no flag.

TikTok metadata is not affected by anything here.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from services.title_angles import ALLOWED_TITLE_EMOJI

TITLE_MIN_WORDS = 4
TITLE_MAX_WORDS = 5
# With story titles on, a story or rivalry hook may run longer. Studio's best
# stayed-to-watch titles were six to eight words; see services/title_angles.py.
STORY_TITLE_MAX_WORDS = 8
TITLE_SUFFIX = " \U0001f525"
CAPTION_LINES = 2
HASHTAG_COUNT = 5
TAG_COUNT = 10
REQUIRED_HASHTAG = "#shorts"

TITLE_PATTERN = "title_pattern"
TWO_LINE_DESCRIPTION = "two_line_description"
NO_QUESTIONS = "no_questions"
REACH_EXPANSION = "reach_expansion"
STORY_TITLES = "story_titles"


@dataclass(frozen=True)
class YouTubeRule:
    key: str
    setting: str
    enabled: bool
    summary: str
    # What the writer is told while the rule is on, and what it may do once off.
    when_on: str
    when_off: str


@dataclass(frozen=True)
class YouTubeRuleSet:
    rules: tuple[YouTubeRule, ...]

    def enabled(self, key: str) -> bool:
        return next(rule.enabled for rule in self.rules if rule.key == key)

    def story_titles(self) -> bool:
        return self.enabled(STORY_TITLES)

    def title_max_words(self) -> int:
        return STORY_TITLE_MAX_WORDS if self.story_titles() else TITLE_MAX_WORDS

    def writer_text(self) -> str:
        """Stable rule text for the writer's cached system prompt."""

        lines = [rule.when_on if rule.enabled else rule.when_off for rule in self.rules]
        lines.extend(ALWAYS_ON_WRITER_LINES)
        status = ", ".join(
            f"{rule.key}={'on' if rule.enabled else 'off'}" for rule in self.rules
        )
        lines.append(
            f"Current rule switches: {status}. A playbook pattern listed under "
            "'Would need a rule change' may be used only when the rule it names is off."
        )
        return "\n".join(f"- {line}" for line in lines)

    def as_data(self) -> dict[str, Any]:
        """Structured view for the analyst prompt."""

        return {
            "switchable_rules": [
                {key: value for key, value in asdict(rule).items() if key != "when_off"}
                for rule in self.rules
            ],
            "always_on": list(ALWAYS_ON_SUMMARIES),
        }


ALWAYS_ON_WRITER_LINES = (
    f"Hashtags: at most {HASHTAG_COUNT} in total, including {REQUIRED_HASHTAG}.",
    f"Tags: plain keywords, at most {TAG_COUNT}, no # signs.",
    "Name only the players and tournaments listed in the video context. Do not say "
    "who won, who leads, or that a point was a winner, match point, break point or "
    "set point unless the context says so.",
)
ALWAYS_ON_SUMMARIES = (
    f"At most {HASHTAG_COUNT} hashtags, always including {REQUIRED_HASHTAG}.",
    f"At most {TAG_COUNT} tags within YouTube's 500-character tag field.",
    "Only players and tournaments named by the source may appear (grounding check).",
)


def youtube_rules(settings: Any) -> YouTubeRuleSet:
    """Build the rule set from Settings flags. Missing flags read as on."""

    def flag(name: str) -> bool:
        return bool(getattr(settings, name, True))

    # Story titles reshape the title, so they apply only with the title pattern.
    story = flag("youtube_rule_story_titles") and flag("youtube_rule_title_pattern")
    if story:
        emoji = " ".join(ALLOWED_TITLE_EMOJI)
        title_summary = (
            f"Titles are cut to {TITLE_MIN_WORDS}-{STORY_TITLE_MAX_WORDS} words, "
            "prefixed with a grounded player name when missing, keep one trailing "
            f"emoji from {emoji} (default {TITLE_SUFFIX.strip()}), and a title made "
            "only of names and generic words is replaced by a grounded template."
        )
        title_when_on = (
            f"Title: {TITLE_MIN_WORDS} to {STORY_TITLE_MAX_WORDS} words, then a space "
            f"and exactly one emoji from {emoji} as the last character. No other "
            "emoji and no quotation marks. Lead with the player name when one is "
            "provided. Say what happens and why it is worth watching; a title "
            "that is only a name plus 'rally', 'point' or 'shot' is rejected."
        )
    else:
        title_summary = (
            f"Titles are cut to {TITLE_MIN_WORDS}-{TITLE_MAX_WORDS} words, padded "
            "with filler words when short, prefixed with a grounded player name "
            f"when missing, stripped of emoji, and end with '{TITLE_SUFFIX.strip()}'."
        )
        title_when_on = (
            f"Title: {TITLE_MIN_WORDS} or {TITLE_MAX_WORDS} words, then a space and "
            f"the {TITLE_SUFFIX.strip()} emoji as the last character. No other emoji. "
            "Lead with the player name when one is provided, otherwise the exact action."
        )

    return YouTubeRuleSet(
        rules=(
            YouTubeRule(
                key=TITLE_PATTERN,
                setting="youtube_rule_title_pattern",
                enabled=flag("youtube_rule_title_pattern"),
                summary=title_summary,
                when_on=title_when_on,
                when_off=(
                    "Title: any length up to 100 characters, any emoji placement, as the "
                    "playbook suggests."
                ),
            ),
            YouTubeRule(
                key=TWO_LINE_DESCRIPTION,
                setting="youtube_rule_two_line_description",
                enabled=flag("youtube_rule_two_line_description"),
                summary=(
                    f"The description is forced to exactly {CAPTION_LINES} lines; one line "
                    "is split at a sentence break and extra lines are dropped."
                ),
                when_on=(
                    f"Description: exactly {CAPTION_LINES} non-empty lines. Line one says what "
                    "happens in one sentence. Line two adds context drawn only from the "
                    "provided facts. No hashtags and no links in the description."
                ),
                when_off=(
                    "Description: as many lines as the playbook suggests. No hashtags and no "
                    "links in the description; hashtags are appended separately."
                ),
            ),
            YouTubeRule(
                key=NO_QUESTIONS,
                setting="youtube_rule_no_questions",
                enabled=flag("youtube_rule_no_questions"),
                summary=(
                    "Question marks are removed from titles and any description line "
                    "containing one is dropped."
                ),
                when_on="No question marks anywhere in the title or the description.",
                when_off="Questions are allowed in the title and description.",
            ),
            YouTubeRule(
                key=REACH_EXPANSION,
                setting="youtube_rule_reach_expansion",
                enabled=flag("youtube_rule_reach_expansion"),
                summary=(
                    "Hashtags and tags are rebuilt for reach: grounded player and event "
                    "names and their spelling variants first, then the writer's own, then "
                    "#tennis and #tennisedit, cut to the limits with #shorts last."
                ),
                when_on=(
                    "Hashtags and tags you write are merged into a list the pipeline "
                    "rebuilds around the grounded player and event names, so keep them few "
                    "and specific."
                ),
                when_off=(
                    "Hashtags and tags are published exactly as you write them, so choose "
                    "the full set the playbook recommends."
                ),
            ),
            YouTubeRule(
                key=STORY_TITLES,
                setting="youtube_rule_story_titles",
                enabled=story,
                summary=(
                    "Each title gets a story, rivalry, stakes or named-shot angle picked "
                    "from grounded facts, and generic titles are rewritten. Only applies "
                    "while the title pattern rule is on."
                ),
                when_on="Title: each video context names a title angle. Follow it.",
                when_off="Title: no per-video angle is given.",
            ),
        )
    )
