"""SetLedger's domain model: sets, venues, recordings and artists, in SetLedger's own terms. It depends on nothing."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

# `<venue> <YYYY.MM.DD>`, with an optional ` (<theme>)`, and no space to spare at either end of the venue or theme.
_SET_NAME = re.compile(
    r"(?P<venue>\S(?:.*\S)?) (?P<year>[0-9]{4})\.(?P<month>[0-9]{2})\.(?P<day>[0-9]{2})"
    r"(?: \((?P<theme>[^\s()](?:[^()]*[^\s()])?)\))?"
)


# Something a name may give as a date in any format, whether or not it's a possible one: eight digits in a row, or three
# parts split by a dot, dash, slash, underscore, comma, spaces or "of", in any order, of which one may be a month's name
# and the others are numbers, such as 07.01.2025, 2025 01 07, 7-Jan-2025 or 7th of January 2025. Only digits end a number,
# so a date typed against the venue or extra text still counts. A year alone isn't a date, and nor are months' names alone.
_NUMBER = r"[0-9]{1,4}(?:st|nd|rd|th)?"
# A month's full name or its abbreviation, so a word that only begins like one, such as "Mayhem", isn't taken for it.
_MONTH = (
    r"(?<![a-z])(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])\.?"
)
_SPLIT = r"(?:\s*[./_,-]\s*|\s+(?:of\s+)?)"
_DATE_LIKE = re.compile(
    rf"(?<![0-9])(?:[0-9]{{8}}|{_NUMBER}{_SPLIT}{_NUMBER}{_SPLIT}{_NUMBER}|{_NUMBER}{_SPLIT}{_MONTH}{_SPLIT}{_NUMBER}"
    rf"|{_NUMBER}{_SPLIT}{_NUMBER}{_SPLIT}{_MONTH}|{_MONTH}{_SPLIT}{_NUMBER}{_SPLIT}{_NUMBER})(?![0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SetName:
    """What a set playlist's name says about its set."""

    venue: str
    set_date: date
    theme: str | None

    def playlist_name(self) -> str:
        """The name a set playlist for this set has: `<venue> <YYYY.MM.DD>`, with ` (<theme>)` for a themed set."""
        theme = "" if self.theme is None else f" ({self.theme})"
        return f"{self.venue} {written_set_date(self.set_date)}{theme}"


def written_set_date(set_date: date) -> str:
    """A set date as a set playlist's name writes it: `YYYY.MM.DD`."""
    # Formatted by hand: strftime's %Y doesn't pad a year before 1000 on every platform.
    return f"{set_date.year:04}.{set_date.month:02}.{set_date.day:02}"


def parse_set_name(name: str) -> SetName | None:
    """The set a playlist's name strictly names, or None when the name doesn't fit the pattern or its date is impossible."""
    match = _SET_NAME.fullmatch(name)
    if not match:
        return None
    try:
        set_date = date(int(match["year"]), int(match["month"]), int(match["day"]))
    except ValueError:
        return None
    return SetName(venue=match["venue"], set_date=set_date, theme=match["theme"])


def has_date(name: str) -> bool:
    """Whether a playlist's name holds anything like a date, in any format and whether or not it's a possible one."""
    return _DATE_LIKE.search(name) is not None


@dataclass(frozen=True)
class NotASet:
    """The DJ's answer that a playlist whose name looks like a set's isn't one."""


class Status(StrEnum):
    PERFORMED = "performed"
    PLANNED = "planned"


def status_on(set_date: date, today: date) -> Status:
    """A set dated before today has been performed. One dated today or later is still planned."""
    return Status.PERFORMED if set_date < today else Status.PLANNED


@dataclass(frozen=True)
class Artist:
    id: int
    """SetLedger's own identity for the artist."""
    name: str | None
    """A local file's artist can have no name."""


@dataclass(frozen=True)
class Recording:
    id: int
    """SetLedger's own identity for the recording."""
    title: str
    artists: tuple[Artist, ...]
    """Every credited artist, in the provider's order."""
    isrc: str | None
    duration_ms: int | None
    release_date: str | None
    """When the recording's album came out, as `YYYY`, `YYYY-MM` or `YYYY-MM-DD`, whichever the provider knew."""


@dataclass(frozen=True)
class Episode:
    """A podcast episode at a position in a set."""

    title: str | None
    """None when it's unknown."""


@dataclass(frozen=True)
class UnknownTrack:
    """A position whose recording the provider no longer has and SetLedger never knew.

    Its item wasn't available in the provider when the set was imported, and the DJ couldn't replace it.
    """


@dataclass(frozen=True)
class Set:
    venue: str
    set_date: date
    theme: str | None
    status: Status
    tracks: tuple[Recording | Episode | UnknownTrack, ...]
    """What was at each position, in order."""


def repeated_recordings(
    tracks: Sequence[Recording | Episode | UnknownTrack],
) -> list[tuple[Recording, tuple[int, ...]]]:
    """Each recording a set holds more than once, with its positions counted from 0, by where it first comes."""
    positions: dict[Recording, list[int]] = {}
    for position, track in enumerate(tracks):
        if isinstance(track, Recording):
            positions.setdefault(track, []).append(position)
    return [(recording, tuple(found)) for recording, found in positions.items() if len(found) > 1]


def repeated_lead_artists(tracks: Sequence[Recording | Episode | UnknownTrack]) -> list[Artist]:
    """Each artist who is the lead artist of more than one recording in a set, by where they first come.

    A recording held twice counts once: that's the song twice, not the artist.
    """
    recordings: dict[Artist, set[int]] = {}
    for track in tracks:
        if isinstance(track, Recording) and track.artists:
            recordings.setdefault(track.artists[0], set()).add(track.id)
    return [artist for artist, found in recordings.items() if len(found) > 1]
