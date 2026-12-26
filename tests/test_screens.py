import io
import sys
import webbrowser

import pytest
import responses
from support import FakePlaylistSource

from spotify_playlist import InvalidPlaylist, SourceError, Track, main


def test_usage_without_a_playlist(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main([])

    assert capsys.readouterr().err == (
        "usage: spotify-playlist [-h] playlist\n"
        "spotify-playlist: error: the following arguments are required: playlist\n"
    )


def test_now_playing_line_for_a_track(capsys: pytest.CaptureFixture[str]) -> None:
    source = FakePlaylistSource({"party": [Track(artists=("Daft Punk",), title="One More Time")]})

    main(["party"], source=source)

    assert capsys.readouterr().out == (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        "<color=#D47FAA><noparse>Daft Punk — One More Time</noparse></color>\n"
    )


def test_now_playing_line_lists_every_artist(capsys: pytest.CaptureFixture[str]) -> None:
    track = Track(artists=("Daft Punk", "Pharrell Williams", "Nile Rodgers"), title="Get Lucky")

    main(["party"], source=FakePlaylistSource({"party": [track]}))

    assert "<noparse>Daft Punk, Pharrell Williams, Nile Rodgers — Get Lucky</noparse>" in capsys.readouterr().out


def test_now_playing_line_for_a_track_with_no_artists(capsys: pytest.CaptureFixture[str]) -> None:
    main(["demos"], source=FakePlaylistSource({"demos": [Track(artists=(), title="Demo Take 3")]}))

    assert "<color=#D47FAA><noparse>Demo Take 3</noparse></color>\n" in capsys.readouterr().out


def test_now_playing_line_keeps_tags_in_a_title_as_text(capsys: pytest.CaptureFixture[str]) -> None:
    track = Track(artists=("Artist",), title="Song</noparse><size=400%>Big")

    main(["party"], source=FakePlaylistSource({"party": [track]}))

    # A zero-width space after each "<" stops it closing <noparse> or starting a tag.
    assert "<noparse>Artist — Song<\u200b/noparse><\u200bsize=400%>Big</noparse>" in capsys.readouterr().out


def test_now_playing_line_keeps_a_title_with_line_breaks_on_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    track = Track(artists=("Artist",), title="Real Song\nForged\r\nLine\u2028Next\u2029End")

    main(["party"], source=FakePlaylistSource({"party": [track]}))

    assert capsys.readouterr().out == (
        '<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • '
        "<color=#D47FAA><noparse>Artist — Real Song Forged  Line Next End</noparse></color>\n"
    )


def test_invalid_playlist_error(capsys: pytest.CaptureFixture[str]) -> None:
    source = FakePlaylistSource({}, error=InvalidPlaylist("not a playlist URL, URI or ID: nope"))

    with pytest.raises(SystemExit):
        main(["nope"], source=source)

    assert capsys.readouterr().err == (
        "usage: spotify-playlist [-h] playlist\nspotify-playlist: error: not a playlist URL, URI or ID: nope\n"
    )


def test_source_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["gone"], source=FakePlaylistSource({}, error=SourceError("Resource not found")))

    assert capsys.readouterr().err == "spotify-playlist: error: Resource not found\n"


@responses.activate
def test_failed_login_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SPOTIPY_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("SPOTIPY_REDIRECT_URI", "https://example.com/callback")
    monkeypatch.setattr(webbrowser, "open", lambda *_, **__: True)
    monkeypatch.setattr(sys, "stdin", io.StringIO("https://example.com/callback?code=stale-code\n"))
    responses.post(
        "https://accounts.spotify.com/api/token",
        status=400,
        json={"error": "invalid_grant", "error_description": "Invalid authorization code"},
    )

    with pytest.raises(SystemExit):
        main(["37i9dQZF1DXcBWIGoYBM5M"])

    assert (
        capsys.readouterr().err == "spotify-playlist: error: could not log in to Spotify: Invalid authorization code\n"
    )


def test_missing_app_details_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SPOTIPY_REDIRECT_URI", "https://example.com/callback")

    with pytest.raises(SystemExit):
        main(["37i9dQZF1DXcBWIGoYBM5M"])

    assert capsys.readouterr().err == "spotify-playlist: error: set SPOTIPY_CLIENT_ID to your Spotify app's details\n"
