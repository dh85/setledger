"""SetLedger's domain model: sets, venues, recordings and artists, in SetLedger's own terms. It depends on nothing."""

import re
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

# `<venue> <YYYY.MM.DD>`, with an optional ` (<theme>)`, and no space to spare at either end of the venue or theme.
_SET_NAME = re.compile(
    r"(?P<venue>\S(?:.*\S)?) (?P<year>[0-9]{4})\.(?P<month>[0-9]{2})\.(?P<day>[0-9]{2})"
    r"(?: \((?P<theme>[^\s()](?:[^()]*[^\s()])?)\))?"
)


@dataclass(frozen=True)
class SetName:
    """What a set playlist's name says about its set."""

    venue: str
    set_date: date
    theme: str | None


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
class Unavailable:
    """A position whose item wasn't available in the provider when the set was imported, and the DJ couldn't replace."""


@dataclass(frozen=True)
class Set:
    venue: str
    set_date: date
    theme: str | None
    status: Status
    tracks: tuple[Recording | Episode | Unavailable, ...]
    """What was at each position, in order."""
