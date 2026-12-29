import _thread
import dataclasses
import io
import json
import signal
import sqlite3
import stat
import subprocess
import sys
from datetime import date
from functools import partial
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import platformdirs
import pytest
import responses
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from spotify_json import FakeSpotify, track
from support import (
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
from setledger.domain import Recording, Status
from setledger.music_library import Artist, Episode, Item, SourceError, Track, UnavailableItem
from setledger.operations import backups, corrected_names, sets
from setledger.storage import open_archive

# Any text at all: Spotify titles and local-file names aren't checked, and can hold line breaks or tags.
names = st.text(min_size=1) | st.sampled_from(["</noparse>", "</NOPARSE >", "\n", "\r\n", "\u2028", "<b>"])
tracks = st.builds(lambda title, artists: made_up_track(title, *artists), names, st.lists(names, max_size=3))


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# capsys is shared by every example, so each one clears it first.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(tracks, max_size=5))
def test_track_list_has_one_line_per_track_in_playlist_order(
    capsys: pytest.CaptureFixture[str], playlist: list[Track]
) -> None:
    capsys.readouterr()

    # Number the titles, to check the order without depending on how they're shown.
    numbered: list[Item] = [
        dataclasses.replace(found, title=f"#{index} {found.title}") for index, found in enumerate(playlist)
    ]

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": numbered}))

    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == len(playlist)
    for index, line in enumerate(printed):
        assert f"#{index} " in line
        assert line.count("</noparse>") == 1


def test_track_list_leaves_out_episodes_and_unavailable_items(capsys: pytest.CaptureFixture[str]) -> None:
    items = [UnavailableItem(), made_up_track("Intro", "Artist"), Episode("A podcast episode"), made_up_track("Outro")]

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": items}))

    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == 2
    assert "Intro" in printed[0]
    assert "Outro" in printed[1]


def test_track_list_leaves_out_artists_with_no_name(capsys: pytest.CaptureFixture[str]) -> None:
    demo = dataclasses.replace(
        made_up_track("Duet"),
        id=None,
        artists=(Artist(None, None), Artist("", None), Artist("Singer", None)),
        local=True,
    )
    nameless = dataclasses.replace(made_up_track("Demo Take 3"), id=None, artists=(Artist(None, None),), local=True)

    main(["now-playing", "demos"], library=FakeMusicLibrary({"demos": [demo, nameless]}))

    printed = capsys.readouterr().out.splitlines()
    assert "<noparse>Singer — Duet</noparse>" in printed[0]
    assert "<noparse>Demo Take 3</noparse>" in printed[1]


def test_empty_playlist_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    main(["now-playing", "empty"], library=FakeMusicLibrary({"empty": []}))

    assert capsys.readouterr() == ("", "")


@responses.activate
def test_reads_the_playlist_from_spotify_as_the_signed_in_user(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str], isolated_environment: Path
) -> None:
    login.app_details()
    cache = login.stored_token()
    FakeSpotify().add(PLAYLIST_ID, [track("One More Time", "Daft Punk")])

    main(["now-playing", f"https://open.spotify.com/playlist/{PLAYLIST_ID}"])

    assert cache.is_relative_to(isolated_environment)
    assert "Daft Punk — One More Time" in capsys.readouterr().out
    assert responses.calls[0].request.headers["Authorization"] == "Bearer test-token"


@responses.activate
def test_first_login_keeps_the_token_for_next_time(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str], isolated_environment: Path
) -> None:
    login.app_details()
    login.logs_in_with_browser(code="test-code")
    login.spotify_grants_token("new-token")
    FakeSpotify().add(PLAYLIST_ID, [track("One More Time", "Daft Punk")])

    main(["now-playing", PLAYLIST_ID])

    assert "client_id=test-client-id" in login.opened[0]
    assert "scope=playlist-read-private+playlist-read-collaborative" in login.opened[0]
    assert "Daft Punk — One More Time" in capsys.readouterr().out
    token = platformdirs.user_cache_path("setledger") / "token.json"
    # Compare listed names as text: a case-insensitive filesystem, or Windows paths, would match SETLEDGER/TOKEN.JSON.
    written = [
        path.relative_to(isolated_environment).as_posix() for path in isolated_environment.rglob("*") if path.is_file()
    ]
    assert written == [token.relative_to(isolated_environment).as_posix()]
    assert json.loads(token.read_text())["access_token"] == "new-token"


