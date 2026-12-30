"""Spotify refusing a request, or not being reached."""

import logging

import pytest
import requests
import responses
import spotipy
from spotify_json import API
from support import PLAYLIST_ID, PLAYLISTS, PROFILE, source

from setledger.music_library import SourceError, UnreadablePlaylist


@pytest.mark.parametrize(("status", "message"), [(404, "Resource not found"), (403, "Forbidden")])
@responses.activate
def test_spotify_refusing_is_a_source_error(status: int, message: str) -> None:
    responses.get(
        f"{API}/playlists/{PLAYLIST_ID}/items", status=status, json={"error": {"status": status, "message": message}}
    )

    with pytest.raises(SourceError) as error:
        source().items(PLAYLIST_ID)

    assert str(error.value) == f"Spotify returned {status}: {message}"


def _refuse(status: int, **body: object) -> SourceError:
    """The error the Spotify adapter raises when Spotify answers the playlist's first page with this response."""
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", status=status, **body)
    with pytest.raises(SourceError) as error:
        source().items(PLAYLIST_ID)
    return error.value


# Each is how Spotify answers, and the reason the error gives after the HTTP status.
REFUSALS = {
    "message on several lines": (400, {"json": {"error": {"message": "line one\nline two"}}}, "line one line two"),
    "message padded with whitespace": (400, {"json": {"error": {"message": "  Bad   request \t"}}}, "Bad request"),
    "plain text body": (400, {"body": "Service Unavailable"}, "Service Unavailable"),
    "text body on several lines": (400, {"body": "Try again\r\nlater"}, "Try again later"),
    "empty message": (404, {"json": {"error": {"status": 404, "message": ""}}}, "Not Found"),
    "blank message": (404, {"json": {"error": {"status": 404, "message": " \n "}}}, "Not Found"),
    "no message": (404, {"json": {"error": {"status": 404}}}, "Not Found"),
    "no error": (403, {"json": {}}, "Forbidden"),
    "error not an object": (401, {"json": {"error": "invalid_token"}}, "Unauthorized"),
    "null error": (401, {"json": {"error": None}}, "Unauthorized"),
    "body a list": (400, {"json": []}, "Bad Request"),
    "error not an object and an unknown status": (599, {"json": {"error": "oops"}}, "no reason given"),
    "empty body": (401, {"body": ""}, "Unauthorized"),
    "HTML page": (400, {"body": "<html>\n<body>Bad gateway</body>\n</html>"}, "Bad Request"),
    "no reason and an unknown status": (599, {"body": ""}, "no reason given"),
    "server error, retried": (503, {"body": "Service Unavailable"}, "Max Retries"),
}


@pytest.mark.parametrize(("status", "body", "reason"), REFUSALS.values(), ids=REFUSALS.keys())
@responses.activate
def test_spotify_refusing_gives_a_one_line_reason(status: int, body: dict[str, object], reason: str) -> None:
    error = _refuse(status, **body)

    assert str(error).endswith(f": {reason}")


@responses.activate
def test_spotify_refusing_does_not_repeat_the_request_url() -> None:
    error = _refuse(404, json={"error": {"status": 404}})

    assert "api.spotify.com" not in str(error)
    assert PLAYLIST_ID not in str(error)


@responses.activate
def test_spotify_refusing_keeps_spotipys_error_as_the_cause() -> None:
    error = _refuse(404, json={"error": {"status": 404, "message": "Resource not found"}})

    assert isinstance(error.__cause__, spotipy.SpotifyException)


@responses.activate
def test_spotify_refusing_with_an_error_that_is_not_an_object_keeps_the_http_error_as_the_cause() -> None:
    error = _refuse(401, json={"error": "invalid_token"})

    assert isinstance(error.__cause__, requests.HTTPError)


@responses.activate
def test_an_attribute_error_that_is_not_a_refusal_is_not_hidden() -> None:
    bug = AttributeError("a bug, not a refusal")
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", body=bug)

    with pytest.raises(AttributeError) as error:
        source().items(PLAYLIST_ID)

    assert error.value is bug


@responses.activate
def test_a_playlist_spotify_does_not_find_is_an_unreadable_playlist() -> None:
    error = _refuse(404, json={"error": {"status": 404, "message": "Resource not found"}})

    assert isinstance(error, UnreadablePlaylist)


@responses.activate
def test_a_playlist_spotify_does_not_find_with_an_error_that_is_not_an_object_is_an_unreadable_playlist() -> None:
    error = _refuse(404, json={"error": "not found"})

    assert isinstance(error, UnreadablePlaylist)


@pytest.mark.parametrize("status", [401, 403, 503])
@responses.activate
def test_spotify_refusing_for_another_reason_is_not_about_the_playlist(status: int) -> None:
    error = _refuse(status, json={"error": {"status": status, "message": "Refused"}})

    assert not isinstance(error, UnreadablePlaylist)


@responses.activate
def test_not_reaching_spotify_for_a_playlist_is_not_about_the_playlist() -> None:
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", body=requests.ConnectionError("network is unreachable"))

    with pytest.raises(SourceError) as error:
        source().items(PLAYLIST_ID)

    assert not isinstance(error.value, UnreadablePlaylist)


@responses.activate
def test_not_reaching_spotify_is_a_source_error() -> None:
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", body=requests.ConnectionError("network is unreachable"))

    with pytest.raises(SourceError, match="could not reach Spotify"):
        source().items(PLAYLIST_ID)


@responses.activate
def test_spotify_refusing_prints_nothing_itself(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Outside pytest the root logger has no handlers, so Python's last-resort handler would print spotipy's log.
    monkeypatch.setattr(logging.root, "handlers", [])
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", status=404, json={"error": {"message": "Resource not found"}})

    with pytest.raises(SourceError):
        source().items(PLAYLIST_ID)

    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("url", [PROFILE, PLAYLISTS], ids=["profile", "playlists"])
@responses.activate
def test_spotify_refusing_to_list_playlists_is_a_source_error(url: str) -> None:
    for answered in (PROFILE, PLAYLISTS):
        if answered == url:
            responses.get(url, status=403, json={"error": {"status": 403, "message": "Forbidden"}})
        else:
            responses.get(answered, json={"id": "dj"} if answered == PROFILE else {"items": [], "next": None})

    with pytest.raises(SourceError) as error:
        source().playlists()

    assert str(error.value) == "Spotify returned 403: Forbidden"


@responses.activate
def test_not_reaching_spotify_to_list_playlists_is_a_source_error() -> None:
    responses.get(PROFILE, body=requests.ConnectionError("network is unreachable"))

    with pytest.raises(SourceError, match="could not reach Spotify"):
        source().playlists()
