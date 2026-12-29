"""The MCP server, through which the DJ's own Claude asks about the archive (ADR 0004).

A thin front end, as the command line is: each tool calls an operation and puts what it returns, or why it was refused, in a
form Claude reads. The rules and queries are the operations'.
"""

import contextlib
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, ToolAnnotations

from setledger import domain, operations
from setledger.domain import Status
from setledger.storage import Archive, StorageError, open_archive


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


def _shown(position: int, track: domain.Recording | domain.Episode | domain.UnknownTrack) -> ShownTrack:
    if isinstance(track, domain.Recording):
        return ShownTrack(position, "track", track.title, [artist.name for artist in track.artists if artist.name])
    if isinstance(track, domain.Episode):
        return ShownTrack(position, "episode", track.title, [])
    return ShownTrack(position, "unknown track", None, [])


@contextlib.contextmanager
def _asking() -> Generator[Archive]:
    """The archive, with a refusal the DJ or Claude can act on given to Claude in its own words.

    Opened for each call, so a problem opening it is Claude's to report, and not a server that never starts.
    """
    try:
        with open_archive() as archive:
            yield archive
    except (
        StorageError,
        operations.NameNotFound,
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
        venue: str | None = None, since: date | None = None, until: date | None = None, theme: str | None = None
    ) -> ListedSets:
        """List the DJ's sets, oldest first, optionally only those at a venue, in a date range, or with a theme such as
        Xmas or Halloween.

        Dates are YYYY-MM-DD, and since and until are both included. A set is identified by its venue and set date, the
        date of the night it started. A performed set has been played, and a planned set hasn't yet. A set's
        positions count everything in it: tracks, podcast episodes and unknown tracks. Use show_set to see them.
        """
        with _asking() as archive:
            found = operations.sets(archive, today(), venue=venue, since=since, until=until, theme=theme)
        return ListedSets([ListedSet(one.venue, one.set_date, one.theme, one.status, len(one.tracks)) for one in found])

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

    return server
