import contextlib
import dataclasses
import io
import sqlite3
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import platformdirs
import pytest
import responses
from support import (
    DJ,
    ERROR_SCENARIOS,
    PLAYLIST_ID,
    ErrorScenario,
    FakeMusicLibrary,
    Interrupted,
    SpotifyLogin,
    made_up_track,
    needs_posix_modes,
    set_playlist,
)

from setledger.cli.main import main, spotify_playlist
from setledger.music_library import Artist, Episode, SourceError, UnavailableItem, UnreadableListing, UnreadablePlaylist
from setledger.operations import (
    DateRangeReversed,
    SetNotFound,
    ThemeNotFound,
    VenueNotFound,
    backups,
    import_from_history,
    restore,
    sets,
    show_set,
)
from setledger.storage import StorageError, open_archive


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


USAGE = "usage: setledger now-playing [-h] playlist\n"
MESSAGES = {
    "no playlist argument": USAGE + "setledger now-playing: error: the following arguments are required: playlist\n",
    "invalid playlist": USAGE + "setledger now-playing: error: not a playlist URL, URI or ID: nope\n",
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
        main(["now-playing", PLAYLIST_ID])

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
        main(["now-playing", PLAYLIST_ID])

    assert capsys.readouterr().err == (
        f"setledger now-playing: error: could not keep the Spotify token private: {token.parent}, writable by another user\n"
    )


# Runs on Windows too, which has both kinds of link, so the refusal is covered there.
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
        main(["now-playing", PLAYLIST_ID])

    assert capsys.readouterr().err == (
        f"setledger now-playing: error: could not keep the Spotify token private: {token} is a link to another file\n"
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
        "    now-playing         print a Spotify playlist as a track list of now-\n"
        "                        playing lines\n"
        "    import              import your set playlists into the archive\n"
        "    ungroup             undo a grouping, making a recording its own song\n"
        "    restore             put back a backup of the archive\n"
        "    mcp                 run the MCP server, for Claude Desktop or Claude Code\n"
        "                        to start\n"
        "\n"
        "options:\n"
        "  -h, --help            show this help message and exit\n"
    )


def test_import_prompts_for_each_new_venue_name_and_prints_a_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("Double D Rock 2019.01.08"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 2099.01.08"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\nmaybe\ny\nl\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        'Is "Double D Rock" a standard venue name? [y/n] '
        'Is "Pepsi Blues" a standard venue name? [y/n] '
        'Is "Pepsi Blues" a standard venue name? [y/n] '
        'Is "Double D Rock" another spelling of one of these venues?\n'
        "  1. DD Rock\n"
        "  2. Pepsi Blues\n"
        "Its number, or later: "
        "Imported 2 performed sets and 1 planned set.\n"
        "Left out 1 set playlist at a venue name you didn't confirm:\n"
        '  "Double D Rock 2019.01.08"\n'
    )


def test_import_prompts_for_a_venue_spelling_until_it_has_a_venues_number_and_prints_the_corrected_names(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("Double D Rock 2019.01.08"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n0\n2\nDD Rock\n1\n"))

    main(["import"], library=library)

    spelling = 'Is "Double D Rock" another spelling of one of these venues?\n  1. DD Rock\nIts number, or later: '
    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        'Is "Double D Rock" a standard venue name? [y/n] '
        f"{spelling}"
        "Its number, or later: "
        "Its number, or later: "
        "Its number, or later: "
        "Imported 2 performed sets and 0 planned sets.\n"
        "Imported 1 set playlist under a corrected name, to be renamed in Spotify once SetLedger can change playlists:\n"
        '  "Double D Rock 2019.01.08" as "DD Rock 2019.01.08"\n'
    )


def test_import_prompts_for_a_theme_spelling_and_prints_the_corrected_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2019.12.24 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.12.24 (Xmass)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\nXmas\n1\n"))
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "Xmass" a theme? [y/n] '
        'Is "Xmass" another spelling of one of these themes?\n'
        "  1. Xmas\n"
        "Its number, or later: "
        "Its number, or later: "
        "Imported 1 performed set and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Imported 1 set playlist under a corrected name, to be renamed in Spotify once SetLedger can change playlists:\n"
        '  "DD Rock 2020.12.24 (Xmass)" as "DD Rock 2020.12.24 (Xmas)"\n'
    )


def test_import_prompts_for_a_duplicate_set_and_names_the_playlists_not_chosen(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas Eve)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n4\n2\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "These set playlists all name the set at DD Rock on 2020.01.07. Which is the set?\n"
        '  1. "DD Rock 2020.01.07"\n'
        '  2. "DD Rock 2020.01.07 (Xmas Eve)"\n'
        '  3. "DD Rock 2020.01.07 (Xmas)"\n'
        "Its number, or later: "
        "Its number, or later: "
        'Is "Xmas Eve" a theme? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 2 set playlists you didn't choose for their set: rename or delete them in Spotify.\n"
        '  "DD Rock 2020.01.07"\n'
        '  "DD Rock 2020.01.07 (Xmas)"\n'
    )


