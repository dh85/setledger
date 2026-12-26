"""Print a Spotify playlist as a track list of now-playing lines."""

import argparse
from collections.abc import Sequence

from spotify_playlist.playlist_source import InvalidPlaylist, PlaylistSource, SourceError, Track
from spotify_playlist.spotify import connect

__all__ = ["InvalidPlaylist", "PlaylistSource", "SourceError", "Track", "main"]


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
        tracks = (source or connect()).tracks(arguments.playlist)
    except InvalidPlaylist as error:
        parser.error(str(error))
    except SourceError as error:
        parser.exit(1, f"{parser.prog}: error: {error}\n")
    for track in tracks:
        print(now_playing_line(track))
