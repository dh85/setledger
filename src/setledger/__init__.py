"""SetLedger, a DJ's archive of sets: it imports set playlists into the archive, answers questions about it in the DJ's
own Claude, and prints a playlist's track list.
"""

import argparse
import re
import sys
import unicodedata
from collections.abc import Sequence
from datetime import date, datetime
from typing import NoReturn

from setledger.domain import NotASet, Recording, SetName, written_set_date
from setledger.music_library import InvalidPlaylist, MusicLibrary, SourceError, Track
from setledger.operations import (
    AskingNearMisses,
    ConfirmThemes,
    ConfirmVenueNames,
    DuplicateSet,
    ImportSummary,
    KeepEpisode,
    NearMisses,
    OddName,
    Reading,
    ReplaceUnavailable,
    SongTwice,
    ThemeSpelling,
    VenueSpelling,
    import_from_history,
    recordings_of_its_song,
    ungroup,
)
from setledger.spotify import connect
from setledger.storage import RecordingNotFound, StorageError, open_archive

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


_YES_NO_LATER: dict[str, bool | None] = {"y": True, "yes": True, "n": False, "no": False, "l": None, "later": None}
"""The answers to a yes or no question that can be left for later: None is later."""


class _TerminalAsker:
    """Asks the import's questions as prompts in the terminal."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        return frozenset(
            name for name in question.names if _yes(f'Is "{_one_line(name)}" a standard venue name? [y/n] ')
        )

    def confirm_themes(self, question: ConfirmThemes) -> frozenset[str]:
        return frozenset(theme for theme in question.themes if _yes(f'Is "{_one_line(theme)}" a theme? [y/n] '))

    def resolve_odd_name(self, question: OddName) -> SetName | NotASet | None:
        prompt = (
            f"\"{_one_line(question.name)}\" looks like a set playlist's, but doesn't fit "
            '"<venue> <YYYY.MM.DD> (<theme>)". Is it a set? [y/n/later] '
        )
        # Shown back before it's kept, since the answer is remembered: a mistyped set date would stay. Not confirming
        # it asks again from the start, so the DJ can still say it isn't a set, or leave it for later.
        while True:
            is_set = _choice(prompt, _YES_NO_LATER)
            if is_set is None:
                return None
            if not is_set:
                return NotASet()
            answer = SetName(venue=_venue(), set_date=_set_date(), theme=_theme())
            if _yes(f'  Import it as "{_one_line(answer.playlist_name())}"? [y/n] '):
                return answer

    def resolve_venue_spelling(self, question: VenueSpelling) -> str | None:
        print(f'Is "{_one_line(question.name)}" another spelling of one of these venues?')
        chosen = _numbered([_one_line(venue) for venue in question.venues])
        return None if chosen is None else question.venues[chosen]

    def resolve_theme_spelling(self, question: ThemeSpelling) -> str | None:
        print(f'Is "{_one_line(question.theme)}" another spelling of one of these themes?')
        chosen = _numbered([_one_line(theme) for theme in question.themes])
        return None if chosen is None else question.themes[chosen]

    def resolve_duplicate_set(self, question: DuplicateSet) -> int | None:
        written = written_set_date(question.set_date)
        print(f"These set playlists all name the set at {_one_line(question.venue)} on {written}. Which is the set?")
        # Two playlists with one name are told apart by their IDs, which the DJ can see in a playlist's share link.
        repeated = {name for name in question.names if question.names.count(name) > 1}
        return _numbered(
            [
                f'"{_one_line(name)}"' + (f" (Spotify ID {_one_line(question.ids[at])})" if name in repeated else "")
                for at, name in enumerate(question.names)
            ]
        )

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        are, them = ("aren't", "them") if len(question.positions) > 1 else ("isn't", "it")
        return _yes(
            f'"{_one_line(question.name)}": {_items(question.positions)} {are} available on Spotify. '
            f"Will you replace {them} before the next import? [y/n] "
        )

    def keep_episode(self, question: KeepEpisode) -> bool:
        episode = "an episode with no title" if question.title is None else f'the episode "{_one_line(question.title)}"'
        return _yes(
            f'"{_one_line(question.name)}": item {question.position} is {episode}. Is it part of the set? [y/n] '
        )

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        artists = ", ".join(_one_line(artist) for artist in question.artists)
        song = f"{artists} — {_one_line(question.title)}" if artists else _one_line(question.title)
        items = _items(question.positions)
        played = _choice(
            f'"{_one_line(question.name)}" holds "{song}" at {items}. Was it played each time? [y/n/later] ',
            _YES_NO_LATER,
        )
        if played is None:
            return None
        if played:
            return frozenset()
        while True:
            written = _answer("  Which weren't played? Their numbers: ").replace(",", " ").split()
            numbers = frozenset(int(number) for number in written if number.isdecimal())
            if len(numbers) < len(written) or not numbers or not numbers <= set(question.positions):
                print(f"  Only {items} hold it.")
            elif numbers == set(question.positions):
                print(f"  Keep at least one of {items}.")
            else:
                return numbers

    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        print("Are these recordings one song? Answer y if they are, n if they're different songs, or later.")
        return tuple(
            _choice(f'  "{_recording(pair.first)}" and "{_recording(pair.second)}"? [y/n/later] ', _YES_NO_LATER)
            for pair in question.pairs
        )


def _recording(recording: Recording) -> str:
    """A recording as the DJ reads it, on one line: its named artists and its title."""
    artists = ", ".join(_one_line(artist.name) for artist in recording.artists if artist.name is not None)
    return f"{artists} — {_one_line(recording.title)}" if artists else _one_line(recording.title)


def _items(positions: tuple[int, ...]) -> str:
    """Items' positions as the DJ reads them: "item 2", or "items 1, 3 and 5"."""
    *before, last = [str(position) for position in positions]
    return f"items {', '.join(before)} and {last}" if before else f"item {last}"