def test_import_tells_apart_playlists_with_one_name_for_a_duplicate_set_by_their_spotify_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 0999.01.07"), [made_up_track("Anthem")])
    library.add(dataclasses.replace(set_playlist("DD Rock 0999.01.07"), id="the-copy"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 0999.01.07 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nlater\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.startswith(
        'Is "DD Rock" a standard venue name? [y/n] '
        "These set playlists all name the set at DD Rock on 0999.01.07. Which is the set?\n"
        '  1. "DD Rock 0999.01.07" (Spotify ID playlist-DD Rock 0999.01.07)\n'
        '  2. "DD Rock 0999.01.07" (Spotify ID the-copy)\n'
        '  3. "DD Rock 0999.01.07 (Xmas)"\n'
        "Its number, or later: "
    )


def test_import_summary_names_one_set_playlist_not_chosen_for_its_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n1\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Left out 1 set playlist you didn't choose for its set: rename or delete it in Spotify.\n"
        '  "DD Rock 2020.01.07 (Xmas)"\n'
    )


def test_import_prompts_for_an_odd_name_and_a_new_theme_and_prints_what_it_skipped_and_corrected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020 Xmas"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.10.31 (Halloweeen)"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 1.2.2020"), [made_up_track("Anthem")])
    library.add(set_playlist("Best of 2020.01-2020.06"), [made_up_track("Anthem")])
    library.add(set_playlist("Gym Mix"), [made_up_track("Anthem")])
    library.add(set_playlist("Party Mix"), [made_up_track("Anthem")])
    library.add(set_playlist("Their Mix", owner="another-dj"), [made_up_track("Anthem")])
    answers = ["n", "y", "DD Rock", "24.12.2020", "2020.12.24", "(Xmas)", "Xmas", "y", "later", "y", "n", "y", "later"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    odd = "looks like a set playlist's, but doesn't fit \"<venue> <YYYY.MM.DD> (<theme>)\". Is it a set? [y/n/later] "
    assert capsys.readouterr().out == (
        f'"Best of 2020.01-2020.06" {odd}'
        f'"DD Rock 24.12.2020 Xmas" {odd}'
        "  Venue: "
        "  Set date (YYYY.MM.DD): "
        '  "24.12.2020" isn\'t a date written YYYY.MM.DD.\n'
        "  Set date (YYYY.MM.DD): "
        "  Theme (leave empty for none): "
        "  A theme can't hold brackets.\n"
        "  Theme (leave empty for none): "
        '  Import it as "DD Rock 2020.12.24 (Xmas)"? [y/n] '
        f'"Pepsi Blues 1.2.2020" {odd}'
        'Is "DD Rock" a standard venue name? [y/n] '
        'Is "Halloweeen" a theme? [y/n] '
        'Is "Xmas" a theme? [y/n] '
        'Is "Halloweeen" another spelling of one of these themes?\n'
        "  1. Xmas\n"
        "Its number, or later: "
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 1 set playlist with a theme you didn't confirm:\n"
        '  "DD Rock 2020.10.31 (Halloweeen)"\n'
        "Left out 1 playlist with an odd name, to resolve at the next import:\n"
        '  "Pepsi Blues 1.2.2020"\n'
        "Imported 1 set playlist under a corrected name, to be renamed in Spotify once SetLedger can change playlists:\n"
        '  "DD Rock 24.12.2020 Xmas" as "DD Rock 2020.12.24 (Xmas)"\n'
        "Skipped 2 playlists with no date, 1 you marked as not a set and 1 you don't own.\n"
    )


def test_import_summary_counts_one_kind_of_skipped_playlist_on_its_own(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("Their Mix", owner="another-dj"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    main(["import"], library=library)

    assert (
        capsys.readouterr().out == "Imported 0 performed sets and 0 planned sets.\nSkipped 1 playlist you don't own.\n"
    )


def test_import_summary_counts_sets_already_archived_and_duplicates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("later\n"))
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Its number, or later: "
        "Imported 0 performed sets and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Left out 2 set playlists naming the same set as another, for you to choose between at the next import:\n"
        '  "DD Rock 2020.01.14"\n'
        '  "DD Rock 2020.01.14 (Xmas)"\n'
    )


def test_import_summary_names_a_set_playlist_for_a_set_already_archived_from_another(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas)"), [made_up_track("Anthem")])
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 0 performed sets and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Left out 1 set playlist naming a set already archived from another playlist: rename or delete it in Spotify.\n"
        '  "DD Rock 2020.01.07 (Xmas)"\n'
    )


def test_import_shows_its_progress_as_it_reads_each_set_playlist(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().err == (
        'Reading set playlist 1 of 2: "DD Rock 2020.01.07"\nReading set playlist 2 of 2: "DD Rock 2020.01.14"\n'
    )


def test_error_message_for_an_import_that_fails_part_way(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.reading_error = SourceError("could not reach Spotify: connection refused")
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == (
        'Reading set playlist 1 of 1: "DD Rock 2020.01.07"\n'
        "setledger import: error: could not reach Spotify: connection refused\n"
        'Stopped at set playlist 1 of 1, "DD Rock 2020.01.07": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


def test_a_venue_name_is_prompted_for_without_its_control_characters_and_with_its_spaces(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    # A tab and a terminal escape that would clear the screen.
    library.add(set_playlist("DD\tRock  \x1b[2J 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.startswith('Is "DD Rock   [2J" a standard venue name? [y/n] Imported')


def test_error_message_for_an_import_with_no_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == "setledger import: error: no answer, so nothing was imported\n"


def test_error_message_for_an_import_that_cannot_read_the_music_library(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary(error=SourceError("Spotify returned 503: Service Unavailable")))

    assert capsys.readouterr().err == "setledger import: error: Spotify returned 503: Service Unavailable\n"


def test_error_message_for_an_archive_that_cannot_be_opened(capsys: pytest.CaptureFixture[str]) -> None:
    archive = platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"
    archive.write_text("not a database", encoding="utf-8")

    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        f"setledger import: error: could not open the archive {archive}: file is not a database\n"
    )


def test_error_message_for_an_archive_from_a_newer_setledger(capsys: pytest.CaptureFixture[str]) -> None:
    archive = platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"
    with contextlib.closing(sqlite3.connect(archive)) as connection:
        connection.execute("CREATE TABLE alembic_version (version_num TEXT)")
        connection.execute("INSERT INTO alembic_version VALUES ('from-a-newer-setledger')")
        connection.commit()

    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        f"setledger import: error: the archive {archive} is from a newer version of SetLedger: update SetLedger\n"
    )


def test_import_summary_counts_archived_set_playlists_changed_since_their_import(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    library.listed[0] = dataclasses.replace(library.listed[0], change_marker="changed on the night")
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 0 performed sets and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Changed since their import: 1 set playlist in the archive, kept as imported until syncing picks the changes up.\n"
    )


def test_error_message_for_an_import_stopped_while_reading_playlists(capsys: pytest.CaptureFixture[str]) -> None:
    library = FakeMusicLibrary(error=KeyboardInterrupt())

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == (
        "setledger import: error: stopped before the import finished: any sets already imported are kept\n"
    )


def test_error_message_for_a_data_folder_that_cannot_be_made(capsys: pytest.CaptureFixture[str]) -> None:
    folder = platformdirs.user_data_path("setledger")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("a file where the data folder goes", encoding="utf-8")
    # The operating system's own words for it, which differ between Windows and the rest.
    with pytest.raises(FileExistsError) as refused:
        folder.mkdir(exist_ok=True)

    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        f"setledger import: error: could not make the archive's folder {folder}: {refused.value.strerror}\n"
    )


def test_error_message_for_an_import_stopped_at_a_prompt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", Interrupted())

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == (
        "setledger import: error: stopped before the import finished: any sets already imported are kept\n"
    )


def test_import_summary_names_each_set_playlist_that_could_not_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [])
    del library.playlist_items["playlist-DD Rock 2020.01.14"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 1 set playlist that couldn't be read, to try again next time:\n"
        '  "DD Rock 2020.01.14": no playlist playlist-DD Rock 2020.01.14\n'
    )


def test_import_summary_shows_why_a_set_playlist_could_not_be_read_on_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.reading_error = UnreadablePlaylist("Spotify said:\nnot here")
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith('  "DD Rock 2020.01.07": Spotify said: not here\n')


def test_the_dj_is_asked_whether_they_can_replace_a_set_playlists_unavailable_items(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2020.01.07"),
        [made_up_track("Intro"), UnavailableItem(), made_up_track("Song"), UnavailableItem()],
    )
    library.add(set_playlist("DD Rock 2020.01.14"), [UnavailableItem()])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        '"DD Rock 2020.01.07": items 2 and 4 aren\'t available on Spotify. '
        "Will you replace them before the next import? [y/n] "
        '"DD Rock 2020.01.14": item 1 isn\'t available on Spotify. '
        "Will you replace it before the next import? [y/n] "
        "Imported 1 performed set and 0 planned sets.\n"
        "Imported 1 set playlist with unknown tracks for items not available on Spotify:\n"
        '  "DD Rock 2020.01.07"\n'
        "Left out 1 set playlist for you to replace its unavailable items, to import next time:\n"
        '  "DD Rock 2020.01.14"\n'
    )


def test_the_dj_is_asked_whether_each_episode_in_a_set_playlist_is_part_of_the_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2020.01.07"),
        [made_up_track("Intro"), Episode("A podcast episode"), Episode(None)],
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        '"DD Rock 2020.01.07": item 2 is the episode "A podcast episode". '
        "Is it part of the set? [y/n] "
        '"DD Rock 2020.01.07": item 3 is an episode with no title. '
        "Is it part of the set? [y/n] "
        "Imported 1 performed set and 0 planned sets.\n"
        "Imported 1 set playlist without the items you said were mistakes, to take out in Spotify too:\n"
        '  "DD Rock 2020.01.07"\n'
    )


def test_the_dj_is_asked_whether_a_song_a_performed_set_holds_twice_was_played_each_time(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    anthem = made_up_track("Anthem", "Artist A", "Artist B")
    ballad = made_up_track("Ballad")
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [anthem, ballad, anthem, ballad, anthem])
    library.add(set_playlist("DD Rock 2020.01.14"), [anthem, anthem])
    # Not every position can be a mistake, nor one the song isn't at, nor nothing, so those are asked again.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n1 3 5\n2\n\nfive\n3, 5\ny\nlater\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        '"DD Rock 2020.01.07" holds "Artist A, Artist B — Anthem" at items 1, 3 and 5. '
        "Was it played each time? [y/n/later] "
        "  Which weren't played? Their numbers: "
        "  Keep at least one of items 1, 3 and 5.\n"
        "  Which weren't played? Their numbers: "
        "  Only items 1, 3 and 5 hold it.\n"
        "  Which weren't played? Their numbers: "
        "  Only items 1, 3 and 5 hold it.\n"
        "  Which weren't played? Their numbers: "
        "  Only items 1, 3 and 5 hold it.\n"
        "  Which weren't played? Their numbers: "
        '"DD Rock 2020.01.07" holds "Ballad" at items 2 and 4. Was it played each time? [y/n/later] '
        '"DD Rock 2020.01.14" holds "Artist A, Artist B — Anthem" at items 1 and 2. '
        "Was it played each time? [y/n/later] "
        "Imported 1 performed set and 0 planned sets.\n"
        "Imported 1 set playlist without the items you said were mistakes, to take out in Spotify too:\n"
        '  "DD Rock 2020.01.07"\n'
        "Left out 1 set playlist holding a song twice, to resolve at the next import:\n"
        '  "DD Rock 2020.01.14"\n'
    )


def test_a_lead_artist_twice_in_a_performed_set_is_a_warning_in_the_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    nameless = dataclasses.replace(made_up_track("Untitled"), artists=(Artist(None, "artist-with-no-name"),))
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2020.01.07"),
        [
            made_up_track("Anthem", "Artist A"),
            made_up_track("Request", "Artist A"),
            nameless,
            dataclasses.replace(nameless, title="B-side", id="recording-B-side"),
        ],
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Warning: a lead artist more than once in a performed set, perhaps for a request:\n"
        '  "DD Rock 2020.01.07": Artist A\n'
        '  "DD Rock 2020.01.07": an artist with no name\n'
    )


