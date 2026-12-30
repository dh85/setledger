"""Logging in to Spotify from the command line, and keeping the token private."""

import json
import stat
from pathlib import Path

import platformdirs
import pytest
import responses
from spotify_json import FakeSpotify, track
from support import (
    PLAYLIST_ID,
    SpotifyLogin,
    needs_posix_modes,
)

from setledger.cli.main import main


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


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
