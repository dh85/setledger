"""Print a Spotify playlist as a track list of now-playing lines."""

import argparse
from collections.abc import Sequence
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


def now_playing_line(track: Track) -> str:
    shown = f"{', '.join(track.artists)} — {track.title}" if track.artists else track.title
    return (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        f"<color=#D47FAA><noparse>{shown}</noparse></color>"
    )


def main(argv: Sequence[str] | None = None, source: PlaylistSource | None = None) -> None:
    parser = argparse.ArgumentParser(prog="spotify-playlist")
    parser.add_argument("playlist")
    arguments = parser.parse_args(argv)
    try:
        if source is None:
            from spotify_playlist.spotify import connect

            source = connect()
        tracks = source.tracks(arguments.playlist)
    except InvalidPlaylist as error:
        parser.error(str(error))
    except SourceError as error:
        parser.exit(1, f"{parser.prog}: error: {error}\n")
    for track in tracks:
        print(now_playing_line(track))