def test_unavailable_items_are_named_by_every_position(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [UnavailableItem(), UnavailableItem(), UnavailableItem()])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))

    main(["import"], library=library)

    assert "items 1, 2 and 3 aren't available on Spotify. Will you replace them" in capsys.readouterr().out


def _stops_at_the_second(library: FakeMusicLibrary, error: BaseException) -> None:
    """Three set playlists: the first imported, the second stopping the import, and the first left out as unreadable."""
    library.add(set_playlist("DD Rock 2020.01.07"), [])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.21"), [made_up_track("Anthem")])
    del library.playlist_items["playlist-DD Rock 2020.01.07"]
    library.reading_errors["playlist-DD Rock 2020.01.21"] = error


def test_an_import_that_fails_part_way_shows_what_it_did_before_it_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    _stops_at_the_second(library, SourceError("could not reach Spotify: connection refused"))
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    shown = capsys.readouterr()
    assert shown.out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 1 set playlist that couldn't be read, to try again next time:\n"
        '  "DD Rock 2020.01.07": no playlist playlist-DD Rock 2020.01.07\n'
    )
    assert shown.err.endswith(
        "setledger import: error: could not reach Spotify: connection refused\n"
        'Stopped at set playlist 3 of 3, "DD Rock 2020.01.21": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


def test_an_import_stopped_with_ctrl_c_part_way_says_where_and_shows_what_it_did(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    _stops_at_the_second(library, KeyboardInterrupt())
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    shown = capsys.readouterr()
    assert shown.out.endswith("Imported 1 performed set and 0 planned sets.\n" + _UNREADABLE_FIRST)
    assert shown.err.endswith(
        "setledger import: error: stopped before the import finished\n"
        'Stopped at set playlist 3 of 3, "DD Rock 2020.01.21": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


_UNREADABLE_FIRST = (
    "Left out 1 set playlist that couldn't be read, to try again next time:\n"
    '  "DD Rock 2020.01.07": no playlist playlist-DD Rock 2020.01.07\n'
)


def test_an_import_with_no_answer_part_way_says_where_it_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [UnavailableItem()])
    # The terminal closes at the question about the second playlist's unavailable item.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    shown = capsys.readouterr()
    assert shown.out.endswith("Imported 1 performed set and 0 planned sets.\n")
    assert shown.err.endswith(
        "setledger import: error: no answer\n"
        'Stopped at set playlist 2 of 2, "DD Rock 2020.01.14": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


def test_import_summary_for_several_set_playlists_left_to_replace(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [UnavailableItem()])
    library.add(set_playlist("DD Rock 2020.01.14"), [UnavailableItem()])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Left out 2 set playlists for you to replace their unavailable items, to import next time:\n"
        '  "DD Rock 2020.01.07"\n'
        '  "DD Rock 2020.01.14"\n'
    )


def test_import_summary_names_the_sets_at_a_venue_name_not_confirmed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("Double D Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("Double D Rock 2020.01.14"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Imported 0 performed sets and 0 planned sets.\n"
        "Left out 2 set playlists at a venue name you didn't confirm:\n"
        '  "Double D Rock 2020.01.07"\n'
        '  "Double D Rock 2020.01.14"\n'
    )


def test_import_summary_names_each_entry_in_the_list_of_playlists_that_could_not_be_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    library = FakeMusicLibrary()
    library.unreadable_listings += [
        UnreadableListing(position=7, name="Gym\nMix", reason="id"),
        UnreadableListing(position=12, name=None, reason="name"),
    ]

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 0 performed sets and 0 planned sets.\n"
        "Skipped 2 playlists Spotify sent in an unexpected shape, so any set playlist among them wasn't imported:\n"
        '  playlist 7, "Gym Mix": id\n'
        "  playlist 12: name\n"
    )


def test_import_summary_for_one_entry_in_the_list_of_playlists_that_could_not_be_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    library = FakeMusicLibrary()
    library.unreadable_listings.append(UnreadableListing(position=3, name=None, reason="id"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Skipped 1 playlist Spotify sent in an unexpected shape, so any set playlist among them wasn't imported:\n"
        "  playlist 3: id\n"
    )


def _songs_library() -> FakeMusicLibrary:
    """An anthem, its radio edit, its demo and a ballad by Artist A, one to a set."""
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.21"), [made_up_track("Anthem - Demo", "Artist A", "Artist B")])
    library.add(set_playlist("DD Rock 2020.01.28"), [made_up_track("Ballad", "Artist A")])
    return library


def test_import_asks_about_near_misses_and_lists_the_recordings_it_grouped_with_how_to_undo_each(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nmaybe\nlater\n"))

    main(["import"], library=_songs_library())

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Are these recordings one song? Answer y if they are, n if they're different songs, or later.\n"
        '  "Artist A — Anthem" and "Artist A, Artist B — Anthem - Demo"? [y/n/later] '
        '  "Artist A — Anthem" and "Artist A, Artist B — Anthem - Demo"? [y/n/later] '
        "Imported 4 performed sets and 0 planned sets.\n"
        "Grouped 1 recording into a song automatically. To undo a grouping, run its command:\n"
        '  "Artist A — Anthem - Radio Edit" with "Artist A — Anthem": setledger ungroup 2\n'
        "Left 1 near-miss for later, to answer at the next import.\n"
    )


def test_import_summary_for_several_recordings_grouped_and_near_misses_left_for_later(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = _songs_library()
    library.add(set_playlist("DD Rock 2020.02.04"), [made_up_track("Anthem (Extended Mix)", "Artist A")])
    library.add(set_playlist("DD Rock 2020.02.11"), [made_up_track("Ballad - Demo", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nl\nl\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Grouped 2 recordings into songs automatically. To undo a grouping, run its command:\n"
        '  "Artist A — Anthem - Radio Edit" with "Artist A — Anthem": setledger ungroup 2\n'
        '  "Artist A — Anthem (Extended Mix)" with "Artist A — Anthem": setledger ungroup 5\n'
        "Left 2 near-misses for later, to answer at the next import.\n"
    )


def test_import_summary_lists_near_misses_said_to_be_one_song_that_other_answers_keep_apart(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    for number, title in enumerate(["Anthem", "Anthem - Demo", "Anthem (Instrumental)"], 1):
        library.add(set_playlist(f"DD Rock 2020.01.{number:02}"), [made_up_track(title, "Artist A")])
    # The venue, then Anthem with its demo and with its instrumental, then the demo with the instrumental.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\ny\nn\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Kept 1 near-miss as two songs, though you said it was one, as your other answers keep them apart:\n"
        '  "Artist A — Anthem" and "Artist A — Anthem (Instrumental)"\n'
    )


def test_import_summary_lists_several_near_misses_said_to_be_one_song_that_other_answers_keep_apart(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    for number, title in enumerate(["Anthem", "Anthem - Demo", "Anthem (Instrumental)", "Anthem (Karaoke)"], 1):
        library.add(set_playlist(f"DD Rock 2020.01.{number:02}"), [made_up_track(title, "Artist A")])
    # The venue, then Anthem with its demo, its instrumental and its karaoke, then the demo with those two, then the
    # instrumental with the karaoke.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\ny\ny\ny\ny\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Kept 2 near-misses as two songs, though you said they were one, as your other answers keep them apart:\n"
        '  "Artist A — Anthem - Demo" and "Artist A — Anthem (Instrumental)"\n'
        '  "Artist A — Anthem - Demo" and "Artist A — Anthem (Karaoke)"\n'
    )


def test_import_summary_lists_recordings_taken_out_of_songs_the_answers_keep_them_apart_from(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    singles = [made_up_track("Anthem", "Artist A"), made_up_track("Ballad", "Artist B")]
    edits = [made_up_track("Anthem - Radio Edit", "Artist A"), made_up_track("Ballad - Radio Edit", "Artist B")]
    with_isrcs = [dataclasses.replace(single, isrc=f"GBAAA250000{at}") for at, single in enumerate(singles)]
    albums = [dataclasses.replace(single, id=f"album-{single.title}") for single in with_isrcs]
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [*edits])
    library.add(set_playlist("DD Rock 2020.01.14"), [*singles])
    # Each single is ungrouped from its radio edit, which the album's recording is then grouped with.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\ny\n"))
    main(["import"], library=library)
    main(["ungroup", "3"])
    main(["ungroup", "4"])
    library.add(set_playlist("DD Rock 2020.01.21"), [*albums])
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.01.28"), [*with_isrcs])
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 1 performed set and 0 planned sets.\n"
        "3 set playlists already in the archive.\n"
        "Some recordings turned out to be the same as others. That left these as different songs, "
        "as your answers keep them apart:\n"
        '  "Artist A — Anthem" and "Artist A — Anthem - Radio Edit"\n'
        '  "Artist B — Ballad" and "Artist B — Ballad - Radio Edit"\n'
    )


def test_ungroup_says_the_recording_is_its_own_song(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=_songs_library())
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["ungroup", "2"])

    assert capsys.readouterr().out == (
        '"Artist A — Anthem - Radio Edit" is grouped with:\n'
        '  "Artist A — Anthem"\n'
        "Make it its own song? It won't be grouped with that song again. The archive is backed up first. [y/n] "
        '"Artist A — Anthem - Radio Edit" is its own song now, and won\'t be grouped with that song again.\n'
    )


def test_ungroup_answered_no_leaves_the_grouping(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=_songs_library())
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["ungroup", "2"])

    assert capsys.readouterr().out.endswith('[y/n] "Artist A — Anthem - Radio Edit" is still grouped.\n')


def test_error_message_for_ungroup_with_no_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=_songs_library())
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit):
        main(["ungroup", "2"])

    assert capsys.readouterr().err == "setledger ungroup: error: no answer, so nothing changed\n"