@needs_posix_modes
@responses.activate
def test_first_login_keeps_the_token_where_only_the_user_can_read_it(login: SpotifyLogin) -> None:
    login.app_details()
    login.logs_in_with_browser(code="test-code")
    login.spotify_grants_token("new-token")
    FakeSpotify().add(PLAYLIST_ID, [track("One More Time", "Daft Punk")])

    main(["now-playing", PLAYLIST_ID])

    token = platformdirs.user_cache_path("setledger") / "token.json"
    assert _mode(token) == 0o600
    assert _mode(token.parent) == 0o700


@needs_posix_modes
@responses.activate
def test_a_token_kept_where_others_can_read_it_is_made_private(login: SpotifyLogin) -> None:
    login.app_details()
    token = login.stored_token()
    token.chmod(0o644)
    token.parent.chmod(0o755)
    FakeSpotify().add(PLAYLIST_ID, [track("One More Time", "Daft Punk")])

    main(["now-playing", PLAYLIST_ID])

    assert _mode(token) == 0o600
    assert _mode(token.parent) == 0o700


@pytest.mark.parametrize("target", ["folder", "token"])
@responses.activate
def test_a_token_cache_that_cannot_be_made_private_is_a_source_error_naming_it(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    login.app_details()
    token = login.stored_token()
    path = token.parent if target == "folder" else token
    login.cannot_make_private(path)

    with pytest.raises(SystemExit) as exit_info:
        main(["now-playing", PLAYLIST_ID])

    assert exit_info.value.code == 1
    assert str(path) in capsys.readouterr().err
    assert len(responses.calls) == 0


@needs_posix_modes
@responses.activate
def test_a_token_cache_folder_others_can_write_to_is_a_source_error_naming_it(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str]
) -> None:
    login.app_details()
    token = login.stored_token()
    token.parent.chmod(0o777)

    with pytest.raises(SystemExit) as exit_info:
        main(["now-playing", PLAYLIST_ID])

    assert exit_info.value.code == 1
    assert str(token.parent) in capsys.readouterr().err
    assert len(responses.calls) == 0


# A symbolic link isn't followed. A hard link is the token itself as well, so it's made private before it's refused.
@pytest.mark.parametrize(("link", "mode_after"), [("symbolic", 0o644), ("hard", 0o600)])
@needs_posix_modes
@responses.activate
def test_a_token_that_is_a_link_elsewhere_is_a_source_error_and_nothing_is_written_there(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str], isolated_environment: Path, link: str, mode_after: int
) -> None:
    login.app_details()
    token = login.stored_token()
    token.parent.chmod(0o770)
    elsewhere = isolated_environment / "readable-by-others.json"
    elsewhere.write_text("{}")
    elsewhere.chmod(0o644)
    token.unlink()
    if link == "symbolic":
        token.symlink_to(elsewhere)
    else:
        token.hardlink_to(elsewhere)

    with pytest.raises(SystemExit) as exit_info:
        main(["now-playing", PLAYLIST_ID])

    assert exit_info.value.code == 1
    assert str(token) in capsys.readouterr().err
    assert elsewhere.read_text() == "{}"
    assert _mode(elsewhere) == mode_after
    assert len(responses.calls) == 0


EXIT_CODES = {
    "no playlist argument": 2,
    "invalid playlist": 2,
    "Spotify refuses": 1,
    "Spotify refuses without a reason": 1,
    "no client ID": 1,
    "no redirect URI": 1,
    "failed login": 1,
    "malformed page": 1,
    "malformed track": 1,
}


@pytest.mark.parametrize("scenario", ERROR_SCENARIOS, ids=lambda scenario: scenario.name)
@responses.activate
def test_errors_exit_with_their_code(
    scenario: ErrorScenario, login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, library = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit) as exit_info:
        main(["now-playing", *argv], library=library)

    assert exit_info.value.code == EXIT_CODES[scenario.name]
    assert "NOW PLAYING" not in capsys.readouterr().out


