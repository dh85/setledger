"""The music library interface: what SetLedger reads from a provider, in SetLedger's own terms (ADR 0005)."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Playlist:
    """A playlist in the DJ's library, as the provider lists it."""

    id: str
    name: str
    owned: bool
    """Whether it's the DJ's own, rather than one they only follow."""
    change_marker: str | None
    """Changes whenever the playlist does, so an unchanged marker means an unchanged playlist.

    None when it's unknown. It's never empty.
    """


@dataclass(frozen=True)
class Artist:
    """An artist credited on a track, as the provider credits them."""

    name: str | None
    """A local file's artist can have no name."""
    id: str | None
    """The provider's ID for the artist. None when it's unknown, as for a local file's artist."""


@dataclass(frozen=True)
class Track:
    """A music item: it plays one recording. Local files count as tracks.

    A local file never has an ID or an ISRC: making one with either is a ValueError.
    """

    title: str
    artists: tuple[Artist, ...]
    """Every credited artist, in the provider's order."""
    id: str | None
    """The provider's ID for the recording. None for a local file, and when it's unknown."""
    isrc: str | None
    """None for a local file, and when it's unknown."""
    duration_ms: int | None
    """None when it's unknown."""
    release_date: str | None
    """When the recording's album came out, as `YYYY`, `YYYY-MM` or `YYYY-MM-DD`, whichever the provider knows.

    None when it's unknown.
    """
    local: bool
    """Whether the track is a local file. A track isn't one just because its ID is unknown.

    When the provider doesn't say, the music library decides: a track with no ID is a local file, and any other isn't.
    """

    def __post_init__(self) -> None:
        if self.local and (self.id is not None or self.isrc is not None):
            raise ValueError(f"{self.title!r} is a local file, which can't have an ID or an ISRC")


@dataclass(frozen=True)
class Episode:
    """A podcast episode in a playlist."""

    title: str | None
    """None when it's unknown."""


@dataclass(frozen=True)
class UnavailableItem:
    """An item the provider returns with no content, for example because it was removed, or one SetLedger can't play."""


@dataclass(frozen=True)
class MusicVideo:
    """A music video in a playlist. SetLedger keeps nothing about it: the DJ is told its position, to swap in the song."""


type Item = Track | Episode | UnavailableItem | MusicVideo


@dataclass(frozen=True)
class UnreadableListing:
    """An entry in the list of the DJ's playlists that came in a shape the music library couldn't read.

    It's listed in place of the playlist, so one bad entry doesn't hide the rest.
    """

    position: int
    """Its place in the provider's list, counted from 1."""
    name: str | None
    """The playlist's name, when the provider sent one."""
    reason: str
    """What was wrong with it."""


class SourceError(Exception):
    """The music library can't be read, for example because Spotify refused the request."""


class UnreadablePlaylist(SourceError):
    """One playlist can't be read, though the rest of the music library can: it's gone, or it came in a wrong shape."""


class MusicLibrary(Protocol):
    @property
    def provider(self) -> str:
        """The provider's name, under which SetLedger keeps the provider's IDs for playlists, recordings and artists."""
        ...

    def playlists(self) -> list[Playlist | UnreadableListing]:
        """The playlists in the DJ's library, those they own and those they only follow, in the provider's order.

        An entry that can't be read is listed as unreadable, unless it's known to be someone else's: then it's left out.
        """
        ...

    def items(self, playlist: str) -> list[Item]:
        """Every item in the playlist with that ID, in playlist order, so each keeps its position."""
        ...
