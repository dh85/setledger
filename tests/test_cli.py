import json
import stat
import sys
from importlib.metadata import entry_points
from pathlib import Path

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
    FakePlaylistSource,
    SpotifyLogin,
    needs_posix_modes,
)

from setledger import Track, main, spotify_playlist

# Any text at all: Spotify titles and local-file names aren't checked, and can hold line breaks or tags.
names = st.text(min_size=1) | st.sampled_from(["</noparse>", "</NOPARSE >", "\n", "\r\n", "\u2028", "<b>"])
tracks = st.builds(Track, artists=st.lists(names, max_size=3).map(tuple), title=names)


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
    numbered = [Track(found.artists, f"#{index} {found.title}") for index, found in enumerate(playlist)]

    main(["now-playing", "party"], source=FakePlaylistSource({"party": numbered}))

    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == len(playlist)
    for index, line in enumerate(printed):
        assert f"#{index} " in line
        assert line.count("</noparse>") == 1


def test_empty_playlist_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    main(["now-playing", "empty"], source=FakePlaylistSource({"empty": []}))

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
    argv, source = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit) as exit_info:
        main(["now-playing", *argv], source=source)

    assert exit_info.value.code == EXIT_CODES[scenario.name]
    assert "NOW PLAYING" not in capsys.readouterr().out


def test_no_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([], source=FakePlaylistSource({}))

    assert exit_info.value.code == 2
    assert capsys.readouterr().out == ""


def test_old_command_prints_the_same_track_list_with_a_deprecation_note_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = FakePlaylistSource({"party": [Track(("Daft Punk",), "One More Time"), Track(("Justice",), "D.A.N.C.E.")]})
    main(["now-playing", "party"], source=source)
    track_list = capsys.readouterr().out

    spotify_playlist(["party"], source=source)

    printed = capsys.readouterr()
    assert printed.out == track_list
    assert len(printed.err.splitlines()) == 1
    assert "setledger now-playing" in printed.err


def test_old_command_reads_the_playlist_from_its_own_arguments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["spotify-playlist", "party"])

    spotify_playlist(source=FakePlaylistSource({"party": [Track(("Daft Punk",), "One More Time")]}))

    assert "Daft Punk — One More Time" in capsys.readouterr().out


@pytest.mark.parametrize("scenario", ERROR_SCENARIOS, ids=lambda scenario: scenario.name)
@responses.activate
def test_old_command_errors_exit_with_their_code(
    scenario: ErrorScenario, login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, source = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit) as exit_info:
        spotify_playlist(argv, source=source)

    assert exit_info.value.code == EXIT_CODES[scenario.name]
    assert "NOW PLAYING" not in capsys.readouterr().out


def test_both_commands_are_installed() -> None:
    commands = {command.name: command.value for command in entry_points(group="console_scripts")}

    assert commands["setledger"] == "setledger:main"
    assert commands["spotify-playlist"] == "setledger:spotify_playlist"