def test_no_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([], library=FakeMusicLibrary({}))

    assert exit_info.value.code == 2
    assert capsys.readouterr().out == ""


def test_old_command_prints_the_same_track_list_with_a_deprecation_note_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    library = FakeMusicLibrary(
        {"party": [made_up_track("One More Time", "Daft Punk"), made_up_track("D.A.N.C.E.", "Justice")]}
    )
    main(["now-playing", "party"], library=library)
    track_list = capsys.readouterr().out

    spotify_playlist(["party"], library=library)

    printed = capsys.readouterr()
    assert printed.out == track_list
    assert len(printed.err.splitlines()) == 1
    assert "setledger now-playing" in printed.err


def test_old_command_reads_the_playlist_from_its_own_arguments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["spotify-playlist", "party"])

    spotify_playlist(library=FakeMusicLibrary({"party": [made_up_track("One More Time", "Daft Punk")]}))

    assert "Daft Punk — One More Time" in capsys.readouterr().out


@pytest.mark.parametrize("scenario", ERROR_SCENARIOS, ids=lambda scenario: scenario.name)
@responses.activate
def test_old_command_errors_exit_with_their_code(
    scenario: ErrorScenario, login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, library = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit) as exit_info:
        spotify_playlist(argv, library=library)

    assert exit_info.value.code == EXIT_CODES[scenario.name]
    assert "NOW PLAYING" not in capsys.readouterr().out


def test_both_commands_are_installed() -> None:
    commands = {command.name: command.value for command in entry_points(group="console_scripts")}

    assert commands["setledger"] == "setledger.cli.main:main"
    assert commands["spotify-playlist"] == "setledger.cli.main:spotify_playlist"


def test_importing_the_domain_loads_neither_spotify_nor_the_database() -> None:
    """In a fresh process, as the tests themselves have already imported everything."""
    script = "import sys, setledger.domain; print(*sorted({'spotipy', 'sqlalchemy'} & sys.modules.keys()))"

    ran = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)

    assert ran.stdout.split() == []


def _set_library() -> FakeMusicLibrary:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("Pepsi Blues 2099.01.08"), [made_up_track("Planned Song", "Artist B")])
    return library


def test_import_asks_about_each_new_venue_name_in_the_terminal_and_stores_the_confirmed_sets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\nlater\n"))

    main(["import"], library=_set_library())

    printed = capsys.readouterr().out
    assert printed.index("DD Rock") < printed.index("Pepsi Blues")
    with open_archive() as archive:
        assert [(found.venue, found.status) for found in sets(archive, date.today())] == [("DD Rock", Status.PERFORMED)]


def test_import_asks_again_until_the_answer_is_yes_or_no(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("maybe\n\nYES\nno\nlater\n"))

    main(["import"], library=_set_library())

    assert capsys.readouterr().out.count('Is "Pepsi Blues" a standard venue name?') == 1
    with open_archive() as archive:
        assert [found.venue for found in sets(archive, date.today())] == ["DD Rock"]


def test_import_with_no_answer_stores_nothing_and_exits_with_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 1
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert sets(archive, date.today()) == []


def test_import_again_asks_nothing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    library = _set_library()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))
    main(["import"], library=library)
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    main(["import"], library=library)

    assert "?" not in capsys.readouterr().out


def test_import_resolves_an_odd_name_as_a_set_from_the_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020 Xmas"), [made_up_track("Anthem")])
    # The odd name is a set, at a venue given with spaces to spare, on a date first given wrongly, with a theme first
    # given with a bracket. Then the set's name, the venue and the theme are confirmed.
    answers = ["maybe", "Yes", "", "  DD Rock ", "24.12.2020", "2020.02.30", "2020.12.24", "(Xmas", "Xmas)", "Xmas"]
    answers += ["y", "y", "y"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    capsys.readouterr()
    with open_archive() as archive:
        assert [(found.venue, found.set_date, found.theme) for found in sets(archive, date.today())] == [
            ("DD Rock", date(2020, 12, 24), "Xmas")
        ]
        assert [(found.name, found.corrected) for found in corrected_names(archive)] == [
            ("DD Rock 24.12.2020 Xmas", "DD Rock 2020.12.24 (Xmas)")
        ]


@pytest.mark.parametrize(("answer", "asked_again"), [("n", False), ("No", False), ("later", True), ("l", True)])
def test_import_marks_an_odd_name_as_not_a_set_or_leaves_it_for_later_from_the_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], answer: str, asked_again: bool
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("Best of 2020.01-2020.06"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{answer}\n"))
    main(["import"], library=library)
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("later\n"))

    main(["import"], library=library)

    assert ("Best of 2020.01-2020.06" in capsys.readouterr().out) == asked_again


