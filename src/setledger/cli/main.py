"""The `setledger` command, and the deprecated `spotify-playlist`."""

import argparse
import sys
from collections.abc import Sequence
from datetime import date, datetime
from typing import NoReturn

from setledger.cli.questions import NoAnswer, TerminalAsker, choice
from setledger.cli.reporting import reading_line, stopped_at, summary_lines
from setledger.music_library import MusicLibrary, MusicVideo, Playlist, SourceError, Track, UnreadableListing
from setledger.now_playing import now_playing_line
from setledger.operations import (
    AskingNearMisses,
    Reading,
    backups,
    import_from_history,
    recordings_of_its_song,
    restore,
    ungroup,
)
from setledger.spotify import connect
from setledger.storage import RecordingNotFound, StorageError, open_archive
from setledger.text import items_text, one_line, recording_text


def main(argv: Sequence[str] | None = None, library: MusicLibrary | None = None) -> None:
    """The `setledger` command."""
    parser = argparse.ArgumentParser(prog="setledger")
    commands = parser.add_subparsers(dest="command", required=True)
    now_playing = commands.add_parser("now-playing", help="print a playlist as a track list of now-playing lines")
    now_playing.add_argument("playlist", help="the playlist's name, exactly as it is in your library")
    commands.add_parser("import", help="import your set playlists into the archive")
    ungrouping = commands.add_parser("ungroup", help="undo a grouping, making a recording its own song")
    ungrouping.add_argument("recording", type=int, help="the recording's number, as the import's summary gives it")
    restoring = commands.add_parser("restore", help="put back a backup of the archive")
    commands.add_parser("mcp", help="run the MCP server, for Claude Desktop or Claude Code to start")
    arguments = parser.parse_args(argv)
    if arguments.command == "import":
        _import(commands.choices["import"], library)
        return
    if arguments.command == "ungroup":
        _ungroup(ungrouping, arguments.recording)
        return
    if arguments.command == "restore":
        _restore(restoring)
        return
    if arguments.command == "mcp":
        # Imported only here: the MCP SDK takes as long to import as all the rest, which every other command would wait for.
        from setledger.mcp_server import make_server

        try:
            make_server().run()
        except KeyboardInterrupt:
            commands.choices["mcp"].exit(130)
        return
    _now_playing(now_playing, arguments.playlist, library)


class _CannotChoosePlaylist(Exception):
    """A name doesn't say which playlist to read: none has it, more than one does, or the one that does is unreadable."""


def _playlist_named(name: str, listed: list[Playlist | UnreadableListing]) -> Playlist:
    """The one playlist with exactly that name."""
    # A playlist can be listed twice, when the list changes while it's read, so each ID counts once. An unreadable one
    # counts too, as it may be the one the DJ means.
    readable = {found.id: found for found in listed if isinstance(found, Playlist) and found.name == name}
    unreadable = [found for found in listed if isinstance(found, UnreadableListing) and found.name == name]
    named = [*readable.values(), *unreadable]
    shown = one_line(name)
    match named:
        case [Playlist() as playlist]:
            return playlist
        case [UnreadableListing(reason=reason)]:
            raise _CannotChoosePlaylist(f'the playlist named "{shown}" came in an unexpected shape: {one_line(reason)}')
        case []:
            # An unreadable one with no name may be the one the DJ means.
            unnamed = sum(isinstance(found, UnreadableListing) and found.name is None for found in listed)
            names = "the name of 1 playlist" if unnamed == 1 else f"the names of {unnamed} playlists"
            but = f", but {names} couldn't be read" if unnamed else ""
            raise _CannotChoosePlaylist(f'no playlist in your library is named "{shown}"{but}')
        case _:
            raise _CannotChoosePlaylist(f'{len(named)} playlists in your library are named "{shown}", so none was read')


def _now_playing(command: argparse.ArgumentParser, name: str, library: MusicLibrary | None) -> None:
    """`setledger now-playing <playlist>`: the track list goes to stdout, and any error or note to stderr, to keep it clean."""
    try:
        library = library or connect()
        items = library.items(_playlist_named(name, library.playlists()).id)
    except (SourceError, _CannotChoosePlaylist) as error:
        command.exit(1, f"{command.prog}: error: {error}\n")
    # The track list leaves out episodes, unavailable items and music videos.
    for item in items:
        if isinstance(item, Track):
            print(now_playing_line(item))
    # Only a music video is noted, as the DJ can swap in the song.
    if videos := [position for position, item in enumerate(items, start=1) if isinstance(item, MusicVideo)]:
        what = "a music video" if len(videos) == 1 else f"{len(videos)} music videos"
        print(f"{command.prog}: note: left out {what}, {items_text(videos)}", file=sys.stderr)