def test_error_message_for_ungrouping_a_recording_the_archive_does_not_hold(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["ungroup", "7"])

    assert capsys.readouterr().err == "setledger ungroup: error: the archive holds no recording 7\n"


def test_error_message_for_an_import_with_no_answer_to_a_near_miss(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=_songs_library())

    shown = capsys.readouterr()
    assert shown.out.endswith(
        "Imported 4 performed sets and 0 planned sets.\n"
        "Grouped 1 recording into a song automatically. To undo a grouping, run its command:\n"
        '  "Artist A — Anthem - Radio Edit" with "Artist A — Anthem": setledger ungroup 2\n'
    )
    assert shown.err.endswith(
        "setledger import: error: no answer\n"
        "Stopped at a near-miss: every set playlist is read, and the next import asks about the near-misses left.\n"
    )


def test_ungroup_help_says_where_to_find_a_recordings_number(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit):
        main(["ungroup", "-h"])

    assert capsys.readouterr().out == (
        "usage: setledger ungroup [-h] recording\n"
        "\n"
        "positional arguments:\n"
        "  recording   the recording's number, as the import's summary gives it\n"
        "\n"
        "options:\n"
        "  -h, --help  show this help message and exit\n"
    )


def test_ungroup_names_a_recording_whose_artists_have_no_names_by_its_title(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unnamed = (Artist(None, "artist-unnamed"),)
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [dataclasses.replace(made_up_track("Anthem"), artists=unnamed)])
    library.add(
        set_playlist("DD Rock 2020.01.14"),
        [dataclasses.replace(made_up_track("Anthem - Radio Edit"), artists=unnamed)],
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["ungroup", "2"])

    assert capsys.readouterr().out.startswith('"Anthem - Radio Edit" is grouped with:\n  "Anthem"\n')


