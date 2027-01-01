"""The command line as a whole, and the exact wording that has no file of its own: now-playing, logging in, help and
the refusals Claude reads."""

import contextlib
import sqlite3
from datetime import date
from importlib.metadata import entry_points
from pathlib import Path

import pytest
import responses
from support import (
    DJ,
    ERROR_SCENARIOS,
    ErrorScenario,
    FakeMusicLibrary,
    SpotifyLogin,
    archive_from_before_songs,
    made_up_track,
    needs_posix_modes,
    set_playlist,
)

from setledger.cli.main import main, spotify_playlist
from setledger.music_library import MusicVideo
from setledger.operations import (
    DateRangeReversed,
    SetNotFound,
    ThemeNotFound,
    VenueNotFound,
    import_from_history,
    sets,
    show_set,
)
from setledger.storage import default_path, open_archive


def test_now_playing_line_for_a_track(capsys: pytest.CaptureFixture[str]) -> None:
    library = FakeMusicLibrary({"party": [made_up_track("One More Time", "Daft Punk")]})

    main(["now-playing", "party"], library=library)

    assert capsys.readouterr().out == (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        "<color=#D47FAA><noparse>Daft Punk — One More Time</noparse></color>\n"
    )


def test_now_playing_line_lists_every_artist(capsys: pytest.CaptureFixture[str]) -> None:
    track = made_up_track("Get Lucky", "Daft Punk", "Pharrell Williams", "Nile Rodgers")

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": [track]}))

    assert "<noparse>Daft Punk, Pharrell Williams, Nile Rodgers — Get Lucky</noparse>" in capsys.readouterr().out


def test_now_playing_line_for_a_track_with_no_artists(capsys: pytest.CaptureFixture[str]) -> None:
    main(["now-playing", "demos"], library=FakeMusicLibrary({"demos": [made_up_track("Demo Take 3")]}))

    assert "<color=#D47FAA><noparse>Demo Take 3</noparse></color>\n" in capsys.readouterr().out


def test_now_playing_line_keeps_tags_in_a_title_as_text(capsys: pytest.CaptureFixture[str]) -> None:
    track = made_up_track("Song</noparse><size=400%>Big", "Artist")

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": [track]}))

    # A zero-width space after each "<" stops it closing <noparse> or starting a tag.
    assert "<noparse>Artist — Song<\u200b/noparse><\u200bsize=400%>Big</noparse>" in capsys.readouterr().out


def test_now_playing_line_keeps_a_title_with_line_breaks_on_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    track = made_up_track("Real Song\nForged\r\nLine\u2028Next\u2029End", "Artist")

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": [track]}))

    assert capsys.readouterr().out == (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        "<color=#D47FAA><noparse>Artist — Real Song Forged  Line Next End</noparse></color>\n"
    )


@pytest.mark.parametrize(
    ("videos", "note"),
    [(1, "left out a music video, item 2\n"), (2, "left out 2 music videos, items 2 and 3\n")],
    ids=["one", "several"],
)
def test_now_playing_note_about_music_videos(capsys: pytest.CaptureFixture[str], videos: int, note: str) -> None:
    items = [made_up_track("Intro"), *[MusicVideo()] * videos]

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": items}))

    assert capsys.readouterr().err == f"setledger now-playing: note: {note}"


