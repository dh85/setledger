"""The operations: what SetLedger does, driven alike by the command line and the MCP server.

Where only the DJ can decide, an operation asks a structured question and acts on the answer.
"""

import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Literal

from setledger import domain
from setledger.domain import Status, status_on
from setledger.operations.grouping import (
    NEAR_MISS_BATCH,
    NearMiss,
    Ungrouped,
    link_local_file,
    recordings_of_its_song,
    ungroup,
)
from setledger.operations.importing.execution import import_from_history
from setledger.operations.importing.questions import (
    Asker,
    ConfirmThemes,
    ConfirmVenueNames,
    DuplicateSet,
    KeepEpisode,
    NearMisses,
    OddName,
    ReplaceUnavailable,
    SongTwice,
    ThemeSpelling,
    VenueSpelling,
)
from setledger.operations.importing.results import (
    AskingNearMisses,
    Grouped,
    ImportSummary,
    LeadArtistTwice,
    Reading,
    Unreadable,
)
from setledger.operations.names import (
    CorrectedName,
    NameNotFound,
    ThemeNotFound,
    VenueNotFound,
    corrected_names,
    likeness,
    standard_theme,
    standard_venue,
)
from setledger.settings import Settings
from setledger.storage import Archive

__all__ = [
    "ANSWER_LIMIT",
    "NEAR_MISS_BATCH",
    "ArtistNotFound",
    "Asker",
    "AskingNearMisses",
    "ConfirmThemes",
    "ConfirmVenueNames",
    "CorrectedName",
    "CountedBy",
    "DateRangeReversed",
    "DuplicateSet",
    "FoundSong",
    "FoundSongs",
    "Grouped",
    "ImportSummary",
    "ImpossibleFilter",
    "KeepEpisode",
    "LeadArtistTwice",
    "NameNotFound",
    "NearMiss",
    "NearMisses",
    "OddName",
    "PlayCount",
    "PlayCounts",
    "Reading",
    "ReplaceUnavailable",
    "SetNotFound",
    "SongTwice",
    "ThemeNotFound",
    "ThemeSpelling",
    "Ungrouped",
    "Unreadable",
    "VenueNotFound",
    "VenueSpelling",
    "corrected_names",
    "find_songs",
    "import_from_history",
    "link_local_file",
    "play_counts",
    "recordings_of_its_song",
    "rediscoveries",
    "sets",
    "show_set",
    "ungroup",
]


class SetNotFound(LookupError):
    """The archive holds no set at that venue on that set date."""


class ArtistNotFound(LookupError):
    """The archive knows no artist by the name given."""

    def __init__(self, name: str, closest: tuple[str, ...]) -> None:
        listed = f"the closest are {', '.join(closest)}" if closest else "it has no artists yet"
        super().__init__(f"the archive knows no artist {name!r}: {listed}")
        self.name = name
        self.closest = closest
        """The names most like it, the closest first."""


class DateRangeReversed(ValueError):
    """The date range ends before it starts, so it would hold no set, whatever the archive does."""


class ImpossibleFilter(ValueError):
    """A range of plays that ends before it starts, or a limit below 1: nothing could meet it, whatever the archive holds."""


def _check_range(since: date | None, until: date | None) -> None:
    if since is not None and until is not None and since > until:
        starts, ends = domain.written_set_date(since), domain.written_set_date(until)
        raise DateRangeReversed(f"the date range starts on {starts}, after it ends on {ends}")


def _in_range(day: date, since: date | None, until: date | None) -> bool:
    """Whether a day is in a date range, which includes its first and last days."""
    return (since is None or since <= day) and (until is None or day <= until)


def sets(
    archive: Archive,
    today: date,
    *,
    venue: str | None = None,
    since: date | None = None,
    until: date | None = None,
    theme: str | None = None,
) -> list[domain.Set]:
    """Every set in the archive meeting all the filters given, by set date and then venue, with its status on the given
    day. The days since and until are both included.

    The venue and theme can be given in any case or by another spelling the DJ has resolved. One the archive doesn't
    know is refused with VenueNotFound or ThemeNotFound, and a range that ends before it starts with DateRangeReversed.
    """
    _check_range(since, until)
    return archive.sets(
        today,
        venue=None if venue is None else standard_venue(archive, venue),
        since=since,
        until=until,
        theme=None if theme is None else standard_theme(archive, theme),
    )


