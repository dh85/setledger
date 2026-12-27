import logging

import pytest
import requests
import responses
import spotipy
from spotify_json import API, FakeSpotify, episode, page, serve_pages, track, track_entry
from support import PLAYLIST_ID

from spotify_playlist import InvalidPlaylist, SourceError, Track
from spotify_playlist.spotify import SpotifyPlaylistSource


def source() -> SpotifyPlaylistSource:
    return SpotifyPlaylistSource(spotipy.Spotify(auth="test-token", retries=0))


def serve(*items: dict[str, object] | None) -> None:
    FakeSpotify().add(PLAYLIST_ID, items)


@responses.activate
def test_reads_a_playlists_tracks() -> None:
    serve(track("One More Time", "Daft Punk"), track("D.A.N.C.E.", "Justice"))

    assert source().tracks(PLAYLIST_ID) == [
        Track(artists=("Daft Punk",), title="One More Time"),
        Track(artists=("Justice",), title="D.A.N.C.E."),
    ]


@responses.activate
def test_reads_every_page() -> None:
    serve(*[track(f"Song {number}", "Artist") for number in range(50)], track("Last Song", "Artist"))

    tracks = source().tracks(PLAYLIST_ID)

    assert len(tracks) == 51
    assert tracks[-1].title == "Last Song"


@responses.activate
def test_an_empty_page_with_a_continuation_is_not_the_end() -> None:
    serve_pages(
        PLAYLIST_ID,
        {"items": [], "next": f"{API}/playlists/{PLAYLIST_ID}/items?offset=50&limit=50"},
        {"items": [{"item": track("One More Time", "Daft Punk")}], "next": None},
    )

    assert [found.title for found in source().tracks(PLAYLIST_ID)] == ["One More Time"]


@responses.activate
def test_an_empty_playlist_has_no_tracks() -> None:
    serve()

    assert source().tracks(PLAYLIST_ID) == []


MALFORMED_PAGES = {
    "not JSON": "<html>Service Unavailable</html>",
    "not a mapping": [],
    "no items": {"next": None},
    "items not a list": {"items": {}, "next": None},
    "no next": {"items": []},
    "empty next": {"items": [], "next": ""},
    "next not a string": {"items": [], "next": 50},
    "next on another host": {"items": [], "next": "https://example.com/v1/playlists/x/items?offset=50"},
    "next on a look-alike host": {"items": [], "next": "https://api.spotify.com.example.com/v1/items?offset=50"},
    "next over http": {"items": [], "next": f"http://api.spotify.com/v1/playlists/{PLAYLIST_ID}/items?offset=50"},
    "next outside the API": {"items": [], "next": "https://api.spotify.com/v2/playlists/x/items?offset=50"},
}


@pytest.mark.parametrize("body", MALFORMED_PAGES.values(), ids=MALFORMED_PAGES.keys())
@responses.activate
def test_a_malformed_first_page_is_a_source_error(body: object) -> None:
    serve_pages(PLAYLIST_ID, body)

    with pytest.raises(SourceError) as error:
        source().tracks(PLAYLIST_ID)

    assert str(error.value) == "Spotify sent a playlist page in an unexpected shape"
    assert len(responses.calls) == 1


@pytest.mark.parametrize("body", MALFORMED_PAGES.values(), ids=MALFORMED_PAGES.keys())
@responses.activate
def test_a_malformed_later_page_is_a_source_error(body: object) -> None:
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(PLAYLIST_ID, first, body)

    with pytest.raises(SourceError) as error:
        source().tracks(PLAYLIST_ID)

    assert str(error.value) == "Spotify sent a playlist page in an unexpected shape"
    assert len(responses.calls) == 2


def _track_with(**fields: object) -> dict[str, object]:
    """A track's entry with some fields changed. A field given as MISSING is left out."""
    item = track("One More Time", "Daft Punk") | fields
    return {"item": {key: value for key, value in item.items() if value is not MISSING}}


MISSING = object()