def _numbered(choices: list[str]) -> int | None:
    """Where the DJ's choice comes in the choices, numbered for them from 1, or None to decide later."""
    for number, choice in enumerate(choices, start=1):
        print(f"  {number}. {choice}")
    numbers: dict[str, int | None] = {str(number): number - 1 for number in range(1, len(choices) + 1)}
    return _choice("Its number, or later: ", numbers | {"l": None, "later": None})


def _yes(prompt: str) -> bool:
    """The DJ's yes or no, asking again until it's one of them."""
    return _choice(prompt, {"y": True, "yes": True, "n": False, "no": False})


def _choice[T](prompt: str, choices: dict[str, T]) -> T:
    """What the DJ's answer stands for, asking again until it's one of the choices."""
    while True:
        answer = _answer(prompt).lower()
        if answer in choices:
            return choices[answer]


def _answer(prompt: str) -> str:
    """The DJ's answer, without spaces at either end."""
    try:
        return input(prompt).strip()
    # Nothing is stored until every question is answered. Ctrl-C goes on up, to stop the import as it would anywhere.
    except EOFError:
        raise _NoAnswer from None


def _venue() -> str:
    while not (venue := _answer("  Venue: ")):
        pass
    return venue


_WRITTEN_DATE = re.compile(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}")


def _set_date() -> date:
    while True:
        written = _answer("  Set date (YYYY.MM.DD): ")
        if _WRITTEN_DATE.fullmatch(written):
            try:
                return datetime.strptime(written, "%Y.%m.%d").date()
            except ValueError:
                pass
        print(f'  "{_one_line(written)}" isn\'t a date written YYYY.MM.DD.')


def _theme() -> str | None:
    while True:
        theme = _answer("  Theme (leave empty for none): ")
        if "(" not in theme and ")" not in theme:
            return theme or None
        print("  A theme can't hold brackets.")


