from pathlib import Path

import pytest
import responses
from support import ERROR_SCENARIOS, PLAYLIST_ID, ErrorScenario, FakePlaylistSource, SpotifyLogin, needs_posix_modes

from spotify_playlist import Track, main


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


USAGE = "usage: spotify-playlist [-h] playlist\n"
MESSAGES = {
    "no playlist argument": USAGE + "spotify-playlist: error: the following arguments are required: playlist\n",
    "invalid playlist": USAGE + "spotify-playlist: error: not a playlist URL, URI or ID: nope\n",
    "Spotify refuses": "spotify-playlist: error: Spotify returned 404: Resource not found\n",
    "Spotify refuses without a reason": "spotify-playlist: error: Spotify returned 404: Not Found\n",
    "no client ID": "spotify-playlist: error: set SPOTIPY_CLIENT_ID to your Spotify app's details\n",
    "no redirect URI": "spotify-playlist: error: set SPOTIPY_REDIRECT_URI to your Spotify app's details\n",
    "failed login": "spotify-playlist: error: could not log in to Spotify: Invalid authorization code\n",
    "malformed page": "spotify-playlist: error: Spotify sent a playlist page in an unexpected shape\n",
    "malformed track": "spotify-playlist: error: Spotify sent playlist item 51 in an unexpected shape: artists\n",
}


@pytest.mark.parametrize("scenario", ERROR_SCENARIOS, ids=lambda scenario: scenario.name)
@responses.activate
def test_error_messages(
    scenario: ErrorScenario, login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, source = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit):
        main(argv, source=source)

    assert capsys.readouterr().err == MESSAGES[scenario.name]


@responses.activate
def test_error_message_for_a_token_cache_that_cannot_be_made_private(
    login: SpotifyLogin, capsys: pytest.CaptureFixture[str]
) -> None:
    login.app_details()
    token = login.stored_token()
    login.cannot_make_private(token)

    with pytest.raises(SystemExit):
        main([PLAYLIST_ID])

    assert capsys.readouterr().err == (
        f"spotify-playlist: error: could not keep the Spotify token private: {token}: Operation not permitted\n"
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
        main([PLAYLIST_ID])

    assert capsys.readouterr().err == (
        f"spotify-playlist: error: could not keep the Spotify token private: {token.parent}, writable by another user\n"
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
        main([PLAYLIST_ID])

    assert capsys.readouterr().err == (
        f"spotify-playlist: error: could not keep the Spotify token private: {token} is a link to another file\n"
    )
