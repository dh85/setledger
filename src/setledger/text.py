"""Text from outside, such as playlist names and titles, shown to the DJ on one line, and positions in a playlist."""

import unicodedata
from collections.abc import Sequence

from setledger.domain import Recording


def one_line(text: str) -> str:
    """The text with control characters, such as line breaks and escapes, and line or paragraph separators as spaces."""
    return "".join(" " if unicodedata.category(character) in {"Cc", "Zl", "Zp"} else character for character in text)


def recording_text(recording: Recording) -> str:
    """A recording as the DJ reads it, on one line: its named artists and its title."""
    artists = ", ".join(one_line(artist.name) for artist in recording.artists if artist.name is not None)
    return f"{artists} — {one_line(recording.title)}" if artists else one_line(recording.title)


def items_text(positions: Sequence[int]) -> str:
    """Items' positions as the DJ reads them: "item 2", or "items 1, 3 and 5"."""
    *before, last = [str(position) for position in positions]
    return f"items {', '.join(before)} and {last}" if before else f"item {last}"