def _sets(count: int, kind: str) -> str:
    return f"{count} {kind} set{'' if count == 1 else 's'}"


def _playlists(count: int) -> str:
    return f"{count} set playlist{'' if count == 1 else 's'}"


def _counted(count: int, what: str) -> str:
    return f"{count} playlist{'' if count == 1 else 's'} {what}"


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
    if summary.with_unknown_tracks:
        lines.append(
            f"Imported {_playlists(len(summary.with_unknown_tracks))} with unknown tracks for items not available on Spotify:"
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.with_unknown_tracks)
    if summary.to_replace:
        lines.append(
            f"Left out {_playlists(len(summary.to_replace))} for you to replace "
            f"{'its' if len(summary.to_replace) == 1 else 'their'} unavailable items, to import next time:"
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.to_replace)
    if summary.left_out_as_mistakes:
        lines.append(
            f"Imported {_playlists(len(summary.left_out_as_mistakes))} without the items you said were mistakes, "
            "to take out in Spotify too:"
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.left_out_as_mistakes)
    if summary.songs_twice_for_later:
        lines.append(
            f"Left out {_playlists(len(summary.songs_twice_for_later))} holding a song twice, "
            "to resolve at the next import:"
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.songs_twice_for_later)
    if summary.lead_artists_twice:
        lines.append("Warning: a lead artist more than once in a performed set, perhaps for a request:")
        lines.extend(
            f'  "{_one_line(found.name)}": '
            + ("an artist with no name" if found.artist is None else _one_line(found.artist))
            for found in summary.lead_artists_twice
        )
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
            f"Left out {_playlists(len(summary.duplicates))} naming the same set as another, "
            "for you to choose between at the next import:"
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.duplicates)
    if summary.not_chosen:
        one = len(summary.not_chosen) == 1
        lines.append(
            f"Left out {_playlists(len(summary.not_chosen))} you didn't choose for {'its' if one else 'their'} set: "
            f"rename or delete {'it' if one else 'them'} in Spotify."
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.not_chosen)
    if summary.set_already_archived:
        lines.append(
            f"Left out {_playlists(len(summary.set_already_archived))} naming a set already archived from another "
            "playlist: rename or delete it in Spotify."
        )
        lines.extend(f'  "{_one_line(name)}"' for name in summary.set_already_archived)
    if summary.unconfirmed_theme:
        lines.append(f"Left out {_playlists(len(summary.unconfirmed_theme))} with a theme you didn't confirm:")
        lines.extend(f'  "{_one_line(name)}"' for name in summary.unconfirmed_theme)
    if summary.odd_names_for_later:
        count = len(summary.odd_names_for_later)
        lines.append(f"Left out {_counted(count, 'with an odd name')}, to resolve at the next import:")
        lines.extend(f'  "{_one_line(name)}"' for name in summary.odd_names_for_later)
    if summary.corrected:
        lines.append(
            f"Imported {_playlists(len(summary.corrected))} under a corrected name, "
            "to be renamed in Spotify once SetLedger can change playlists:"
        )
        lines.extend(f'  "{_one_line(found.name)}" as "{_one_line(found.corrected)}"' for found in summary.corrected)
    if summary.grouped:
        one = len(summary.grouped) == 1
        lines.append(
            f"Grouped {len(summary.grouped)} recording{'' if one else 's'} into {'a song' if one else 'songs'} "
            "automatically. To undo a grouping, run its command:"
        )
        lines.extend(
            f'  "{_recording(found.recording)}" with "{_recording(found.with_recording)}": '
            f"setledger ungroup {found.recording.id}"
            for found in summary.grouped
        )
    if summary.near_misses_for_later:
        count = summary.near_misses_for_later
        lines.append(f"Left {count} near-miss{'' if count == 1 else 'es'} for later, to answer at the next import.")
    if summary.overruled:
        count = len(summary.overruled)
        lines.append(
            f"Kept {count} near-miss{'' if count == 1 else 'es'} as two songs, though you said "
            f"{'it was' if count == 1 else 'they were'} one, as your other answers keep them apart:"
        )
        lines.extend(f'  "{_recording(pair.first)}" and "{_recording(pair.second)}"' for pair in summary.overruled)
    skipped = [
        (count, what)
        for count, what in [
            (summary.undated, "with no date"),
            (summary.not_a_set, "you marked as not a set"),
            (summary.not_owned, "you don't own"),
        ]
        if count
    ]
    if skipped:
        # Only the first says what's counted: "1 playlist with no date and 2 you don't own".
        (count, what), *rest = skipped
        *before, last = [_counted(count, what), *(f"{count} {what}" for count, what in rest)]
        lines.append(f"Skipped {', '.join(before)}{' and ' if before else ''}{last}.")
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
    ungrouping = commands.add_parser("ungroup", help="undo a grouping, making a recording its own song")
    ungrouping.add_argument("recording", type=int, help="the recording's number, as the import's summary gives it")
    commands.add_parser("mcp", help="run the MCP server, for Claude Desktop or Claude Code to start")
    arguments = parser.parse_args(argv)
    if arguments.command == "import":
        _import(commands.choices["import"], library)
        return
    if arguments.command == "ungroup":
        _ungroup(ungrouping, arguments.recording)
        return
    if arguments.command == "mcp":
        # Imported only here: the MCP SDK takes as long to import as all the rest, which every other command would wait for.
        from setledger.mcp_server import make_server

        try:
            make_server().run()
        except KeyboardInterrupt:
            commands.choices["mcp"].exit(130)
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


