import logging

import pytest
import requests
import responses
import spotipy
from spotify_json import API, FakeSpotify, episode, page, pages, serve_answers, serve_pages, track, track_entry
from support import PLAYLIST_ID

from setledger.music_library import (
    Artist,
    Episode,
    InvalidPlaylist,
    Item,
    Playlist,
    SourceError,
    Track,
    UnavailableItem,
    UnreadableListing,
    UnreadablePlaylist,
)
from setledger.spotify import SpotifyMusicLibrary


def source() -> SpotifyMusicLibrary:
    return SpotifyMusicLibrary(spotipy.Spotify(auth="test-token", retries=0))


def serve(*items: dict[str, object] | None) -> None:
    FakeSpotify().add(PLAYLIST_ID, items)


def titles(items: list[Item]) -> list[str]:
    return [item.title for item in items if isinstance(item, Track)]


@responses.activate
def test_reads_a_playlists_tracks() -> None:
    serve(track("One More Time", "Daft Punk"), track("D.A.N.C.E.", "Justice"))

    assert titles(source().items(PLAYLIST_ID)) == ["One More Time", "D.A.N.C.E."]


@responses.activate
def test_reads_every_page() -> None:
    serve(*[track(f"Song {number}", "Artist") for number in range(50)], track("Last Song", "Artist"))

    items = source().items(PLAYLIST_ID)

    assert len(items) == 51
    assert titles(items)[-1] == "Last Song"


@responses.activate
def test_an_empty_page_with_a_continuation_is_not_the_end() -> None:
    serve_pages(
        PLAYLIST_ID,
        {"items": [], "next": f"{API}/playlists/{PLAYLIST_ID}/items?offset=50&limit=50"},
        {"items": [{"item": track("One More Time", "Daft Punk")}], "next": None},
    )

    assert titles(source().items(PLAYLIST_ID)) == ["One More Time"]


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
def test_a_malformed_first_page_is_an_unreadable_playlist(body: object) -> None:
    serve_pages(PLAYLIST_ID, body)

    with pytest.raises(UnreadablePlaylist) as error:
        source().items(PLAYLIST_ID)

    assert str(error.value) == "Spotify sent a playlist page in an unexpected shape"
    assert len(responses.calls) == 1


@pytest.mark.parametrize("body", MALFORMED_PAGES.values(), ids=MALFORMED_PAGES.keys())
@responses.activate
def test_a_malformed_later_page_is_an_unreadable_playlist(body: object) -> None:
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(PLAYLIST_ID, first, body)

    with pytest.raises(UnreadablePlaylist) as error:
        source().items(PLAYLIST_ID)

    assert str(error.value) == "Spotify sent a playlist page in an unexpected shape"
    assert len(responses.calls) == 2


MISSING = object()


def _with(item: dict[str, object], **fields: object) -> dict[str, object]:
    """The item with some fields changed. A field given as MISSING is left out."""
    return {key: value for key, value in (item | fields).items() if value is not MISSING}


def _track_item(**fields: object) -> dict[str, object]:
    """A track with some fields changed. A field given as MISSING is left out."""
    return _with(track("One More Time", "Daft Punk"), **fields)


def _track_with(**fields: object) -> dict[str, object]:
    """A track's entry with some fields changed. A field given as MISSING is left out."""
    return {"item": _track_item(**fields)}


def _local_item(**fields: object) -> dict[str, object]:
    """A local file with some fields changed. A field given as MISSING is left out."""
    return _with(track("Demo Take 3", "My Band", is_local=True), **fields)


def _local_with(**fields: object) -> dict[str, object]:
    """A local file's entry with some fields changed. A field given as MISSING is left out."""
    return {"item": _local_item(**fields)}