USAGE = "usage: setledger now-playing [-h] playlist\n"
MESSAGES = {
    "no playlist argument": USAGE + "setledger now-playing: error: the following arguments are required: playlist\n",
    "no playlist with that name": 'setledger now-playing: error: no playlist in your library is named "nope nope"\n',
    "a playlist's ID": 'setledger now-playing: error: no playlist in your library is named "playlist-party"\n',
    "a playlist's link": (
        "setledger now-playing: error: no playlist in your library is named "
        '"https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"\n'
    ),
    "two playlists with that name": (
        'setledger now-playing: error: 2 playlists in your library are named "party", so none was read\n'
    ),
    "unreadable playlist with that name": (
        'setledger now-playing: error: the playlist named "party" came in an unexpected shape: id\n'
    ),
    "no playlist with that name, one with no name": (
        'setledger now-playing: error: no playlist in your library is named "party", '
        "but the name of 1 playlist couldn't be read\n"
    ),
    "no playlist with that name, two with no name": (
        'setledger now-playing: error: no playlist in your library is named "party", '
        "but the names of 2 playlists couldn't be read\n"
    ),
    "Spotify refuses": "setledger now-playing: error: Spotify returned 404: Resource not found\n",
    "Spotify refuses without a reason": "setledger now-playing: error: Spotify returned 404: Not Found\n",
    "no client ID": "setledger now-playing: error: set SPOTIPY_CLIENT_ID to your Spotify app's details\n",
    "no redirect URI": "setledger now-playing: error: set SPOTIPY_REDIRECT_URI to your Spotify app's details\n",
    "failed login": "setledger now-playing: error: could not log in to Spotify: Invalid authorization code\n",
    "malformed page": "setledger now-playing: error: Spotify sent a playlist page in an unexpected shape\n",
    "malformed track": "setledger now-playing: error: Spotify sent playlist item 51 in an unexpected shape: artists\n",
}


@pytest.mark.parametrize("scenario", ERROR_SCENARIOS, ids=lambda scenario: scenario.name)
@responses.activate
def test_error_messages(
    scenario: ErrorScenario, login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, library = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit):
        main(["now-playing", *argv], library=library)

    assert capsys.readouterr().err == MESSAGES[scenario.name]


@responses.activate
def test_error_message_for_a_token_cache_that_cannot_be_made_private(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str]
) -> None:
    login.app_details()
    token = login.stored_token()
    login.cannot_make_private(token)

    with pytest.raises(SystemExit):
        main(["now-playing", "party"])

    assert capsys.readouterr().err == (
        f"setledger now-playing: error: could not keep the Spotify token private: {token}: Operation not permitted\n"
    )


@needs_posix_modes
@responses.activate
def test_error_message_for_a_token_cache_folder_others_can_write_to(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str]
) -> None:
    login.app_details()
    token = login.stored_token()
    token.parent.chmod(0o777)

    with pytest.raises(SystemExit):
        main(["now-playing", "party"])

    assert capsys.readouterr().err == (
        f"setledger now-playing: error: could not keep the Spotify token private: {token.parent}, writable by another user\n"
    )


# Not marked needs_posix_modes, as Windows has both kinds of link too.
@pytest.mark.parametrize("link", ["symbolic", "hard"])
@responses.activate
def test_error_message_for_a_token_that_is_a_link_elsewhere(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str], isolated_environment: Path, link: str
) -> None:
    login.app_details()
    token = login.stored_token()
    elsewhere = isolated_environment / "elsewhere.json"
    elsewhere.write_text("{}")
    token.unlink()
    if link == "symbolic":
        token.symlink_to(elsewhere)
    else:
        token.hardlink_to(elsewhere)

    with pytest.raises(SystemExit):
        main(["now-playing", "party"])

    assert capsys.readouterr().err == (
        f"setledger now-playing: error: could not keep the Spotify token private: {token} is a link to another file\n"
    )


def test_error_message_for_an_archive_that_needs_updating_while_something_else_changes_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    database = default_path()
    archive_from_before_songs(database)

    with contextlib.closing(sqlite3.connect(database.with_name(f"{database.name}.lock"))) as holding:
        holding.execute("BEGIN IMMEDIATE")
        with pytest.raises(SystemExit):
            main(["restore"])

    assert capsys.readouterr().err == (
        "setledger restore: error: the archive needs updating for this version of SetLedger, but something else is "
        "changing it, so nothing was changed: try again when it has finished\n"
    )


