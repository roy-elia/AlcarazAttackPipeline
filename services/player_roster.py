"""The fixed player roster that grounds names in metadata.

One list serves three readers: the grounding check that decides which names
the metadata may use, the reach expansion that adds each player's common
spellings as tags, and the reviewer's player picker on the Telegram review
card. Keeping them on one list means a player the reviewer can pick is always
one the grounding check recognises.

Aliases are compact (lowercase ASCII, no spaces) and are matched the same way
roster names are: as a whole word or a run of adjacent words joined together.
They exist because creators tag full names. "#carlosalcaraz" is one token,
so the bare surname never matched it and a caption that named the player in
its own hashtags grounded nobody. Nicknames are kept to ones that mean one
player in a tennis caption; ambiguous first names ("carlos", "alex") are left
out because a wrong grounding is worse than a missing one.

This module imports nothing from the pipeline so ``models`` can depend on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class RosterPlayer(str, Enum):
    """Players the pipeline can name. The value is the compact grounding key."""

    ALCARAZ = "alcaraz"
    SINNER = "sinner"
    DJOKOVIC = "djokovic"
    NADAL = "nadal"
    FEDERER = "federer"
    ZVEREV = "zverev"
    MEDVEDEV = "medvedev"
    FRITZ = "fritz"
    SHELTON = "shelton"
    DRAPER = "draper"
    RUNE = "rune"
    RUUD = "ruud"
    TSITSIPAS = "tsitsipas"
    RUBLEV = "rublev"
    DEMINAUR = "deminaur"
    FONSECA = "fonseca"
    KYRGIOS = "kyrgios"
    MURRAY = "murray"
    MUSETTI = "musetti"
    TIAFOE = "tiafoe"
    DIMITROV = "dimitrov"
    MENSIK = "mensik"


@dataclass(frozen=True, slots=True)
class RosterEntry:
    display: str
    aliases: tuple[str, ...] = ()
    #: Spellings people type into search. Added as tags only for a player the
    #: source or the reviewer already named, so none of them invents a subject.
    search_variants: tuple[str, ...] = ()


ROSTER: dict[RosterPlayer, RosterEntry] = {
    RosterPlayer.ALCARAZ: RosterEntry(
        "Alcaraz",
        aliases=("carlosalcaraz", "carlitos", "carlitosalcaraz"),
        search_variants=(
            "carlos alcaraz",
            "alcarez",
            "alcaraz garfia",
            "charly alcaraz",
        ),
    ),
    RosterPlayer.SINNER: RosterEntry(
        "Sinner",
        aliases=("janniksinner", "jannik"),
        search_variants=("jannik sinner", "janick sinner", "yannick sinner"),
    ),
    RosterPlayer.DJOKOVIC: RosterEntry(
        "Djokovic",
        aliases=("novakdjokovic", "novak", "nole", "djoker", "djokovich"),
        search_variants=("novak djokovic", "djokovich", "djoker", "nole"),
    ),
    RosterPlayer.NADAL: RosterEntry(
        "Nadal",
        aliases=("rafaelnadal", "rafanadal"),
        search_variants=("rafael nadal", "rafa nadal", "nadel"),
    ),
    RosterPlayer.FEDERER: RosterEntry(
        "Federer",
        aliases=("rogerfederer",),
        search_variants=("roger federer", "fed", "federrer"),
    ),
    RosterPlayer.ZVEREV: RosterEntry(
        "Zverev",
        aliases=("alexanderzverev", "saschazverev"),
        search_variants=("alexander zverev", "sascha zverev"),
    ),
    RosterPlayer.MEDVEDEV: RosterEntry(
        "Medvedev",
        aliases=("daniilmedvedev",),
        search_variants=("daniil medvedev", "medvedev tennis"),
    ),
    RosterPlayer.FRITZ: RosterEntry(
        "Fritz",
        aliases=("taylorfritz",),
        search_variants=("taylor fritz",),
    ),
    RosterPlayer.SHELTON: RosterEntry(
        "Shelton",
        aliases=("benshelton",),
        search_variants=("ben shelton",),
    ),
    RosterPlayer.DRAPER: RosterEntry(
        "Draper",
        aliases=("jackdraper",),
        search_variants=("jack draper",),
    ),
    RosterPlayer.RUNE: RosterEntry(
        "Rune",
        aliases=("holgerrune",),
        search_variants=("holger rune",),
    ),
    RosterPlayer.RUUD: RosterEntry(
        "Ruud",
        aliases=("casperruud",),
        search_variants=("casper ruud",),
    ),
    RosterPlayer.TSITSIPAS: RosterEntry(
        "Tsitsipas",
        aliases=("stefanostsitsipas",),
        search_variants=("stefanos tsitsipas", "tsitipas"),
    ),
    RosterPlayer.RUBLEV: RosterEntry(
        "Rublev",
        aliases=("andreyrublev",),
        search_variants=("andrey rublev",),
    ),
    RosterPlayer.DEMINAUR: RosterEntry(
        "De Minaur",
        aliases=("alexdeminaur",),
        search_variants=("alex de minaur", "de minaur"),
    ),
    RosterPlayer.FONSECA: RosterEntry(
        "Fonseca",
        aliases=("joaofonseca",),
        search_variants=("joao fonseca",),
    ),
    RosterPlayer.KYRGIOS: RosterEntry(
        "Kyrgios",
        aliases=("nickkyrgios",),
        search_variants=("nick kyrgios",),
    ),
    RosterPlayer.MURRAY: RosterEntry(
        "Murray",
        aliases=("andymurray",),
        search_variants=("andy murray",),
    ),
    RosterPlayer.MUSETTI: RosterEntry(
        "Musetti",
        aliases=("lorenzomusetti",),
        search_variants=("lorenzo musetti",),
    ),
    RosterPlayer.TIAFOE: RosterEntry(
        "Tiafoe",
        aliases=("francestiafoe",),
        search_variants=("frances tiafoe", "big foe"),
    ),
    RosterPlayer.DIMITROV: RosterEntry(
        "Dimitrov",
        aliases=("grigordimitrov",),
        search_variants=("grigor dimitrov",),
    ),
    RosterPlayer.MENSIK: RosterEntry(
        "Mensik",
        aliases=("jakubmensik",),
        search_variants=("jakub mensik",),
    ),
}

GROUNDED_PLAYER_NAMES: frozenset[str] = frozenset(player.value for player in RosterPlayer)

#: The most a reviewer can name. Two covers the two-player hook, which is the
#: measured best title shape; three names do not fit a 4-5 word title.
MAX_REVIEWER_NAMED_PLAYERS = 2


def player_display_name(name: str) -> str:
    """Return the roster's display spelling, or ``name`` title-cased.

    Names read off the screen by OCR can fall outside the roster and are kept
    as read; only roster keys get the curated spelling ("De Minaur", not
    "Deminaur").
    """

    compact = "".join(ch for ch in name.casefold() if ch.isalnum())
    try:
        return ROSTER[RosterPlayer(compact)].display
    except ValueError:
        return name.title()


def matching_players(runs: set[str]) -> set[str]:
    """Roster keys whose key or any alias appears among compact word runs."""

    return {
        player.value
        for player, entry in ROSTER.items()
        if player.value in runs or any(alias in runs for alias in entry.aliases)
    }
