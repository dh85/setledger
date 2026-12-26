"""The playlist source interface: what the command line needs from wherever playlists come from."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Track:
    artists: tuple[str, ...]
    title: str


class InvalidPlaylist(Exception):
    """The playlist argument isn't a playlist URL, URI or ID."""


class SourceError(Exception):
    """The playlist can't be read, for example because Spotify refused the request."""


class PlaylistSource(Protocol):
    def tracks(self, playlist: str) -> list[Track]:
        """The playlist's tracks, in playlist order, leaving out episodes and unavailable items."""
        ...