# Each is one playlist entry, and the field of its item that the error names.
MALFORMED_ITEMS = {
    "entry not a mapping": ([], "item"),
    "no item": ({"is_local": False}, "item"),
    "item not a mapping": ({"item": "One More Time"}, "item"),
    "no type": (_track_with(type=MISSING), "type"),
    "type not a string": (_track_with(type=1), "type"),
    "no title": (_track_with(name=MISSING), "name"),
    "null title": (_track_with(name=None), "name"),
    "title not a string": (_track_with(name=7), "name"),
    "no artists": (_track_with(artists=MISSING), "artists"),
    "artists not a list": (_track_with(artists={"name": "Daft Punk"}), "artists"),
    "artist not a mapping": (_track_with(artists=["Daft Punk"]), "artists[0]"),
    "artist with no name": (_track_with(artists=[{"type": "artist"}]), "artists[0].name"),
    "artist name not a string": (_track_with(artists=[{"name": 7}]), "artists[0].name"),
    "later artist malformed": (_track_with(artists=[{"name": "Daft Punk"}, {"name": ["Justice"]}]), "artists[1].name"),
}


@pytest.mark.parametrize(("entry", "field"), MALFORMED_ITEMS.values(), ids=MALFORMED_ITEMS.keys())
@responses.activate
def test_a_malformed_item_is_a_source_error_naming_its_position_and_field(entry: object, field: str) -> None:
    serve_pages(PLAYLIST_ID, {"items": [track_entry("Intro"), entry], "next": None})

    with pytest.raises(SourceError) as error:
        source().tracks(PLAYLIST_ID)

    assert "item 2 " in str(error.value)
    assert str(error.value).endswith(f": {field}")


@pytest.mark.parametrize(("entry", "field"), MALFORMED_ITEMS.values(), ids=MALFORMED_ITEMS.keys())
@responses.activate
def test_a_malformed_item_on_a_later_page_is_a_source_error(entry: object, field: str) -> None:
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(PLAYLIST_ID, first, {"items": [entry], "next": None})

    with pytest.raises(SourceError) as error:
        source().tracks(PLAYLIST_ID)

    assert "item 51 " in str(error.value)
    assert str(error.value).endswith(f": {field}")


@responses.activate
def test_a_malformed_item_error_does_not_repeat_spotifys_data() -> None:
    serve_pages(PLAYLIST_ID, {"items": [_track_with(name=["Secret Title"])], "next": None})

    with pytest.raises(SourceError) as error:
        source().tracks(PLAYLIST_ID)

    assert "Secret Title" not in str(error.value)


@responses.activate
def test_ignores_fields_it_does_not_read() -> None:
    entry = {"added_at": "2026-01-01T00:00:00Z", "is_local": False, "added_by": {"id": "dj"}}
    artist = {
        "name": "Daft Punk",
        "type": "artist",
        "id": "4tZwfgrHOc3mvqYlEYSvVi",
        "uri": "spotify:artist:4tZwfgrHOc3mvqYlEYSvVi",
    }
    item = track("One More Time") | {"artists": [artist], "duration_ms": 320357, "album": {"name": "Discovery"}}
    serve_pages(PLAYLIST_ID, {"items": [entry | {"item": item}], "next": None})

    assert source().tracks(PLAYLIST_ID) == [Track(artists=("Daft Punk",), title="One More Time")]


@responses.activate
def test_leaves_out_other_kinds_of_item_without_reading_them() -> None:
    serve_pages(
        PLAYLIST_ID,
        {"items": [{"item": {"type": "episode"}}, {"item": {"type": "audiobook"}}, track_entry("Song")], "next": None},
    )

    assert [found.title for found in source().tracks(PLAYLIST_ID)] == ["Song"]


@responses.activate
def test_keeps_a_track_with_an_empty_title() -> None:
    serve(track("", "Daft Punk"))

    assert source().tracks(PLAYLIST_ID) == [Track(artists=("Daft Punk",), title="")]


@responses.activate
def test_leaves_out_artists_with_an_empty_name() -> None:
    serve(track("Duet", "", "Singer", is_local=True))

    assert source().tracks(PLAYLIST_ID)[0].artists == ("Singer",)