def _ungroup(command: argparse.ArgumentParser, recording: int) -> None:
    """`setledger ungroup <recording>`: only a backup undoes it, so the DJ sees what it changes and confirms it first."""
    try:
        with open_archive() as archive:
            found, others = recordings_of_its_song(archive, recording)
            if not others:
                print(f'"{recording_text(found)}" is its own song already.')
                return
            print(f'"{recording_text(found)}" is grouped with:')
            for other in others:
                print(f'  "{recording_text(other)}"')
            prompt = (
                "Make it its own song? It won't be grouped with that song again. The archive is backed up first. [y/n] "
            )
            if not choice(prompt, {"y": True, "n": False}):
                print(f'"{recording_text(found)}" is still grouped.')
                return
            ungroup(archive, recording)
    except (StorageError, RecordingNotFound) as error:
        command.exit(1, f"{command.prog}: error: {error.args[0]}\n")
    except NoAnswer:
        command.exit(1, f"{command.prog}: error: no answer, so nothing changed\n")
    except KeyboardInterrupt:
        command.exit(130, f"{command.prog}: error: stopped, so nothing changed\n")
    print(f'"{recording_text(found)}" is its own song now, and won\'t be grouped with that song again.')


def _restore(command: argparse.ArgumentParser) -> None:
    """`setledger restore`: it undoes everything since the backup chosen, so the DJ confirms it first."""
    try:
        with open_archive() as archive:
            found = backups(archive)
            if not found:
                print("The archive has no backups to restore.")
                return
            print("Backups of the archive, by when each was made:")
            for number, backup in enumerate(found, start=1):
                # With its file's name, which says when in UTC, not on the DJ's own clock.
                print(f"  {number}. {_written_time(backup.made)} ({backup.path.name})")
            chosen = choice(
                "Which one do you want to restore? Its number: ",
                {str(number): backup for number, backup in enumerate(found, start=1)},
            )
            made = _written_time(chosen.made)
            prompt = (
                f"Restore the backup made at {made}? Everything since then is undone. "
                "The archive is backed up first. [y/n] "
            )
            if not choice(prompt, {"y": True, "n": False}):
                print("Nothing was restored, so the archive is unchanged.")
                return
            restore(archive, chosen)
    except StorageError as error:
        command.exit(1, f"{command.prog}: error: {error}\n")
    except NoAnswer:
        command.exit(1, f"{command.prog}: error: no answer, so nothing changed\n")
    except KeyboardInterrupt:
        command.exit(130, f"{command.prog}: error: stopped, so nothing changed\n")
    print(
        f"Restored the backup made at {made}. The archive as it was before is now the newest backup. "
        "The next import picks up any later sets again."
    )


def _written_time(made: datetime) -> str:
    """A time on the DJ's own clock."""
    return f"{made.astimezone():%Y.%m.%d %H:%M:%S}"


def _import(command: argparse.ArgumentParser, library: MusicLibrary | None) -> None:
    """`setledger import`: the archive is opened, and so migrated, before anything is read from the provider."""
    reading: list[Reading | AskingNearMisses] = []

    def report(now: Reading | AskingNearMisses) -> None:
        reading[:] = [now]
        if isinstance(now, Reading):
            print(reading_line(now), file=sys.stderr)

    try:
        with open_archive() as archive:
            summary = import_from_history(archive, library or connect(), TerminalAsker(), date.today(), report)
    except (SourceError, StorageError) as error:
        _stop(command, 1, str(error), reading)
    except NoAnswer:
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
    for line in summary_lines(summary):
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
    for line in summary_lines(at.so_far):
        print(line)
    command.exit(status, f"{command.prog}: error: {reason}\n{stopped_at(at)}\n")


def spotify_playlist(argv: Sequence[str] | None = None, library: MusicLibrary | None = None) -> None:
    """The deprecated `spotify-playlist` command: `setledger now-playing` under its old name."""
    print("spotify-playlist is deprecated: use setledger now-playing instead", file=sys.stderr)
    main(["now-playing", *(sys.argv[1:] if argv is None else argv)], library=library)
