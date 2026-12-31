"""SetLedger's domain model: sets, venues, songs, recordings and artists, in SetLedger's own terms. It depends on nothing."""

import calendar
import functools
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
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
    song: int
    """SetLedger's own identity for the song the recording is of."""
    title: str
    artists: tuple[Artist, ...]
    """Every credited artist, in the provider's order."""
    isrc: str | None
    duration_ms: int | None
    release_date: str | None
    """When the recording's album came out, as `YYYY`, `YYYY-MM` or `YYYY-MM-DD`, whichever the provider knew."""
    local: bool
    """Whether it's a local file, which the DJ can link to a song."""


def released_from(release_date: str | None) -> date | None:
    """The first day a release date can mean: a year's or month's first day when that's all the provider knew. None when
    there's no date, or an impossible one, such as the year 0000.
    """
    if release_date is None:
        return None
    try:
        # Completed with as much of a month and day as it lacks.
        return date.fromisoformat(release_date + "-01-01"[len(release_date) - len("YYYY") :])
    except ValueError:
        return None


def months_before(day: date, months: int) -> date:
    """The same day of the month that many months earlier, or that month's last day if it's shorter. The first day there
    is, when that's before it.
    """
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    if year < date.min.year:
        return date.min
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def earliest_release(release_dates: Iterable[str | None]) -> str | None:
    """The earliest of the release dates, the first given if several mean the same day. None when none is a date."""
    dated = [(day, written) for written in release_dates if (day := released_from(written)) is not None]
    return min(dated, key=lambda found: found[0])[1] if dated else None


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


@dataclass(frozen=True)
class SetSummary:
    """A set without its tracks, for a list of sets."""

    venue: str
    set_date: date
    theme: str | None
    status: Status
    positions: int
    """How many positions it has, whatever is at them."""


@dataclass(frozen=True)
class PlacedRecording:
    """A recording at a position in a set."""

    venue: str
    set_date: date
    recording: Recording


@dataclass(frozen=True)
class Song:
    id: int
    """SetLedger's own identity for the song."""
    title: str
    artists: tuple[Artist, ...]
    """Every artist credited on any of its recordings."""


def repeated_songs(
    tracks: Sequence[Recording | Episode | UnknownTrack],
) -> list[tuple[Recording, tuple[int, ...]]]:
    """Each song a set holds more than once, by its recording at the first of its positions, with its positions counted
    from 0, by where it first comes.
    """
    positions: dict[int, tuple[Recording, list[int]]] = {}
    for position, track in enumerate(tracks):
        if isinstance(track, Recording):
            positions.setdefault(track.song, (track, []))[1].append(position)
    return [(recording, tuple(found)) for recording, found in positions.values() if len(found) > 1]


def repeated_lead_artists(tracks: Sequence[Recording | Episode | UnknownTrack]) -> list[Artist]:
    """Each artist who is the lead artist of more than one song in a set, by where they first come.

    A song held twice counts once: that's the song twice, not the artist.
    """
    songs: dict[Artist, set[int]] = {}
    for track in tracks:
        if isinstance(track, Recording) and track.artists:
            songs.setdefault(track.artists[0], set()).add(track.song)
    return [artist for artist, found in songs.items() if len(found) > 1]


# A title's suffix: its last ` - ` part, or a bracketed part at its end.
_DASH_SUFFIX = re.compile(r"(?P<rest>.*\S)\s+-\s+(?P<suffix>\S.*)")
# A bracketed suffix may hold brackets of its own, one level deep, as "(Live [Mono])" does.
_BRACKETED_SUFFIX = re.compile(r"(?P<rest>.*\S)\s*[(\[](?P<suffix>(?:[^()\[\]]|[(\[][^()\[\]]*[)\]])*)[)\]]")
# What splits a suffix into the things it names.
_PARTS = re.compile(r"\s*/\s*")
# Words that make a suffix a version suffix, naming another recording of the same song.
_VERSION_WORDS = re.compile(
    r"\b(?:remaster(?:ed)?|edit|mix|remix|version|mono|stereo|single|deluxe|explicit|clean|bonus)\b"
)
# Words that make a suffix name another kind of recording, which a version suffix's words don't hide.
_KEPT_WORDS = re.compile(r"\b(?:demo|instrumental|karaoke|a cappella|acapella)\b")
# Words that mark a recording as live, acoustic or unplugged: a separate song from any recording not marked the same.
_MARKED = re.compile(r"\b(?:live|acoustic|unplugged)\b")


