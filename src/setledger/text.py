"""Text from outside, such as playlist names and titles, shown to the DJ on one line."""

import unicodedata

from setledger.domain import Recording


def one_line(text: str) -> str:
    """The text with control characters, such as line breaks and escapes, and line or paragraph separators as spaces."""
    return "".join(" " if unicodedata.category(character) in {"Cc", "Zl", "Zp"} else character for character in text)


def recording_text(recording: Recording) -> str:
    """A recording as the DJ reads it, on one line: its named artists and its title."""
    artists = ", ".join(one_line(artist.name) for artist in recording.artists if artist.name is not None)
    return f"{artists} — {one_line(recording.title)}" if artists else one_line(recording.title)