def test_import_asks_for_an_odd_names_details_again_when_the_dj_does_not_confirm_them(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020"), [made_up_track("Anthem")])
    answers = ["y", "DD Rock", "2020.12.25", "", "n", "y", "DD Rock", "2020.12.24", "", "y", "y"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    capsys.readouterr()
    with open_archive() as archive:
        assert [found.set_date for found in sets(archive, date.today())] == [date(2020, 12, 24)]


def test_import_lets_the_dj_leave_an_odd_name_for_later_after_starting_to_correct_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020"), [made_up_track("Anthem")])
    answers = ["y", "DD Rock", "2020.12.25", "", "n", "later"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    assert '"DD Rock 24.12.2020"' in capsys.readouterr().out.rsplit("Imported", 1)[1]
    with open_archive() as archive:
        assert sets(archive, date.today()) == []


def test_import_with_no_answer_to_an_odd_name_stores_nothing_and_exits_with_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nDD Rock\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == 1
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert sets(archive, date.today()) == []


def test_import_that_cannot_read_the_music_library_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=FakeMusicLibrary(error=SourceError("Spotify returned 503: Service Unavailable")))

    assert exit_info.value.code == 1
    assert "Spotify returned 503" in capsys.readouterr().err


def test_import_with_an_archive_it_cannot_open_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    archive = platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"
    archive.write_text("not a database", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 1
    assert str(archive) in capsys.readouterr().err


def test_import_stopped_at_a_prompt_stores_nothing_and_exits_as_interrupted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", Interrupted())

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 130
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert sets(archive, date.today()) == []


def test_import_stopped_while_reading_playlists_keeps_what_was_imported_and_exits_as_interrupted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = _set_library()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))
    main(["import"], library=library)
    library.error = KeyboardInterrupt()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == 130
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert len(sets(archive, date.today())) == 2


def test_import_with_a_data_folder_it_cannot_make_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    folder = platformdirs.user_data_path("setledger")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("a file where the data folder goes", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 1
    assert str(folder) in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "status"),
    [(SourceError("could not reach Spotify"), 1), (KeyboardInterrupt(), 130)],
    ids=["error", "ctrl-c"],
)
def test_import_stopped_between_set_playlists_keeps_the_sets_before_it_and_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, status: int
) -> None:
    library = _set_library()
    library.reading_errors[library.listed[-1].id] = error
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == status
    with open_archive() as archive:
        assert len(sets(archive, date.today())) == len(library.playlists()) - 1


def test_ungroup_makes_a_recording_its_own_song(monkeypatch: pytest.MonkeyPatch) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["ungroup", "2"])

    with open_archive() as archive:
        first, second = (found.tracks[0] for found in sets(archive, date.today()))
    assert isinstance(first, Recording)
    assert isinstance(second, Recording)
    assert first.song != second.song


def _anthem_grouped_with_its_radio_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)


def _one_song() -> bool:
    with open_archive() as archive:
        first, second = (found.tracks[0] for found in sets(archive, date.today()))
    assert isinstance(first, Recording)
    assert isinstance(second, Recording)
    return first.song == second.song


def test_ungroup_answered_no_leaves_the_recording_in_its_song(monkeypatch: pytest.MonkeyPatch) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["ungroup", "2"])

    assert _one_song()


def test_ungroup_with_no_answer_exits_with_an_error_and_leaves_the_recording_in_its_song(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit) as exit_info:
        main(["ungroup", "2"])

    assert exit_info.value.code == 1
    assert _one_song()


