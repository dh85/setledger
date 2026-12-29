"""The questions an import asks, which only the DJ can answer."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from setledger.domain import NotASet, SetName
from setledger.operations.grouping import NearMiss


@dataclass(frozen=True)
class ConfirmVenueNames:
    """Which of these venue names, proposed from the DJ's set playlists, are standard venue names?"""

    names: tuple[str, ...]
    """New venue names, in alphabetical order."""


@dataclass(frozen=True)
class ConfirmThemes:
    """Which of these themes, seen for the first time in the DJ's set playlists, are themes the DJ uses?"""

    themes: tuple[str, ...]
    """New themes, in alphabetical order."""


@dataclass(frozen=True)
class ReplaceUnavailable:
    """Some of this set playlist's items aren't available in the provider. Will the DJ replace them before the next import?

    If so, the set waits for the next import. If not, it's imported with an unknown track at each of those positions.
    """

    name: str
    """The set playlist's name."""
    positions: tuple[int, ...]
    """The unavailable items' positions, counted from 1 as the DJ sees them."""


@dataclass(frozen=True)
class KeepEpisode:
    """This set playlist holds a podcast episode. Is it part of the set, or a mistake?

    If it's part of the set, it keeps its position. If it's a mistake, it's left out, and the tracks after it move up.
    """

    name: str
    """The set playlist's name."""
    position: int
    """The episode's position, counted from 1 as the DJ sees it in the playlist."""
    title: str | None
    """The episode's title. None when it's unknown."""


@dataclass(frozen=True)
class SongTwice:
    """This performed set's playlist holds one song at several positions. Was it played that many times?

    The DJ answers with the positions that are mistakes, which are left out, so the tracks after them move up. None of
    them means it was played at each. Or they leave it for later: then the set is left out, and it's asked about again
    at the next import.
    """

    name: str
    """The set playlist's name."""
    title: str
    artists: tuple[str, ...]
    """The song's named artists, in credited order."""
    positions: tuple[int, ...]
    """Where it comes, counted from 1 as the DJ sees it in the playlist."""


@dataclass(frozen=True)
class OddName:
    """This playlist's name looks like a set's but doesn't fit `<venue> <YYYY.MM.DD>[ (<theme>)]`. Is it a set?

    The DJ answers with the set it is, or that it isn't a set, and the answer is remembered while the playlist keeps this
    name. Or they leave it for later: then it's left out, and asked about again at the next import.
    """

    name: str
    """The playlist's name."""


@dataclass(frozen=True)
class VenueSpelling:
    """The DJ didn't confirm this venue name as a standard name. Is it another spelling of a venue's, such as a typo or a
    former name?

    If the DJ says which venue it is, its sets are filed under that venue, waiting for their playlists to be renamed in
    the provider, and the spelling is remembered. Or they leave it for later: then its sets are left out, and it's asked
    about again at the next import.
    """

    name: str
    """The venue name as the set playlists spell it."""
    venues: tuple[str, ...]
    """Every standard venue name, the most like it first."""


@dataclass(frozen=True)
class ThemeSpelling:
    """The DJ didn't confirm this theme. Is it another spelling of a theme they use, such as a typo?

    If the DJ says which theme it is, its sets are given that theme, waiting for their playlists to be renamed in the
    provider, and the spelling is remembered. Or they leave it for later: then its sets are left out, and it's asked
    about again at the next import.
    """

    theme: str
    """The theme as the set playlists spell it."""
    themes: tuple[str, ...]
    """Every theme the DJ has confirmed, the most like it first."""


@dataclass(frozen=True)
class DuplicateSet:
    """These new playlists all name one set, the venue's on the set date. Which of them is the set?

    Only the playlist the DJ chooses is imported. Or they leave it for later: then none is, and it's asked about again at
    the next import.
    """

    venue: str
    """The set's standard venue name."""
    set_date: date
    names: tuple[str, ...]
    """The playlists' names, ordered by name and then by ID."""
    ids: tuple[str, ...]
    """The provider's IDs for the playlists, in the same order, to tell apart two with one name."""


@dataclass(frozen=True)
class NearMisses:
    """Is each of these pairs of recordings one song?

    The DJ answers each: one song, and the songs are grouped; two songs, and they're kept apart; or later, and it's
    asked about again at the next import. Answers are remembered, so a pair answered isn't asked about again.
    """

    pairs: tuple[NearMiss, ...]
    """At most ten, by the recordings' identities."""


class Asker(Protocol):
    """Puts an operation's questions to the DJ and gives back the answers."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        """The proposed names the DJ confirms as standard venue names."""
        ...

    def confirm_themes(self, question: ConfirmThemes) -> frozenset[str]:
        """The proposed themes the DJ confirms."""
        ...

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        """Whether the DJ will replace the set playlist's unavailable items before the next import."""
        ...

    def keep_episode(self, question: KeepEpisode) -> bool:
        """Whether the episode is part of the set, so it keeps its position, rather than being a mistake."""
        ...

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        """The positions of the song that are mistakes, none if it was played at each, or None to decide later.

        At least one of the question's positions must be kept, and every one left out must be one of them. The import
        refuses any other answer with a ValueError, and stores neither that set nor any after it.
        """
        ...

    def resolve_odd_name(self, question: OddName) -> SetName | NotASet | None:
        """The set the playlist is, NotASet if it isn't one, or None to decide later.

        A set must be one a set playlist can be named for: a venue and theme with no space at either end, and a theme
        that isn't empty and holds no brackets. The import refuses any other with a ValueError, and stores nothing.
        """
        ...

    def resolve_venue_spelling(self, question: VenueSpelling) -> str | None:
        """The standard name of the venue the spelling is, or None to decide later.

        It must be one of the question's venues. The import refuses any other with a ValueError, and stores nothing.
        """
        ...

    def resolve_theme_spelling(self, question: ThemeSpelling) -> str | None:
        """The confirmed theme the spelling is, or None to decide later.

        It must be one of the question's themes. The import refuses any other with a ValueError, and stores nothing.
        """
        ...

    def resolve_duplicate_set(self, question: DuplicateSet) -> int | None:
        """Where the playlist that is the set comes in the question's names, counted from 0, or None to decide later.

        Two playlists can have one name, so the DJ chooses by position. The import refuses a position with no name with
        a ValueError, and stores nothing.
        """
        ...

    def resolve_near_misses(self, question: NearMisses) -> Sequence[bool | None]:
        """For each pair in turn, whether it's one song, or None to decide later.

        The import refuses answers that aren't one for each pair with a ValueError, and stores none of that batch.
        """
        ...
