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


# Something a name may give as a date in any format, whether or not it's a possible one: three groups of digits split by
# dots, dashes, slashes, underscores or spaces; eight digits in a row; or a day and a year with a month's name, either
# way round. A year alone, or a month's name alone, isn't a date.
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DAY = r"[0-9]{1,2}(?:st|nd|rd|th)?"
_DATE_LIKE = re.compile(
    rf"(?<![0-9])(?:[0-9]{{1,4}}[./_ -][0-9]{{1,2}}[./_ -][0-9]{{1,4}}|[0-9]{{8}})(?![0-9])"
    rf"|\b{_DAY} {_MONTH},? [0-9]{{2,4}}\b"
    rf"|\b{_MONTH} {_DAY},? [0-9]{{2,4}}\b",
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
        return f"{self.venue} {self.set_date:%Y.%m.%d}{theme}"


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
