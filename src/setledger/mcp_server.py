"""The MCP server, through which the DJ's own Claude asks about the archive (ADR 0004).

A thin front end, as the command line is: each tool calls an operation and puts what it returns, or why it was refused, in a
form Claude reads. The rules and queries are the operations'.
"""

import contextlib
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, ToolAnnotations

from setledger import domain, operations
from setledger.domain import Status
from setledger.settings import Settings, SettingsError, load_settings
from setledger.storage import ArchiveReader, StorageError, open_archive


@dataclass(frozen=True)
class ListedSet:
    """A set in a list of sets."""

    venue: str
    set_date: date
    theme: str | None
    status: Status
    positions: int
    """How many positions it has, whatever is at them."""


@dataclass(frozen=True)
class ListedSets:
    sets: list[ListedSet]
    total: int
    """How many there are, which can be more than are listed."""


@dataclass(frozen=True)
class ShownTrack:
    """What was at one position of a set."""

    position: int
    """Counted from 1."""
    kind: Literal["track", "episode", "unknown track"]
    title: str | None
    artists: list[str]
    """Every named artist, in the provider's order."""


@dataclass(frozen=True)
class ShownSet:
    venue: str
    set_date: date
    theme: str | None
    status: Status
    tracks: list[ShownTrack]


@dataclass(frozen=True)
class ShownSong:
    song: int
    """SetLedger's number for the song."""
    title: str
    artists: list[str]
    plays: int
    last_played: date | None
    """The set date it was last played on, at any venue. None when it has never been played."""


@dataclass(frozen=True)
class ShownSongs:
    songs: list[ShownSong]
    total: int
    """How many there are, which can be more than are listed."""


@dataclass(frozen=True)
class ShownPlayCount:
    name: str
    """The song's title, the artist's name or the venue's."""
    plays: int
    song: int | None
    """SetLedger's number for the song, when counting by song."""
    artists: list[str]
    """The song's artists, when counting by song."""


@dataclass(frozen=True)
class ShownPlayCounts:
    counts: list[ShownPlayCount]
    total: int
    """How many there are, which can be more than are listed."""


def _names(artists: Iterable[domain.Artist]) -> list[str]:
    return [artist.name for artist in artists if artist.name]


def _shown_songs(found: operations.FoundSongs) -> ShownSongs:
    songs = [
        ShownSong(one.song.id, one.song.title, _names(one.song.artists), one.plays, one.last_played)
        for one in found.songs
    ]
    return ShownSongs(songs, found.total)


def _shown_count(count: operations.PlayCount) -> ShownPlayCount:
    if isinstance(count.of, domain.Song):
        return ShownPlayCount(count.name, count.plays, count.of.id, _names(count.of.artists))
    return ShownPlayCount(count.name, count.plays, None, [])


def _shown(position: int, track: domain.Recording | domain.Episode | domain.UnknownTrack) -> ShownTrack:
    if isinstance(track, domain.Recording):
        return ShownTrack(position, "track", track.title, _names(track.artists))
    if isinstance(track, domain.Episode):
        return ShownTrack(position, "episode", track.title, [])
    return ShownTrack(position, "unknown track", None, [])


@contextlib.contextmanager
def _asking() -> Generator[ArchiveReader]:
    """The archive, for a tool that only reads, with a refusal the DJ or Claude can act on given to Claude in its own words.

    Opened for each call, so a problem opening it is Claude's to report, and not a server that never starts.
    """
    try:
        with open_archive() as archive:
            yield archive
    except (
        StorageError,
        SettingsError,
        operations.NameNotFound,
        operations.ArtistNotFound,
        operations.ImpossibleFilter,
        operations.DateRangeReversed,
        operations.SetNotFound,
    ) as error:
        raise ToolError(str(error)) from error


class _Server(MCPServer):
    """An MCP server that refuses an argument a tool doesn't have.

    The SDK ignores one, so Claude could take every set for those that meet a filter that doesn't exist.
    """

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        for tool in await self.list_tools():
            known = tool.input_schema["properties"]
            unknown = sorted(arguments.keys() - known.keys())
            if tool.name == name and unknown:
                raise ToolError(f"{name} has no argument {', '.join(unknown)}: it has {', '.join(known)}")
        return await super().call_tool(name, arguments, context)