@dataclass(frozen=True)
class _SongTitle:
    base: str
    """The title with every suffix removed, in lower case and single-spaced."""
    version_free: str
    """The title without its version suffixes, its other suffixes each bracketed, in lower case and single-spaced."""
    markers: frozenset[str]
    """Which of live, acoustic and unplugged its suffixes mark it as."""


# A curly apostrophe reads as a straight one, and an en or em dash as a hyphen, so they don't make titles differ.
_PLAIN = str.maketrans({"\u2019": "'", "\u2013": "-", "\u2014": "-"})


# Cached: grouping compares every recording with many others, and an archive holds only so many titles.
@functools.cache
def _song_title(title: str) -> _SongTitle:
    rest = " ".join(unicodedata.normalize("NFKC", title).casefold().translate(_PLAIN).split())
    kept: list[str] = []
    """The suffixes kept, from the last."""
    markers: set[str] = set()
    # A bracketed suffix first, so a ` - ` before it isn't taken to begin a suffix holding it.
    while match := _BRACKETED_SUFFIX.fullmatch(rest) or _DASH_SUFFIX.fullmatch(rest):
        rest = match["rest"]
        # A suffix can name several things, as "Reprise / Remastered 2009" does: only those naming a version go.
        parts = [part for part in _PARTS.split(match["suffix"].strip()) if part]
        for part in parts:
            markers.update(_MARKED.findall(part))
        # A part kept is read as a title in its turn, so a version it names, as "Live [Mono]" does, goes too.
        others = [
            _song_title(part).version_free
            for part in parts
            if _MARKED.search(part) or _KEPT_WORDS.search(part) or not _VERSION_WORDS.search(part)
        ]
        if others:
            kept.append(" / ".join(others))
    version_free = rest + "".join(f" ({suffix})" for suffix in reversed(kept))
    return _SongTitle(base=rest, version_free=version_free, markers=frozenset(markers))


def same_song_automatically(first: Recording, second: Recording) -> bool:
    """Whether two recordings are one song without asking: the same artists, and the same title once version suffixes,
    such as "Remastered", "Radio Edit" or "Extended Mix", are removed.

    A recording marked live, acoustic or unplugged keeps that suffix, so it's never one song with a recording that isn't.
    A local file is never one song with anything automatically.
    """
    # A local file is linked to a song only by the DJ. With no artist to go by, two recordings with one title may be
    # any two songs.
    return (
        not first.local
        and not second.local
        and bool(first.artists)
        and set(first.artists) == set(second.artists)
        and _song_title(first.title) == _song_title(second.title)
    )


# How alike, from 0 to 1, two titles must be for recordings by one lead artist to be a near-miss.
_NEAR_MISS_LIKENESS = 0.8


def near_miss(first: Recording, second: Recording) -> bool:
    """Whether only the DJ can say if two recordings are one song: they aren't one song automatically, but they have
    the same lead artist, are marked live, acoustic or unplugged alike, and have nearly the same title, or the same
    title once every suffix is removed.

    Two that would be one song automatically, but that the DJ's answers left in different songs, are near-misses too. The
    archive finds those, as this compares only the recordings' details.

    So a cover, by another lead artist, is never a near-miss, and nor is a live version of a recording that isn't live.
    Nor is a local file, which only the DJ links to a song.
    """
    if first.local or second.local or not first.artists or not second.artists or first.artists[0] != second.artists[0]:
        return False
    if same_song_automatically(first, second):
        return False
    titles = _song_title(first.title), _song_title(second.title)
    if titles[0].markers != titles[1].markers:
        return False
    if titles[0].base == titles[1].base:
        return True
    likeness = SequenceMatcher(None, titles[0].version_free, titles[1].version_free)
    # The quick ratios are upper bounds of the ratio, and much quicker to find.
    return (
        likeness.real_quick_ratio() >= _NEAR_MISS_LIKENESS
        and likeness.quick_ratio() >= _NEAR_MISS_LIKENESS
        and likeness.ratio() >= _NEAR_MISS_LIKENESS
    )