def test_ungroup_says_a_recording_that_is_its_own_song_already_is(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=_songs_library())
    capsys.readouterr()

    main(["ungroup", "4"])

    assert capsys.readouterr().out == '"Artist A — Ballad" is its own song already.\n'


def test_error_message_for_ungroup_stopped_with_ctrl_c(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=_songs_library())
    capsys.readouterr()

    def stopped(_prompt: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", stopped)

    with pytest.raises(SystemExit) as exit_info:
        main(["ungroup", "2"])

    assert exit_info.value.code == 130
    assert capsys.readouterr().err == "setledger ungroup: error: stopped, so nothing changed\n"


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


def test_error_message_for_an_import_while_another_runs(capsys: pytest.CaptureFixture[str]) -> None:
    with open_archive() as archive, archive.hold(), pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        "setledger import: error: another import, ungrouping or restore is changing the archive, so nothing was changed: "
        "try again when it has finished\n"
    )


def _two_backups(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """An archive imported into twice, and when each of its backups was made, newest first, on the DJ's own clock."""
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=_songs_library())
    main(["import"], library=FakeMusicLibrary())
    capsys.readouterr()
    with open_archive() as archive:
        folder = archive.path.parent / "backups"
        newest, oldest = backups(archive)
    newest.path.rename(folder / "archive-20260702T200533000000Z.db")
    oldest.path.rename(folder / "archive-20260105T090000000000Z.db")
    newest_made = datetime(2026, 7, 2, 20, 5, 33, tzinfo=UTC).astimezone()
    oldest_made = datetime(2026, 1, 5, 9, 0, 0, tzinfo=UTC).astimezone()
    return f"{newest_made:%Y.%m.%d %H:%M:%S}", f"{oldest_made:%Y.%m.%d %H:%M:%S}"


