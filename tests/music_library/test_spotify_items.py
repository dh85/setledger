"""Reading a playlist's items from Spotify: its pages, its tracks, and answers in the wrong shape."""

import pytest
import responses
from spotify_json import API, FakeSpotify, episode, page, serve_pages, track, track_entry
from support import MALFORMED_PAGES, MISSING, PLAYLIST_ID, source
from support import with_fields as _with

from setledger.music_library import (
    Artist,
    Episode,
    InvalidPlaylist,
    Item,
    SourceError,
    Track,
    UnavailableItem,
    UnreadablePlaylist,
)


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