DAFT_PUNK = {"name": "Daft Punk", "id": "artist1"}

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
    "artist with no name": (_track_with(artists=[{"id": "artist1"}]), "artists[0].name"),
    "artist name not a string": (_track_with(artists=[{"name": 7, "id": "artist1"}]), "artists[0].name"),
    "later artist malformed": (_track_with(artists=[DAFT_PUNK, {"name": ["Justice"], "id": "a2"}]), "artists[1].name"),
    "artist ID not a string": (_track_with(artists=[{"name": "Daft Punk", "id": 7}]), "artists[0].id"),
    "is_local not a boolean": (_track_with(is_local="false"), "is_local"),
    "ID not a string": (_track_with(id=7), "id"),
    "local file ID not a string": (_local_with(id=7), "id"),
    "duration not a number": (_track_with(duration_ms="200000"), "duration_ms"),
    "duration a fraction": (_track_with(duration_ms=200000.5), "duration_ms"),
    "duration a boolean": (_track_with(duration_ms=True), "duration_ms"),
    "negative duration": (_track_with(duration_ms=-1), "duration_ms"),
    "external IDs not a mapping": (_track_with(external_ids=[]), "external_ids"),
    "ISRC not a string": (_track_with(external_ids={"isrc": 7}), "external_ids.isrc"),
    "album not a mapping": (_track_with(album="Discovery"), "album"),
    "release date not a string": (_track_with(album={"release_date": 2001}), "album.release_date"),
    "release date in another format": (_track_with(album={"release_date": "12/03/2001"}), "album.release_date"),
    "release date with a short year": (_track_with(album={"release_date": "01-03-12"}), "album.release_date"),
    "release date with a short month": (_track_with(album={"release_date": "2001-3-12"}), "album.release_date"),
    "release date with a short day": (_track_with(album={"release_date": "2001-03-1"}), "album.release_date"),
    "release date with more": (_track_with(album={"release_date": "2001-03-12T00:00"}), "album.release_date"),
    "release date with text first": (_track_with(album={"release_date": "c. 2001"}), "album.release_date"),
    "episode title not a string": ({"item": episode("Episode 1") | {"name": 1}}, "name"),
}


@pytest.mark.parametrize(("entry", "field"), MALFORMED_ITEMS.values(), ids=MALFORMED_ITEMS.keys())
@responses.activate
def test_a_malformed_item_is_an_unreadable_playlist_naming_its_position_and_field(entry: object, field: str) -> None:
    serve_pages(PLAYLIST_ID, {"items": [track_entry("Intro"), entry], "next": None})

    with pytest.raises(UnreadablePlaylist) as error:
        source().items(PLAYLIST_ID)

    assert "item 2 " in str(error.value)
    assert str(error.value).endswith(f": {field}")


@pytest.mark.parametrize(("entry", "field"), MALFORMED_ITEMS.values(), ids=MALFORMED_ITEMS.keys())
@responses.activate
def test_a_malformed_item_on_a_later_page_is_an_unreadable_playlist(entry: object, field: str) -> None:
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(PLAYLIST_ID, first, {"items": [entry], "next": None})

    with pytest.raises(UnreadablePlaylist) as error:
        source().items(PLAYLIST_ID)

    assert "item 51 " in str(error.value)
    assert str(error.value).endswith(f": {field}")


@responses.activate
def test_a_malformed_item_error_does_not_repeat_spotifys_data() -> None:
    serve_pages(PLAYLIST_ID, {"items": [_track_with(name=["Secret Title"])], "next": None})

    with pytest.raises(SourceError) as error:
        source().items(PLAYLIST_ID)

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
    item = track("One More Time") | {
        "id": "0DiWol3AO6WpXZgp0goxAV",
        "artists": [artist],
        "duration_ms": 320357,
        "explicit": False,
        "external_ids": {"isrc": "GBDUW0000059", "ean": "0724384960650"},
        "album": {"name": "Discovery", "release_date": "2001-03-12", "release_date_precision": "day"},
    }
    serve_pages(PLAYLIST_ID, {"items": [entry | {"item": item}], "next": None})

    assert source().items(PLAYLIST_ID) == [
        Track(
            title="One More Time",
            artists=(Artist("Daft Punk", "4tZwfgrHOc3mvqYlEYSvVi"),),
            id="0DiWol3AO6WpXZgp0goxAV",
            isrc="GBDUW0000059",
            duration_ms=320357,
            release_date="2001-03-12",
            local=False,
        )
    ]