@responses.activate
def test_leaves_out_episodes() -> None:
    serve(episode("Episode 1"), track("One More Time", "Daft Punk"))

    assert [found.title for found in source().tracks(PLAYLIST_ID)] == ["One More Time"]


@responses.activate
def test_leaves_out_unavailable_items() -> None:
    serve(None, track("One More Time", "Daft Punk"))

    assert [found.title for found in source().tracks(PLAYLIST_ID)] == ["One More Time"]


@responses.activate
def test_keeps_local_files() -> None:
    serve(track("Demo Take 3", "My Band", is_local=True))

    assert source().tracks(PLAYLIST_ID) == [Track(artists=("My Band",), title="Demo Take 3")]


@responses.activate
def test_leaves_out_artists_with_no_name() -> None:
    serve(track("Demo Take 3", None, is_local=True), track("Duet", None, "Singer", is_local=True))

    assert [found.artists for found in source().tracks(PLAYLIST_ID)] == [(), ("Singer",)]


@responses.activate
def test_keeps_every_artist_in_spotifys_order() -> None:
    serve(track("Get Lucky", "Daft Punk", "Pharrell Williams", "Nile Rodgers"))

    assert source().tracks(PLAYLIST_ID)[0].artists == ("Daft Punk", "Pharrell Williams", "Nile Rodgers")


@pytest.mark.parametrize(
    "playlist",
    [
        PLAYLIST_ID,
        f"spotify:playlist:{PLAYLIST_ID}",
        f"https://open.spotify.com/playlist/{PLAYLIST_ID}",
        f"https://open.spotify.com/playlist/{PLAYLIST_ID}?si=0123456789abcdef",
        f"https://open.spotify.com/intl-de/playlist/{PLAYLIST_ID}",
    ],
)
@responses.activate
def test_names_a_playlist_by_url_uri_or_id(playlist: str) -> None:
    serve(track("One More Time", "Daft Punk"))

    assert [found.title for found in source().tracks(playlist)] == ["One More Time"]


@pytest.mark.parametrize(
    "playlist",
    [
        "",
        "not a playlist",
        f"spotify:album:{PLAYLIST_ID}",
        f"https://open.spotify.com/album/{PLAYLIST_ID}",
        f"https://example.com/playlist/{PLAYLIST_ID}",
    ],
)
@responses.activate
def test_anything_else_is_an_invalid_playlist(playlist: str) -> None:
    with pytest.raises(InvalidPlaylist, match="not a playlist URL, URI or ID"):
        source().tracks(playlist)

    assert len(responses.calls) == 0


@pytest.mark.parametrize(("status", "message"), [(404, "Resource not found"), (403, "Forbidden")])
@responses.activate
def test_spotify_refusing_is_a_source_error(status: int, message: str) -> None:
    responses.get(
        f"{API}/playlists/{PLAYLIST_ID}/items", status=status, json={"error": {"status": status, "message": message}}
    )

    with pytest.raises(SourceError) as error:
        source().tracks(PLAYLIST_ID)

    assert str(error.value) == f"Spotify returned {status}: {message}"


def _refuse(status: int, **body: object) -> SourceError:
    """The error the Spotify adapter raises when Spotify answers the playlist's first page with this response."""
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", status=status, **body)
    with pytest.raises(SourceError) as error:
        source().tracks(PLAYLIST_ID)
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
        source().tracks(PLAYLIST_ID)

    assert error.value is bug


@responses.activate
def test_not_reaching_spotify_is_a_source_error() -> None:
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", body=requests.ConnectionError("network is unreachable"))

    with pytest.raises(SourceError, match="could not reach Spotify"):
        source().tracks(PLAYLIST_ID)


@responses.activate
def test_spotify_refusing_prints_nothing_itself(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Outside pytest the root logger has no handlers, so Python's last-resort handler would print spotipy's log.
    monkeypatch.setattr(logging.root, "handlers", [])
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", status=404, json={"error": {"message": "Resource not found"}})

    with pytest.raises(SourceError):
        source().tracks(PLAYLIST_ID)

    assert capsys.readouterr().err == ""