def test_restore_lists_the_backups_and_says_what_it_put_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    newest, oldest = _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO("3\n2\ny\n"))

    main(["restore"])

    assert capsys.readouterr().out == (
        "Backups of the archive, by when each was made:\n"
        f"  1. {newest} (archive-20260702T200533000000Z.db)\n"
        f"  2. {oldest} (archive-20260105T090000000000Z.db)\n"
        "Which one do you want to restore? Its number: "
        "Which one do you want to restore? Its number: "
        f"Restore the backup made at {oldest}? Everything since then is undone. "
        "The archive is backed up first. [y/n] "
        f"Restored the backup made at {oldest}. The archive as it was before is now the newest backup. "
        "The next import picks up any later sets again.\n"
    )


def test_restore_answered_no_leaves_the_archive(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\nn\n"))

    main(["restore"])

    assert capsys.readouterr().out.endswith("[y/n] Nothing was restored, so the archive is unchanged.\n")


def test_restore_with_no_backups_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    main(["restore"])

    assert capsys.readouterr().out == "The archive has no backups to restore.\n"


def test_error_message_for_restore_with_no_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit):
        main(["restore"])

    assert capsys.readouterr().err == "setledger restore: error: no answer, so nothing changed\n"


def test_error_message_for_restore_stopped_with_ctrl_c(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", Interrupted())

    with pytest.raises(SystemExit):
        main(["restore"])

    assert capsys.readouterr().err == "setledger restore: error: stopped, so nothing changed\n"


def test_reasons_a_backup_cannot_be_restored(new_archive: Path) -> None:
    folder = new_archive.parent / "backups"
    folder.mkdir()
    backup = folder / "archive-20260105T090000000000Z.db"
    with open_archive(new_archive) as archive:
        backup.write_bytes(b"")
        with pytest.raises(StorageError) as empty:
            restore(archive, backups(archive)[0])
        backup.write_text("not a database", encoding="utf-8")
        with pytest.raises(StorageError) as not_a_database:
            restore(archive, backups(archive)[0])

    assert [str(refused.value) for refused in (empty, not_a_database)] == [
        f"the backup {backup} isn't an archive",
        f"could not read the backup {backup}: file is not a database",
    ]