def make_server(today: Callable[[], date] = date.today) -> MCPServer:
    """The MCP server, on the archive in the user's data folder. Today is asked for at each call, as it can run for days."""
    server = _Server("setledger")
    reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    # The tools are coroutines, which the server runs one at a time on its event loop, so two calls made together never
    # both migrate the archive.

    @server.tool(annotations=reads)
    async def list_sets(
        venue: str | None = None,
        since: date | None = None,
        until: date | None = None,
        theme: str | None = None,
        limit: int = operations.ANSWER_LIMIT,
    ) -> ListedSets:
        """List the DJ's sets, performed and planned, the newest first, optionally only those at a venue, in a date
        range, or with a theme such as Xmas or Halloween.

        Dates are YYYY-MM-DD, and since and until are both included. A set is identified by its venue and set date, the
        date of the night it started. A performed set has been played, and a planned set hasn't yet. A set's
        positions count everything in it: tracks, podcast episodes and unknown tracks. Use show_set to see them.

        At most limit sets are listed. total says how many there are, so if it's more, say so or ask for more.
        """
        with _asking() as archive:
            found = operations.sets(archive, today(), venue=venue, since=since, until=until, theme=theme, limit=limit)
        listed = [ListedSet(one.venue, one.set_date, one.theme, one.status, one.positions) for one in found.sets]
        return ListedSets(listed, found.total)

    @server.tool(annotations=reads)
    async def show_set(venue: str, set_date: date) -> ShownSet:
        """Show one of the DJ's sets, by its venue and set date (YYYY-MM-DD), with its tracks in the order played, or
        planned.

        An episode is a podcast episode that was part of the set. An unknown track is a position whose recording
        SetLedger never knew, because Spotify no longer had it.
        """
        with _asking() as archive:
            found = operations.show_set(archive, venue, set_date, today())
        tracks = [_shown(position, track) for position, track in enumerate(found.tracks, start=1)]
        return ShownSet(found.venue, found.set_date, found.theme, found.status, tracks)

    @server.tool(annotations=reads)
    async def find_songs(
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
        limit: int = operations.ANSWER_LIMIT,
    ) -> ShownSongs:
        """Find songs in the DJ's sets meeting every filter given, the most played first.

        Songs are counted, not recordings: a radio edit and an album version are one song. Dates are YYYY-MM-DD, and
        the first and last days of a range are both included.

        venue, since and until choose the sets a song is in, by venue and set date, and plays counts only its plays in
        those sets. Songs in planned sets are found too, with 0 plays if they haven't been played there: give min_plays=1
        for only songs played. last_played is always at any venue, and last_played_since and last_played_until leave out
        songs never played. For songs not played since a day, give the day before it as last_played_until.

        artist is an artist's full name, in any case, credited anywhere on the song. unplayed finds only songs in planned
        sets that the DJ has never played at any venue. new_release finds only songs first released recently: in the last
        12 months, unless the DJ has changed that in their settings.

        At most limit songs are listed. total says how many were found, so if it's more, say so or ask for more.
        """
        with _asking() as archive:
            return _shown_songs(
                operations.find_songs(
                    archive,
                    today(),
                    venue=venue,
                    since=since,
                    until=until,
                    artist=artist,
                    min_plays=min_plays,
                    max_plays=max_plays,
                    last_played_since=last_played_since,
                    last_played_until=last_played_until,
                    unplayed=unplayed,
                    new_release=new_release,
                    limit=limit,
                    # Read only when needed, so settings that can't be read don't stop every search.
                    settings=load_settings() if new_release else Settings(),
                )
            )

    @server.tool(annotations=reads)
    async def play_counts(
        by: operations.CountedBy,
        venue: str | None = None,
        since: date | None = None,
        until: date | None = None,
        limit: int = operations.ANSWER_LIMIT,
    ) -> ShownPlayCounts:
        """Count what the DJ has played by song, artist or venue, the most played first, optionally only at a venue or in
        a range of set dates.

        Only performed sets count. Dates are YYYY-MM-DD, and since and until are both included. Songs are counted, not
        recordings, so plays of a radio edit and an album version add up. A play counts for every artist credited on the
        song, so counts by artist add up to more than the songs played. Two artists with one name are listed separately.

        At most limit counts are listed. total says how many there are, so if it's more, say so or ask for more.
        """
        with _asking() as archive:
            found = operations.play_counts(archive, today(), by=by, venue=venue, since=since, until=until, limit=limit)
        return ShownPlayCounts([_shown_count(count) for count in found.counts], found.total)

    @server.tool(annotations=reads)
    async def rediscoveries(limit: int = operations.ANSWER_LIMIT) -> ShownSongs:
        """List songs the DJ has played before and could bring back, those not played at any venue for longest first.

        Every song ever played is in the list, so recently played ones come at its end. plays counts plays at every
        venue. For songs played at one venue or by one artist, use find_songs with last_played_until.

        At most limit songs are listed. total says how many there are, so if it's more, say so or ask for more.
        """
        with _asking() as archive:
            return _shown_songs(operations.rediscoveries(archive, today(), limit=limit))

    return server