@pytest.mark.parametrize("released", ["2001", "2001-03", "2001-03-12"])
@responses.activate
def test_reads_a_release_date_to_the_precision_spotify_knows(released: str) -> None:
    serve(_track_item(album={"release_date": released}))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert found.release_date == released


# Spotify has dropped fields before: external_ids went in February 2026 and came back in March. A field only the
# archive needs is read as unknown when it's missing, so the track list doesn't fail over it.
UNKNOWN_DETAILS = {
    "no ID": (_track_item(id=MISSING), "id"),
    "null ID on a track that is not local": (_track_item(id=None), "id"),
    "no external IDs": (_track_item(external_ids=MISSING), "isrc"),
    "no album": (_track_item(album=MISSING), "release_date"),
    "no release date": (_track_item(album={"name": "Discovery"}), "release_date"),
    "no duration": (_track_item(duration_ms=MISSING), "duration_ms"),
    "null duration": (_track_item(duration_ms=None), "duration_ms"),
}


@pytest.mark.parametrize(("item", "detail"), UNKNOWN_DETAILS.values(), ids=UNKNOWN_DETAILS.keys())
@responses.activate
def test_a_missing_detail_is_unknown(item: dict[str, object], detail: str) -> None:
    serve(item)

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert getattr(found, detail) is None
    assert found.title == "One More Time"


@responses.activate
def test_an_artist_with_no_id_has_none() -> None:
    serve(_track_item(artists=[{"name": "Daft Punk"}]))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert found.artists == (Artist("Daft Punk", None),)


@responses.activate
def test_keeps_a_local_file_with_a_zero_duration() -> None:
    serve(_local_item(duration_ms=0))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert found.duration_ms == 0


@responses.activate
def test_a_track_with_no_isrc_has_none() -> None:
    serve(_track_item(external_ids={}), _track_item(external_ids={"isrc": None}))

    assert [found.isrc for found in source().items(PLAYLIST_ID) if isinstance(found, Track)] == [None, None]


@responses.activate
def test_a_local_file_has_no_id() -> None:
    serve(track("Demo Take 3", "My Band", is_local=True))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert found.local
    assert found.id is None


@pytest.mark.parametrize(
    "item",
    [_local_item(id="local1"), _local_item(external_ids={"isrc": "QZES82600001"})],
    ids=["ID", "ISRC"],
)
@responses.activate
def test_drops_an_id_or_an_isrc_spotify_gives_a_local_file(item: dict[str, object]) -> None:
    serve(item)

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert (found.local, found.id, found.isrc) == (True, None, None)


@responses.activate
def test_a_track_with_no_id_that_spotify_says_is_not_local_is_not_a_local_file() -> None:
    serve(_track_item(id=None))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert (found.local, found.id, found.isrc) == (False, None, "QZES82600001")


@pytest.mark.parametrize("unsaid", [MISSING, None], ids=["no is_local", "null is_local"])
@pytest.mark.parametrize(
    ("identifier", "local"),
    [("recording1", False), (None, True), (MISSING, True)],
    ids=["ID", "null ID", "no ID"],
)
@responses.activate
def test_a_track_is_a_local_file_if_it_has_no_id_when_spotify_does_not_say(
    unsaid: object, identifier: object, local: bool
) -> None:
    serve(_track_item(is_local=unsaid, id=identifier))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert found.local is local


@responses.activate
def test_a_greyed_out_track_is_read_as_a_track_with_its_details() -> None:
    # Spotify still lists a track it can no longer play, greyed out, with its details but no markets to play it in.
    serve(
        _with(track("Anthem", "Artist A"), is_playable=False, restrictions={"reason": "market"}, available_markets=[])
    )

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert (found.title, [artist.name for artist in found.artists]) == ("Anthem", ["Artist A"])
    assert found.isrc is not None