def show_set(archive: Archive, venue: str, set_date: date, today: date) -> domain.Set:
    """The set at a venue on a set date, with its status on the given day.

    The venue can be given as for sets, and is refused as there when the archive doesn't know it. A set the archive
    doesn't hold is refused with SetNotFound.
    """
    standard = standard_venue(archive, venue)
    found = archive.sets(today, venue=standard, since=set_date, until=set_date)
    if not found:
        raise SetNotFound(f"the archive holds no set at {standard} on {domain.written_set_date(set_date)}")
    # A venue has at most one set per set date.
    return found[0]


ANSWER_LIMIT = 50
"""The most songs or play counts an answer holds, unless more are asked for."""
_DEFAULT_SETTINGS = Settings()
_CLOSEST_ARTISTS = 5
"""How many artists are suggested for a name the archive doesn't know."""


@dataclass(frozen=True)
class FoundSong:
    song: domain.Song
    """Shown under the title of its most recently played recording, or of its latest planned one if it's unplayed."""
    plays: int
    """How many times it was played, at the venue and in the dates asked about."""
    last_played: date | None
    """The set date it was last played on, at any venue. None when it's unplayed."""


@dataclass(frozen=True)
class FoundSongs:
    songs: tuple[FoundSong, ...]
    """The first of the songs found, up to the limit."""
    total: int
    """How many songs were found."""


@dataclass(frozen=True)
class _SongInSets:
    """A song in at least one set, and every place it has in one."""

    song: domain.Song
    recordings: tuple[domain.Recording, ...]
    placed: tuple[domain.PlacedRecording, ...]
    """The latest first."""
    played: tuple[domain.PlacedRecording, ...]
    """Its places in performed sets, the latest first."""


def _songs_in_sets(archive: Archive, today: date) -> list[_SongInSets]:
    recordings, placed = archive.placed_recordings()
    recordings_of: dict[int, list[domain.Recording]] = {}
    for recording in recordings:
        recordings_of.setdefault(recording.song, []).append(recording)
    placed_of: dict[int, list[domain.PlacedRecording]] = {}
    for place in placed:
        placed_of.setdefault(place.recording.song, []).append(place)
    found: list[_SongInSets] = []
    for song, places in placed_of.items():
        played = [place for place in places if status_on(place.set_date, today) is Status.PERFORMED]
        shown = (played or places)[0].recording
        found.append(
            _SongInSets(
                song=domain.Song(song, shown.title, _credited_on([shown, *recordings_of[song]])),
                recordings=tuple(recordings_of[song]),
                placed=tuple(places),
                played=tuple(played),
            )
        )
    return found


def _comparable(name: str) -> str:
    """An artist's name, to compare with another, whatever its case and however its accents are stored."""
    return unicodedata.normalize("NFC", name).casefold()


def _credited_on(recordings: list[domain.Recording]) -> tuple[domain.Artist, ...]:
    """Every artist credited on a song's recordings, in the order given, each once.

    A local file doesn't say which artist of a name it credits, so each of its artists is new to the archive. Within a
    song, one with the name of another credited on it is taken to be that artist.
    """
    named: dict[str, domain.Artist] = {}
    for recording in sorted(recordings, key=lambda recording: recording.local):
        for artist in recording.artists:
            if artist.name:
                named.setdefault(_comparable(artist.name), artist)
    return tuple(
        dict.fromkeys(
            named[_comparable(artist.name)] if recording.local and artist.name else artist
            for recording in recordings
            for artist in recording.artists
        )
    )


def _artists_named(songs: list[_SongInSets], name: str) -> set[domain.Artist]:
    """Every artist with a name, whatever its case: two artists can share one."""
    named = {artist: artist.name for one in songs for artist in one.song.artists if artist.name}
    found = {artist for artist, known in named.items() if _comparable(known) == _comparable(name)}
    if not found:
        likely = sorted(sorted(set(named.values())), key=lambda known: likeness(name, known), reverse=True)
        raise ArtistNotFound(name, tuple(likely[:_CLOSEST_ARTISTS]))
    return found


def _check_limit(limit: int) -> None:
    if limit < 1:
        raise ImpossibleFilter(f"the limit must be at least 1, not {limit}")