@pytest.mark.parametrize(("argv", "code"), [(["ungroup", "7"], 1), (["ungroup", "seven"], 2), (["ungroup"], 2)])
def test_ungroup_without_a_recording_the_archive_holds_exits_with_an_error(argv: list[str], code: int) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(argv)

    assert exit_info.value.code == code


def test_ungroup_with_an_archive_that_cannot_be_opened_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    with open_archive() as archive:
        path = archive.path
    path.write_text("not a database", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main(["ungroup", "1"])

    assert exit_info.value.code == 1
    assert str(path) in capsys.readouterr().err


def test_import_with_no_answer_to_a_near_miss_exits_with_an_error_and_keeps_the_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Demo", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == 1
    with open_archive() as archive:
        assert len(sets(archive, date.today())) == 2


@pytest.mark.parametrize(("argv", "answers"), [(["import"], ""), (["ungroup", "2"], "y\n"), (["restore"], "1\ny\n")])
def test_a_command_that_changes_the_archive_exits_with_an_error_while_an_import_runs(
    argv: list[str], answers: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(answers))

    with open_archive() as archive, archive.hold(), pytest.raises(SystemExit) as exit_info:
        main(argv, library=FakeMusicLibrary())

    assert exit_info.value.code == 1
    assert _one_song()


def _sets_and_backups() -> tuple[int, int]:
    with open_archive() as archive:
        return len(sets(archive, date.today())), len(backups(archive))


def test_restore_puts_back_the_backup_the_dj_chooses(monkeypatch: pytest.MonkeyPatch) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    main(["import"], library=FakeMusicLibrary())
    # The second backup is the older, made before the first import stored anything.
    monkeypatch.setattr(sys, "stdin", io.StringIO("2\ny\n"))

    main(["restore"])

    assert _sets_and_backups() == (0, 3)


def test_restore_answered_no_leaves_the_archive_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\nn\n"))

    main(["restore"])

    assert _sets_and_backups() == (2, 1)


@pytest.mark.parametrize("answers", ["", "1\n"])
def test_restore_with_no_answer_exits_with_an_error_and_leaves_the_archive_as_it_is(
    answers: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(answers))

    with pytest.raises(SystemExit) as exit_info:
        main(["restore"])

    assert exit_info.value.code == 1
    assert _sets_and_backups() == (2, 1)


def test_restore_stopped_once_the_backup_is_put_back_reports_it_as_restored(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    on_ctrl_c = signal.getsignal(signal.SIGINT)
    connect = sqlite3.connect
    pressed: list[Path] = []

    class StoppedWhileCopying(sqlite3.Connection):
        """The DJ presses Ctrl-C during a copy, which Python only notices once SQLite has finished it."""

        def backup(self, target: sqlite3.Connection, **options: Any) -> None:
            super().backup(target, **options)
            [(_, _, copied_to)] = target.execute("PRAGMA database_list").fetchall()
            if Path(copied_to).name == "archive.db":
                pressed.append(Path(copied_to))
                _thread.interrupt_main()

    monkeypatch.setattr(sqlite3, "connect", partial(connect, factory=StoppedWhileCopying))
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\ny\n"))

    main(["restore"])

    assert len(pressed) == 1
    assert "Restored" in capsys.readouterr().out
    assert _sets_and_backups() == (0, 2)
    assert signal.getsignal(signal.SIGINT) is on_ctrl_c


@pytest.mark.parametrize("answers", ["", "1\n"])
def test_restore_stopped_at_a_prompt_leaves_the_archive_as_it_is_and_exits_as_interrupted(
    answers: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", Interrupted(answers))

    with pytest.raises(SystemExit) as exit_info:
        main(["restore"])

    assert exit_info.value.code == 130
    assert _sets_and_backups() == (2, 1)


def test_restore_of_a_backup_that_cannot_be_restored_exits_with_an_error_naming_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _anthem_grouped_with_its_radio_edit(monkeypatch)
    with open_archive() as archive:
        [backup] = backups(archive)
    backup.path.write_text("not a database", encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\ny\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["restore"])

    assert exit_info.value.code == 1
    assert str(backup.path) in capsys.readouterr().err
    assert _sets_and_backups() == (2, 1)
