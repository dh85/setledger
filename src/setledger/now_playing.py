"""The now-playing line for a track, as TextMeshPro rich text."""

from setledger.music_library import Track
from setledger.text import one_line


def _as_text(text: str) -> str:
    """Text TextMeshPro can only show, on one line.

    A zero-width space after each "<" stops it closing <noparse> or starting a tag.
    """
    return one_line(text).replace("<", "<\u200b")


def now_playing_line(track: Track) -> str:
    artists = [artist.name for artist in track.artists if artist.name]
    shown = f"{', '.join(artists)} — {track.title}" if artists else track.title
    shown = _as_text(shown)
    return (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        f"<color=#D47FAA><noparse>{shown}</noparse></color>"
    )