def find_songs(
    archive: Archive,
    today: date,
    *,
    venue: str | None = None,
    since: date | None = None,
    until: date | None = None,
    artist: str | None = None,
    min_plays: int | None = None,
    max_plays: int | None = None,
    last_played_since: date | None = None,
    last_played_until: date | None = None,
    unplayed: bool = False,
    new_release: bool = False,
    limit: int = ANSWER_LIMIT,
    settings: Settings = _DEFAULT_SETTINGS,
) -> FoundSongs:
    """Every song in the archive's sets, performed or planned, meeting all the filters given: the most played first, and
    then by title.

    The venue and dates choose the sets the song is in, and its plays are counted in those sets. When it was last played,
    and whether it's unplayed, are about every venue. A song never played was last played in no date range. An artist is
    any credited on any of the song's recordings, by their full name in any case. A new release was first released
    within the settings' months before today.

    The venue is given and refused as for sets, and an artist the archive doesn't know is refused with ArtistNotFound. A
    date range that ends before it starts is refused with DateRangeReversed, and a range of plays that does, or a limit
    below 1, with ImpossibleFilter.
    """
    _check_range(since, until)
    _check_range(last_played_since, last_played_until)
    _check_limit(limit)
    if min_plays is not None and max_plays is not None and min_plays > max_plays:
        raise ImpossibleFilter(f"no song has at least {min_plays} plays and at most {max_plays}")
    standard = None if venue is None else standard_venue(archive, venue)
    songs = _songs_in_sets(archive, today)
    artists = None if artist is None else _artists_named(songs, artist)
    new_since = domain.months_before(today, settings.new_release_months)

    def asked_about(place: domain.PlacedRecording) -> bool:
        return standard in (None, place.venue) and _in_range(place.set_date, since, until)

    def matches(one: _SongInSets, found: FoundSong) -> bool:
        if artists is not None and artists.isdisjoint(one.song.artists):
            return False
        if (min_plays is not None and found.plays < min_plays) or (max_plays is not None and found.plays > max_plays):
            return False
        if (last_played_since is not None or last_played_until is not None) and (
            found.last_played is None or not _in_range(found.last_played, last_played_since, last_played_until)
        ):
            return False
        if unplayed and one.played:
            return False
        if new_release:
            released = domain.released_from(domain.earliest_release(each.release_date for each in one.recordings))
            return released is not None and released >= new_since
        return True

    found = [
        candidate
        for one in songs
        if any(asked_about(place) for place in one.placed)
        and matches(one, candidate := _found(one, sum(asked_about(place) for place in one.played)))
    ]
    found.sort(key=lambda each: (-each.plays, each.song.title.casefold()))
    return FoundSongs(tuple(found[:limit]), len(found))


def _found(one: _SongInSets, plays: int) -> FoundSong:
    return FoundSong(one.song, plays, one.played[0].set_date if one.played else None)


type CountedBy = Literal["song", "artist", "venue"]


@dataclass(frozen=True)
class PlayCount:
    name: str
    """The song's title, the artist's name or the venue's standard name."""
    of: domain.Song | domain.Artist | str
    """The song or artist played, or the standard name of the venue played at."""
    plays: int


@dataclass(frozen=True)
class PlayCounts:
    counts: tuple[PlayCount, ...]
    """The first of the play counts, up to the limit."""
    total: int
    """How many songs, artists or venues have a play count."""


def play_counts(
    archive: Archive,
    today: date,
    *,
    by: CountedBy,
    venue: str | None = None,
    since: date | None = None,
    until: date | None = None,
    limit: int = ANSWER_LIMIT,
) -> PlayCounts:
    """How many times each song, artist or venue was played, or played at, in performed sets, at a venue and in a date
    range if they're given: the most played first, and then by name.

    A play of a song is a play for every artist credited on any of its recordings. An artist with no name isn't
    counted. The venue, date range and limit are refused as for find_songs.
    """
    _check_range(since, until)
    _check_limit(limit)
    standard = None if venue is None else standard_venue(archive, venue)
    plays: Counter[tuple[str, domain.Song | domain.Artist | str]] = Counter()
    """By name and what has that name, as two songs or artists can share one."""
    for one in _songs_in_sets(archive, today):
        for place in one.played:
            if standard not in (None, place.venue) or not _in_range(place.set_date, since, until):
                continue
            if by == "song":
                plays[one.song.title, one.song] += 1
            elif by == "artist":
                plays.update((artist.name, artist) for artist in one.song.artists if artist.name)
            else:
                plays[place.venue, place.venue] += 1
    ordered = sorted(plays.items(), key=lambda item: (-item[1], item[0][0].casefold()))
    return PlayCounts(tuple(PlayCount(name, of, count) for (name, of), count in ordered[:limit]), len(ordered))


def rediscoveries(archive: Archive, today: date, *, limit: int = ANSWER_LIMIT) -> FoundSongs:
    """Every song played before, the longest since it was last played at any venue first, and then by title.

    Its plays are counted at every venue. A limit below 1 is refused with ImpossibleFilter.
    """
    _check_limit(limit)
    played = [one for one in _songs_in_sets(archive, today) if one.played]
    played.sort(key=lambda one: (one.played[0].set_date, one.song.title.casefold()))
    return FoundSongs(tuple(_found(one, len(one.played)) for one in played[:limit]), len(played))
