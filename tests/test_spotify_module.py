import logging

import pytest
import requests
import responses
import spotipy
from spotify_json import API, FakeSpotify, episode, page, serve_pages, track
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
