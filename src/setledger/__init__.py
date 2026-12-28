"""SetLedger, a DJ's archive of sets: it imports set playlists into the archive, and prints a playlist's track list."""

import argparse
import sys
import unicodedata
from collections.abc import Sequence
from datetime import date
from typing import NoReturn

from setledger.music_library import InvalidPlaylist, MusicLibrary, SourceError, Track
from setledger.operations import ConfirmVenueNames, ImportSummary, Reading, ReplaceUnavailable, import_from_history
from setledger.spotify import connect
from setledger.storage import StorageError, open_archive

__all__ = ["main", "spotify_playlist"]


def _one_line(text: str) -> str:
    """The text with control characters, such as line breaks and escapes, and line or paragraph separators as spaces."""
    return "".join(" " if unicodedata.category(character) in {"Cc", "Zl", "Zp"} else character for character in text)


def _as_text(text: str) -> str:
    """Text TextMeshPro can only show, on one line.

    A zero-width space after each "<" stops it closing <noparse> or starting a tag.
    """
    return _one_line(text).replace("<", "<\u200b")


def now_playing_line(track: Track) -> str:
    artists = [artist.name for artist in track.artists if artist.name]
    shown = f"{', '.join(artists)} — {track.title}" if artists else track.title
    shown = _as_text(shown)
    return (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        f"<color=#D47FAA><noparse>{shown}</noparse></color>"
    )


class _NoAnswer(Exception):
    """The terminal closed before the DJ answered a question."""


class _TerminalAsker:
    """Asks the import's questions as prompts in the terminal."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        return frozenset(
            name for name in question.names if _yes(f'Is "{_one_line(name)}" a standard venue name? [y/n] ')
        )

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        *before, last = [str(position) for position in question.positions]
        if before:
            items, are, them = f"items {', '.join(before)} and {last}", "aren't", "them"
        else:
            items, are, them = f"item {last}", "isn't", "it"
        return _yes(
            f'"{_one_line(question.name)}": {items} {are} available on Spotify. '
            f"Will you replace {them} before the next import? [y/n] "
        )


def _yes(prompt: str) -> bool:
    """The DJ's yes or no, asking again until it's one of them."""
    while True:
        try:
            answer = input(prompt).strip().lower()
        # Nothing is stored until every question is answered. Ctrl-C goes on up, to stop the import as it would anywhere.
        except EOFError:
            raise _NoAnswer from None
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False


def _sets(count: int, kind: str) -> str:
    return f"{count} {kind} set{'' if count == 1 else 's'}"


def _playlists(count: int) -> str:
    return f"{count} set playlist{'' if count == 1 else 's'}"


def _summary(summary: ImportSummary) -> list[str]:
    lines = [f"Imported {_sets(summary.performed, 'performed')} and {_sets(summary.planned, 'planned')}."]
    if summary.already_archived:
        lines.append(f"{_playlists(summary.already_archived)} already in the archive.")
    if summary.unconfirmed_venue:
        lines.append(f"Left out {_playlists(len(summary.unconfirmed_venue))} at a venue name you didn't confirm:")
        lines.extend(f'  "{_one_line(name)}"' for name in summary.unconfirmed_venue)
    if summary.changed_since_import:
        lines.append(
            f"Changed since their import: {_playlists(summary.changed_since_import)} in the archive, "
            "kept as imported until syncing picks the changes up."
        )
    if summary.unreadable:
        lines.append(f"Left out {_playlists(len(summary.unreadable))} that couldn't be read, to try again next time:")
        lines.extend(f'  "{_one_line(found.name)}": {_one_line(found.reason)}' for found in summary.unreadable)
    if summary.recorded_unavailable:
        lines.append(
            f"Imported {_playlists(len(summary.recorded_unavailable))} with items recorded as not available on Spotify:"
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.recorded_unavailable)
    if summary.to_replace:
        lines.append(
            f"Left out {_playlists(len(summary.to_replace))} for you to replace "
            f"{'its' if len(summary.to_replace) == 1 else 'their'} unavailable items, to import next time:"
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.to_replace)
    if summary.unreadable_listings:
        count = len(summary.unreadable_listings)
        lines.append(
            f"Skipped {count} playlist{'' if count == 1 else 's'} Spotify sent in an unexpected shape, "
            "so any set playlist among them wasn't imported:"
        )
        lines.extend(
            f"  playlist {entry.position}{'' if entry.name is None else f', "{_one_line(entry.name)}"'}: "
            f"{_one_line(entry.reason)}"
            for entry in summary.unreadable_listings
        )
    if summary.duplicates:
        lines.append(
            f"Left out {_playlists(len(summary.duplicates))} naming the same set as another: "
            "rename or delete all but one to import it."
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.duplicates)
    if summary.set_already_archived:
        lines.append(
            f"Left out {_playlists(len(summary.set_already_archived))} naming a set already archived from another "
            "playlist: rename or delete it in Spotify."
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.set_already_archived)
    return lines


def main(argv: Sequence[str] | None = None, library: MusicLibrary | None = None) -> None:
    """The `setledger` command."""
    parser = argparse.ArgumentParser(prog="setledger")
    commands = parser.add_subparsers(dest="command", required=True)
    now_playing = commands.add_parser(
        "now-playing", help="print a Spotify playlist as a track list of now-playing lines"
    )
    now_playing.add_argument("playlist")
    commands.add_parser("import", help="import your set playlists into the archive")
    arguments = parser.parse_args(argv)
    if arguments.command == "import":
        _import(commands.choices["import"], library)
        return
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


def _import(command: argparse.ArgumentParser, library: MusicLibrary | None) -> None:
    """`setledger import`: the archive is opened, and so migrated, before anything is read from the provider."""
    reading: list[Reading] = []

    def report(now: Reading) -> None:
        reading[:] = [now]
        print(f'Reading set playlist {now.number} of {now.total}: "{_one_line(now.name)}"', file=sys.stderr)

    try:
        with open_archive() as archive:
            summary = import_from_history(archive, library or connect(), _TerminalAsker(), date.today(), report)
    except (SourceError, StorageError) as error:
        _stop(command, 1, str(error), reading)
    except _NoAnswer:
        _stop(command, 1, "no answer", reading, before_reading="no answer, so nothing was imported")
    except KeyboardInterrupt:
        # 130, as for any command a shell sees stopped by Ctrl-C (128 plus SIGINT's 2).
        _stop(
            command,
            130,
            "stopped before the import finished",
            reading,
            before_reading="stopped before the import finished: any sets already imported are kept",
        )
    for line in _summary(summary):
        print(line)


def _stop(
    command: argparse.ArgumentParser,
    status: int,
    reason: str,
    reading: list[Reading],
    before_reading: str | None = None,
) -> NoReturn:
    """Exit with the reason the import stopped. Once it's reading set playlists, say what it did and where it stopped."""
    if not reading:
        command.exit(status, f"{command.prog}: error: {before_reading or reason}\n")
    [at] = reading
    for line in _summary(at.so_far):
        print(line)
    command.exit(
        status,
        f"{command.prog}: error: {reason}\n"
        f'Stopped at set playlist {at.number} of {at.total}, "{_one_line(at.name)}": the sets imported before it '
        "are kept, and the next import picks up the rest.\n",
    )


def spotify_playlist(argv: Sequence[str] | None = None, library: MusicLibrary | None = None) -> None:
    """The deprecated `spotify-playlist` command: `setledger now-playing` under its old name."""
    print("spotify-playlist is deprecated: use setledger now-playing instead", file=sys.stderr)
    main(["now-playing", *(sys.argv[1:] if argv is None else argv)], library=library)