@responses.activate
def test_another_kind_of_item_is_unavailable_without_being_read() -> None:
    serve_pages(PLAYLIST_ID, {"items": [{"item": {"type": "audiobook"}}, track_entry("Song")], "next": None})

    items = source().items(PLAYLIST_ID)

    assert items[0] == UnavailableItem()
    assert titles(items) == ["Song"]


@responses.activate
def test_keeps_a_track_with_an_empty_title() -> None:
    serve(track("", "Daft Punk"))

    assert titles(source().items(PLAYLIST_ID)) == [""]


@responses.activate
def test_reads_an_episode() -> None:
    serve(episode("Episode 1"), track("One More Time", "Daft Punk"))

    assert source().items(PLAYLIST_ID)[0] == Episode("Episode 1")


@pytest.mark.parametrize("title", [MISSING, None], ids=["no title", "null title"])
@responses.activate
def test_an_episode_with_no_title_has_none(title: object) -> None:
    serve(_with(episode("Episode 1"), name=title))

    assert source().items(PLAYLIST_ID)[0] == Episode(None)


@responses.activate
def test_reads_an_unavailable_item() -> None:
    serve(None, track("One More Time", "Daft Punk"))

    assert source().items(PLAYLIST_ID)[0] == UnavailableItem()


@responses.activate
def test_keeps_artists_with_no_name_or_an_empty_one() -> None:
    serve(track("Duet", None, "", "Singer", is_local=True))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert found.artists == (Artist(None, None), Artist("", None), Artist("Singer", None))


@responses.activate
def test_keeps_every_artist_in_spotifys_order() -> None:
    serve(track("Get Lucky", "Daft Punk", "Pharrell Williams", "Nile Rodgers"))

    [found] = source().items(PLAYLIST_ID)

    assert isinstance(found, Track)
    assert [artist.name for artist in found.artists] == ["Daft Punk", "Pharrell Williams", "Nile Rodgers"]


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

    assert titles(source().items(playlist)) == ["One More Time"]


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
        source().items(playlist)

    assert len(responses.calls) == 0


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


PROFILE = f"{API}/me/"
PLAYLISTS = f"{API}/me/playlists"


def _playlist(**fields: object) -> dict[str, object]:
    """A playlist as Spotify lists it, owned by the DJ, with some fields changed. A field given as MISSING is left out."""
    listed = {
        "id": "playlist1",
        "name": "DD Rock 2026.12.22",
        "owner": {"id": "dj", "display_name": "The DJ"},
        "snapshot_id": "snapshot1",
    }
    return _with(listed, **fields)


def _listing(*bodies: object, profile: object = MISSING) -> None:
    """Spotify's answers for the user's profile, then each request for a page of their playlists."""
    responses.get(PROFILE, json={"id": "dj"} if profile is MISSING else profile)
    serve_answers(PLAYLISTS, *bodies)


@responses.activate
def test_lists_a_playlist_with_its_details() -> None:
    _listing({"items": [_playlist()], "next": None})

    [listed] = source().playlists()

    assert isinstance(listed, Playlist)
    assert (listed.id, listed.name, listed.owner, listed.change_marker) == (
        "playlist1",
        "DD Rock 2026.12.22",
        "dj",
        "snapshot1",
    )


@pytest.mark.parametrize("profile", [[], {}, {"id": None}, {"id": 7}], ids=["list", "no ID", "null ID", "number ID"])
@responses.activate
def test_a_malformed_profile_is_a_source_error(profile: object) -> None:
    _listing({"items": [_playlist()], "next": None}, profile=profile)

    with pytest.raises(SourceError) as error:
        source().playlists()

    assert str(error.value) == "Spotify sent the signed-in user's profile in an unexpected shape"
    assert len(responses.calls) == 1


