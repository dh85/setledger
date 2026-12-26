import io
import json
import os
import sys
import time
import webbrowser
from pathlib import Path

import platformdirs
import pytest
import responses
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from spotify_json import API, page, track
from support import FakePlaylistSource

from spotify_playlist import InvalidPlaylist, SourceError, Track, main

# Any text at all: Spotify titles and local-file names aren't checked, and can hold line breaks or tags.
names = st.text(min_size=1) | st.sampled_from(["</noparse>", "</NOPARSE >", "\n", "\r\n", "\u2028", "<b>"])
tracks = st.builds(Track, artists=st.lists(names, max_size=3).map(tuple), title=names)


def test_without_a_playlist_it_exits_with_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([])

    assert exit_info.value.code == 2
    assert "playlist" in capsys.readouterr().err


# capsys is shared by every example, so each one clears it first.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(tracks, max_size=5))
def test_track_list_has_one_line_per_track_in_playlist_order(
    capsys: pytest.CaptureFixture[str], playlist: list[Track]
) -> None:
    capsys.readouterr()

    # Number the titles, to check the order without depending on how they're shown.
    numbered = [Track(found.artists, f"#{index} {found.title}") for index, found in enumerate(playlist)]

    main(["party"], source=FakePlaylistSource({"party": numbered}))

    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == len(playlist)
    for index, line in enumerate(printed):
        assert f"#{index} " in line
        assert line.count("</noparse>") == 1


def test_empty_playlist_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    main(["empty"], source=FakePlaylistSource({"empty": []}))

    assert capsys.readouterr() == ("", "")


def test_invalid_playlist_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    source = FakePlaylistSource({}, error=InvalidPlaylist("not a playlist URL, URI or ID: nope"))

    with pytest.raises(SystemExit) as exit_info:
        main(["nope"], source=source)

    assert exit_info.value.code == 2
    assert "nope" in capsys.readouterr().err


def test_spotify_refusing_exits_with_error(capsys: pytest.CaptureFixture[str]) -> None:
    source = FakePlaylistSource({}, error=SourceError("Resource not found"))

    with pytest.raises(SystemExit) as exit_info:
        main(["gone"], source=source)

    assert exit_info.value.code == 1
    assert "Resource not found" in capsys.readouterr().err


PLAYLIST_ID = "37i9dQZF1DXcBWIGoYBM5M"
SCOPE = "playlist-read-private playlist-read-collaborative"


def sign_in(monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set the app's details and store a valid token where the app caches it, as if the user had logged in."""
    monkeypatch.setenv("SPOTIPY_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("SPOTIPY_REDIRECT_URI", "https://example.com/callback")
    cache = platformdirs.user_cache_path("spotify-playlist") / "token.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    token = {"access_token": "test-token", "token_type": "Bearer", "expires_in": 3600, "scope": SCOPE}
    cache.write_text(json.dumps(token | {"refresh_token": "refresh", "expires_at": int(time.time()) + 3600}))
    return cache


@responses.activate
def test_reads_the_playlist_from_spotify_as_the_signed_in_user(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_environment: Path
) -> None:
    cache = sign_in(monkeypatch)
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", json=page(PLAYLIST_ID, [track("One More Time", "Daft Punk")]))

    main([f"https://open.spotify.com/playlist/{PLAYLIST_ID}"])

    assert cache.is_relative_to(isolated_environment)
    assert "Daft Punk — One More Time" in capsys.readouterr().out
    assert responses.calls[0].request.headers["Authorization"] == "Bearer test-token"


@pytest.mark.parametrize("variable", ["SPOTIPY_CLIENT_ID", "SPOTIPY_REDIRECT_URI"])
def test_missing_app_details_exit_with_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], variable: str
) -> None:
    sign_in(monkeypatch)
    monkeypatch.delenv(variable)

    with pytest.raises(SystemExit) as exit_info:
        main([PLAYLIST_ID])

    assert exit_info.value.code == 1
    assert variable in capsys.readouterr().err


@responses.activate
def test_first_login_keeps_the_token_for_next_time(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SPOTIPY_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("SPOTIPY_REDIRECT_URI", "https://example.com/callback")
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *_, **__: opened.append(url) or True)
    # The user pastes the URL Spotify redirected them to.
    monkeypatch.setattr(sys, "stdin", io.StringIO("https://example.com/callback?code=test-code\n"))
    token = {"access_token": "new-token", "token_type": "Bearer", "expires_in": 3600, "scope": SCOPE}
    responses.post("https://accounts.spotify.com/api/token", json=token | {"refresh_token": "refresh"})
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", json=page(PLAYLIST_ID, [track("One More Time", "Daft Punk")]))

    main([PLAYLIST_ID])

    assert "client_id=test-client-id" in opened[0]
    assert "scope=playlist-read-private+playlist-read-collaborative" in opened[0]
    assert "Daft Punk — One More Time" in capsys.readouterr().out
    folder = platformdirs.user_cache_path("spotify-playlist")
    # Compare listed names: a case-insensitive filesystem would find SPOTIFY-PLAYLIST/TOKEN.JSON by these paths.
    assert "spotify-playlist" in os.listdir(folder.parent)
    assert os.listdir(folder) == ["token.json"]
    assert json.loads((folder / "token.json").read_text())["access_token"] == "new-token"


@responses.activate
def test_failed_login_exits_with_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SPOTIPY_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("SPOTIPY_REDIRECT_URI", "https://example.com/callback")
    monkeypatch.setattr(webbrowser, "open", lambda *_, **__: True)
    monkeypatch.setattr(sys, "stdin", io.StringIO("https://example.com/callback?code=stale-code\n"))
    responses.post(
        "https://accounts.spotify.com/api/token",
        status=400,
        json={"error": "invalid_grant", "error_description": "Invalid authorization code"},
    )

    with pytest.raises(SystemExit) as exit_info:
        main([PLAYLIST_ID])

    assert exit_info.value.code == 1
    assert "Invalid authorization code" in capsys.readouterr().err
