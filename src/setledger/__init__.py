"""SetLedger, a DJ's archive of sets. For now it prints a Spotify playlist as a track list of now-playing lines."""

import argparse
import sys
import unicodedata
from collections.abc import Sequence

from setledger.music_library import InvalidPlaylist, MusicLibrary, SourceError, Track
from setledger.spotify import connect

__all__ = ["main", "spotify_playlist"]


def _as_text(text: str) -> str:
    """Text TextMeshPro can only show, on one line.

    Control characters and line or paragraph separators become spaces. A zero-width space after each "<" stops it
    closing <noparse> or starting a tag.
    """
    one_line = "".join(
        " " if unicodedata.category(character) in {"Cc", "Zl", "Zp"} else character for character in text
    )
    return one_line.replace("<", "<\u200b")


def now_playing_line(track: Track) -> str:
    artists = [artist.name for artist in track.artists if artist.name]
    shown = f"{', '.join(artists)} — {track.title}" if artists else track.title
    shown = _as_text(shown)
    return (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        f"<color=#D47FAA><noparse>{shown}</noparse></color>"
    )


def main(argv: Sequence[str] | None = None, library: MusicLibrary | None = None) -> None:
    """The `setledger` command."""
    parser = argparse.ArgumentParser(prog="setledger")
    commands = parser.add_subparsers(dest="command", required=True)
    now_playing = commands.add_parser(
        "now-playing", help="print a Spotify playlist as a track list of now-playing lines"
    )
    now_playing.add_argument("playlist")
    arguments = parser.parse_args(argv)
    try:
        items = (library or connect()).items(arguments.playlist)
    except InvalidPlaylist as error:
        now_playing.error(str(error))
    except SourceError as error:
        now_playing.exit(1, f"{now_playing.prog}: error: {error}\n")
    # The track list leaves out episodes and unavailable items.
    for item in items:
        if isinstance(item, Track):
            print(now_playing_line(item))


def spotify_playlist(argv: Sequence[str] | None = None, library: MusicLibrary | None = None) -> None:
    """The deprecated `spotify-playlist` command: `setledger now-playing` under its old name."""
    print("spotify-playlist is deprecated: use setledger now-playing instead", file=sys.stderr)
    main(["now-playing", *(sys.argv[1:] if argv is None else argv)], library=library)