@pytest.mark.parametrize("body", MALFORMED_PAGES.values(), ids=MALFORMED_PAGES.keys())
@responses.activate
def test_a_malformed_page_of_playlists_is_a_source_error(body: object) -> None:
    _listing(body)

    with pytest.raises(SourceError) as error:
        source().playlists()

    assert str(error.value) == "Spotify sent a page of playlists in an unexpected shape"


@pytest.mark.parametrize("body", MALFORMED_PAGES.values(), ids=MALFORMED_PAGES.keys())
@responses.activate
def test_a_malformed_later_page_of_playlists_is_a_source_error(body: object) -> None:
    _listing(pages(PLAYLISTS, [_playlist(id=f"playlist{number}") for number in range(51)], 0), body)

    with pytest.raises(SourceError) as error:
        source().playlists()

    assert str(error.value) == "Spotify sent a page of playlists in an unexpected shape"
    assert len(responses.calls) == 3


# Each is one entry in the list of playlists, and the field that the error names.
MALFORMED_PLAYLISTS = {
    "not a mapping": ("playlist1", "playlist"),
    "null": (None, "playlist"),
    "no ID": (_playlist(id=MISSING), "id"),
    "ID not a string": (_playlist(id=7), "id"),
    "no name": (_playlist(name=MISSING), "name"),
    "null name": (_playlist(name=None), "name"),
    "no owner": (_playlist(owner=MISSING), "owner"),
    "owner not a mapping": (_playlist(owner="dj"), "owner"),
    "owner with no ID": (_playlist(owner={"display_name": "The DJ"}), "owner.id"),
    "owner ID not a string": (_playlist(owner={"id": 7}), "owner.id"),
    "empty ID": (_playlist(id=""), "id"),
    "ID not in Spotify's format": (_playlist(id="a/b"), "id"),
    "no snapshot": (_playlist(snapshot_id=MISSING), "snapshot_id"),
    "snapshot not a string": (_playlist(snapshot_id=7), "snapshot_id"),
}


@pytest.mark.parametrize(("entry", "field"), MALFORMED_PLAYLISTS.values(), ids=MALFORMED_PLAYLISTS.keys())
@responses.activate
def test_a_malformed_playlist_is_listed_as_unreadable_by_its_position_and_field(entry: object, field: str) -> None:
    _listing({"items": [_playlist(), entry, _playlist(id="playlist3")], "next": None})

    first, unreadable, third = source().playlists()

    assert isinstance(first, Playlist)
    assert isinstance(third, Playlist)
    assert (first.id, third.id) == ("playlist1", "playlist3")
    assert isinstance(unreadable, UnreadableListing)
    assert (unreadable.position, unreadable.reason) == (2, field)


@pytest.mark.parametrize(
    ("entry", "name"),
    [
        (_playlist(id=7), "DD Rock 2026.12.22"),
        (_playlist(name=None), None),
        (_playlist(id=7, name=["not", "a", "name"]), None),
        (None, None),
    ],
    ids=["with its name", "null name", "name not a string", "null"],
)
@responses.activate
def test_an_unreadable_playlist_in_the_list_keeps_its_name_when_spotify_sent_one(
    entry: object, name: str | None
) -> None:
    _listing({"items": [entry], "next": None})

    [unreadable] = source().playlists()

    assert isinstance(unreadable, UnreadableListing)
    assert unreadable.name == name


@responses.activate
def test_a_malformed_playlist_the_dj_only_follows_is_left_out() -> None:
    _listing({"items": [_playlist(owner={"id": "another-user"}, name=None)], "next": None})

    assert source().playlists() == []


@responses.activate
def test_a_malformed_playlist_whose_owner_is_unknown_is_listed_as_unreadable() -> None:
    _listing({"items": [_playlist(owner={"id": 7})], "next": None})

    [unreadable] = source().playlists()

    assert isinstance(unreadable, UnreadableListing)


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