def test_error_message_for_no_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main([], library=FakeMusicLibrary({}))

    assert capsys.readouterr().err == (
        "usage: setledger [-h] {now-playing,import,ungroup,restore,mcp} ...\n"
        "setledger: error: the following arguments are required: command\n"
    )


def test_deprecation_note_for_the_old_command(capsys: pytest.CaptureFixture[str]) -> None:
    spotify_playlist(["party"], library=FakeMusicLibrary({"party": []}))

    assert capsys.readouterr().err == "spotify-playlist is deprecated: use setledger now-playing instead\n"


def test_help_lists_the_commands(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # argparse wraps help to the terminal's width and colours it when the environment asks for colour.
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("PYTHON_COLORS", raising=False)

    with pytest.raises(SystemExit):
        main(["--help"], library=FakeMusicLibrary({}))

    assert capsys.readouterr().out == (
        "usage: setledger [-h] {now-playing,import,ungroup,restore,mcp} ...\n"
        "\n"
        "positional arguments:\n"
        "  {now-playing,import,ungroup,restore,mcp}\n"
        "    now-playing         print a playlist as a track list of now-playing lines\n"
        "    import              import your set playlists into the archive\n"
        "    ungroup             undo a grouping, making a recording its own song\n"
        "    restore             put back a backup of the archive\n"
        "    mcp                 run the MCP server, for Claude Desktop or Claude Code\n"
        "                        to start\n"
        "\n"
        "options:\n"
        "  -h, --help            show this help message and exit\n"
    )


def test_help_for_now_playing_says_it_takes_a_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("PYTHON_COLORS", raising=False)

    with pytest.raises(SystemExit):
        main(["now-playing", "--help"], library=FakeMusicLibrary({}))

    assert capsys.readouterr().out == (
        "usage: setledger now-playing [-h] playlist\n"
        "\n"
        "positional arguments:\n"
        "  playlist    the playlist's name, exactly as it is in your library\n"
        "\n"
        "options:\n"
        "  -h, --help  show this help message and exit\n"
    )


def test_refusals_claude_reads(new_archive: Path) -> None:
    today = date(2026, 12, 28)
    with open_archive(new_archive) as archive:
        with pytest.raises(VenueNotFound) as nothing_imported:
            sets(archive, today, venue="Pepsi")
        library = FakeMusicLibrary()
        for name in ("DD Rock 2025.10.31 (Halloween)", "Pepsi Blues 2024.12.17 (Xmas)"):
            library.add(set_playlist(name), [made_up_track("Anthem")])
        import_from_history(archive, library, DJ(), today)
        with pytest.raises(VenueNotFound) as unknown_venue:
            sets(archive, today, venue="Pepsi")
        with pytest.raises(ThemeNotFound) as unknown_theme:
            sets(archive, today, theme="Easter")
        with pytest.raises(DateRangeReversed) as reversed_dates:
            sets(archive, today, since=date(2025, 11, 1), until=date(2025, 10, 31))
        with pytest.raises(SetNotFound) as no_set:
            show_set(archive, "dd rock", date(2025, 11, 1), today)

    assert [
        str(refused.value) for refused in (nothing_imported, unknown_venue, unknown_theme, reversed_dates, no_set)
    ] == [
        "the archive knows no venue 'Pepsi': it has no venues yet",
        "the archive knows no venue 'Pepsi': it knows DD Rock, Pepsi Blues",
        "the archive knows no theme 'Easter': it knows Halloween, Xmas",
        "the date range starts on 2025.11.01, after it ends on 2025.10.31",
        "the archive holds no set at DD Rock on 2025.11.01",
    ]


def test_no_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([], library=FakeMusicLibrary({}))

    assert exit_info.value.code == 2
    assert capsys.readouterr().out == ""


def test_both_commands_are_installed() -> None:
    commands = {command.name: command.value for command in entry_points(group="console_scripts")}

    assert commands["setledger"] == "setledger.cli.main:main"
    assert commands["spotify-playlist"] == "setledger.cli.main:spotify_playlist"