def _ungroup(command: argparse.ArgumentParser, recording: int) -> None:
    """`setledger ungroup <recording>`: only a backup undoes it, so the DJ sees what it changes and confirms it first."""
    try:
        with open_archive() as archive:
            found, others = recordings_of_its_song(archive, recording)
            if not others:
                print(f'"{_recording(found)}" is its own song already.')
                return
            print(f'"{_recording(found)}" is grouped with:')
            for other in others:
                print(f'  "{_recording(other)}"')
            prompt = (
                "Make it its own song? It won't be grouped with that song again. The archive is backed up first. [y/n] "
            )
            if not _choice(prompt, {"y": True, "n": False}):
                print(f'"{_recording(found)}" is still grouped.')
                return
            ungroup(archive, recording)
    except (StorageError, RecordingNotFound) as error:
        command.exit(1, f"{command.prog}: error: {error.args[0]}\n")
    except _NoAnswer:
        command.exit(1, f"{command.prog}: error: no answer, so nothing changed\n")
    except KeyboardInterrupt:
        command.exit(130, f"{command.prog}: error: stopped, so nothing changed\n")
    print(f'"{_recording(found)}" is its own song now, and won\'t be grouped with that song again.')


def _import(command: argparse.ArgumentParser, library: MusicLibrary | None) -> None:
    """`setledger import`: the archive is opened, and so migrated, before anything is read from the provider."""
    reading: list[Reading | AskingNearMisses] = []

    def report(now: Reading | AskingNearMisses) -> None:
        reading[:] = [now]
        if isinstance(now, Reading):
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
    reading: list[Reading | AskingNearMisses],
    before_reading: str | None = None,
) -> NoReturn:
    """Exit with the reason the import stopped. Once it's reading set playlists, say what it did and where it stopped."""
    if not reading:
        command.exit(status, f"{command.prog}: error: {before_reading or reason}\n")
    [at] = reading
    for line in _summary(at.so_far):
        print(line)
    if isinstance(at, AskingNearMisses):
        command.exit(
            status,
            f"{command.prog}: error: {reason}\n"
            "Stopped at a near-miss: every set playlist is read, and the next import asks about the near-misses left.\n",
        )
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
