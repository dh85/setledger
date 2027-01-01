"""Reading a playlist's items from Apple Music: its pages, its tracks, and answers in the wrong shape."""

from collections.abc import Sequence

import httpx2
import pytest
from apple_music_json import (
    CATALOGUE,
    STOREFRONT,
    FakeAppleMusic,
    Json,
    catalogue_json,
    changed,
    song_json,
    tracks_path,
)

from setledger.music_library import Artist, Item, MusicVideo, SourceError, Track, UnavailableItem, UnreadablePlaylist

TRACKS = tracks_path("p.1")
GET_LUCKY = catalogue_json("1001", ("Daft Punk", "artist1"), ("Pharrell Williams", "artist2"), isrc="USQX91300108")


def _apple(*tracks: object, catalogue: Sequence[Json] = (GET_LUCKY,)) -> FakeAppleMusic:
    """Apple Music with one playlist, and a catalogue that has Get Lucky unless given others."""
    apple = FakeAppleMusic()
    apple.add("p.1", *tracks)
    apple.catalogue = {song["id"]: song for song in catalogue}
    return apple


def _items(*tracks: object, catalogue: Sequence[Json] = (GET_LUCKY,)) -> list[Item]:
    return _apple(*tracks, catalogue=catalogue).library().items("p.1")


def _track(track: object, *, catalogue: Sequence[Json] = (GET_LUCKY,)) -> Track:
    """The only track of a playlist."""
    [found] = _items(track, catalogue=catalogue)
    assert isinstance(found, Track)
    return found


def _refusal(apple: FakeAppleMusic) -> str:
    """What's said about a playlist that can't be read."""
    with pytest.raises(UnreadablePlaylist) as error:
        apple.library().items("p.1")
    return str(error.value)


def test_a_track_has_its_librarys_details_and_its_catalogue_songs_id_isrc_and_artists() -> None:
    assert _items(song_json()) == [
        Track(
            title="Get Lucky",
            artists=(Artist("Daft Punk", "artist1"), Artist("Pharrell Williams", "artist2")),
            id="1001",
            isrc="USQX91300108",
            duration_ms=200000,
            release_date="2001-03-12",
            local=False,
        )
    ]


def test_a_track_that_names_no_catalogue_id_has_that_of_the_song_it_comes_with() -> None:
    unnamed = changed(song_json(), "attributes.playParams.catalogId")

    assert _track(unnamed).id == "1001"


def test_a_track_that_names_another_catalogue_id_has_that_of_the_song_it_comes_with() -> None:
    other = changed(song_json(), "attributes.playParams.catalogId", "9009")

    assert _track(other).id == "1001"


@pytest.mark.parametrize(
    "track",
    [
        song_json("Demo & Take 3", "My Band & Friends", catalogue_id=None),
        changed(song_json("Demo & Take 3", "My Band & Friends", catalogue_id=None), "attributes.playParams"),
        changed(song_json("Demo & Take 3", "My Band & Friends", catalogue_id=None), "relationships"),
        changed(song_json("Demo & Take 3", "My Band & Friends", catalogue_id=None), "relationships.catalog", None),
    ],
    ids=["no catalogue ID", "no play parameters", "no relationships", "null catalogue"],
)
def test_a_track_with_no_catalogue_id_is_a_local_file(track: Json) -> None:
    apple = _apple(track)

    [found] = apple.library().items("p.1")

    assert isinstance(found, Track)
    assert (found.local, found.id, found.isrc) == (True, None, None)
    assert found.artists == (Artist("My Band & Friends", None),)
    assert apple.paths == [TRACKS]


def test_a_track_the_catalogue_no_longer_has_keeps_its_id_and_its_artist_text_whole() -> None:
    found = _track(song_json("The Boxer", "Simon & Garfunkel", catalogue_id="2002", in_catalogue=False))

    assert (found.local, found.id, found.isrc) == (False, "2002", None)
    assert found.artists == (Artist("Simon & Garfunkel", None),)


def test_a_track_whose_catalogue_song_apple_doesnt_send_counts_as_one_the_catalogue_no_longer_has() -> None:
    found = _track(song_json("The Boxer", "Simon & Garfunkel", catalogue_id="2002"))

    assert (found.local, found.id, found.isrc) == (False, "2002", None)
    assert found.artists == (Artist("Simon & Garfunkel", None),)


def test_a_catalogue_song_linked_to_no_artists_has_the_librarys_artist_text() -> None:
    found = _track(song_json("The Boxer", "Simon & Garfunkel"), catalogue=[catalogue_json("1001")])

    assert found.artists == (Artist("Simon & Garfunkel", None),)
    assert found.isrc == "QZES82600001"


def test_a_song_with_more_artists_than_apple_sends_at_once_has_them_all() -> None:
    link = f"{CATALOGUE}/1001/artists"
    credited = catalogue_json("1001", *((f"Artist {number}", f"artist{number}") for number in range(12)))
    linked = credited["relationships"]["artists"]["data"]
    apple = _apple(
        song_json(),
        catalogue=[
            changed(credited, "relationships.artists", {"data": linked[:10], "next": f"{link}?offset=10"}),
        ],
    )
    apple.answers[link] = [{"data": linked[10:]}]

    [found] = apple.library().items("p.1")

    assert isinstance(found, Track)
    assert [artist.name for artist in found.artists] == [f"Artist {number}" for number in range(12)]


@pytest.mark.parametrize("title", [None, ""], ids=["null", "empty"])
def test_an_item_with_no_title_is_an_unavailable_item(title: str | None) -> None:
    assert _items(changed(song_json(), "attributes.name", title)) == [UnavailableItem()]


def test_an_item_with_no_attributes_is_an_unavailable_item() -> None:
    assert _items(changed(song_json(), "attributes")) == [UnavailableItem()]


def test_unknown_details_are_none() -> None:
    bare = song_json()
    for detail in ("durationInMillis", "releaseDate"):
        bare = changed(bare, f"attributes.{detail}")

    found = _track(bare, catalogue=[catalogue_json("1001", ("Daft Punk", "artist1"), isrc=None)])

    assert (found.duration_ms, found.release_date, found.isrc) == (None, None, None)


def test_a_length_of_0_is_kept() -> None:
    assert _track(changed(song_json(), "attributes.durationInMillis", 0)).duration_ms == 0


def test_a_release_date_the_library_doesnt_have_comes_from_the_catalogue() -> None:
    undated = changed(song_json(), "attributes.releaseDate")

    found = _track(undated, catalogue=[changed(GET_LUCKY, "attributes.releaseDate", "2013-04-19")])

    assert found.release_date == "2013-04-19"


@pytest.mark.parametrize("released", ["2013", "2013-04", "2013-04-19"])
def test_a_release_date_keeps_the_precision_apple_knows(released: str) -> None:
    assert _track(changed(song_json(), "attributes.releaseDate", released)).release_date == released


def test_a_playlist_of_100_tracks_takes_two_requests_and_one_a_run_for_the_storefront() -> None:
    songs = [song_json(f"Song {number}", catalogue_id=str(number)) for number in range(100)]
    apple = _apple(*songs, catalogue=[catalogue_json(str(number), ("Artist", "artist1")) for number in range(100)])
    apple.add("p.2", *songs)
    library = apple.library()

    first, second = library.items("p.1"), library.items("p.2")

    assert len(first) == len(second) == 100
    assert sorted(apple.paths) == sorted([STOREFRONT, TRACKS, CATALOGUE, tracks_path("p.2"), CATALOGUE])


def test_a_long_playlist_keeps_its_order_and_repeats() -> None:
    ids = [str(number) for number in range(310)]
    apple = _apple(
        *(song_json(f"Song {found}", catalogue_id=found) for found in [*ids, "0", "309"]),
        catalogue=[catalogue_json(found, ("Artist", "artist1"), isrc=f"ISRC{found}") for found in ids],
    )

    items = apple.library().items("p.1")

    tracks = [(item.title, item.id, item.isrc) for item in items if isinstance(item, Track)]
    assert tracks == [(f"Song {found}", found, f"ISRC{found}") for found in [*ids, "0", "309"]]
    # The catalogue gives at most 300 songs at once.
    assert apple.paths == [TRACKS] * 4 + [STOREFRONT] + [CATALOGUE] * 2


# Each is an item, and the field that the error names.
MALFORMED_ITEMS = {
    "not an object": ("song", "item"),
    "null": (None, "item"),
    "no type": (changed(song_json(), "type"), "type"),
    "type not a string": (changed(song_json(), "type", 7), "type"),
    "unknown type": (changed(song_json(), "type", "library-podcasts"), "type"),
    "attributes not an object": (changed(song_json(), "attributes", []), "attributes"),
    "title not a string": (changed(song_json(), "attributes.name", 7), "attributes.name"),
    "artist not a string": (changed(song_json(), "attributes.artistName", 7), "attributes.artistName"),
    "no artist, and not in the catalogue": (
        changed(song_json(catalogue_id="2002", in_catalogue=False), "attributes.artistName"),
        "attributes.artistName",
    ),
    "length not a number": (changed(song_json(), "attributes.durationInMillis", "1"), "attributes.durationInMillis"),
    "length true": (changed(song_json(), "attributes.durationInMillis", True), "attributes.durationInMillis"),
    "length below 0": (changed(song_json(), "attributes.durationInMillis", -1), "attributes.durationInMillis"),
    "release date not a string": (changed(song_json(), "attributes.releaseDate", 2013), "attributes.releaseDate"),
    "release date not a date": (changed(song_json(), "attributes.releaseDate", "soon"), "attributes.releaseDate"),
    "play parameters not an object": (changed(song_json(), "attributes.playParams", []), "attributes.playParams"),
    "named ID not a string": (
        changed(song_json(), "attributes.playParams.catalogId", 7),
        "attributes.playParams.catalogId",
    ),
    "named ID that is two": (
        changed(song_json(), "attributes.playParams.catalogId", "1,2"),
        "attributes.playParams.catalogId",
    ),
    "relationships not an object": (changed(song_json(), "relationships", []), "relationships"),
    "catalogue not an object": (changed(song_json(), "relationships.catalog", []), "relationships.catalog"),
    "catalogue with no list": (
        changed(song_json(), "relationships.catalog", {"href": "/v1"}),
        "relationships.catalog.data",
    ),
    "catalogue song not an object": (
        changed(song_json(), "relationships.catalog.data.0", "1001"),
        "relationships.catalog.data[0]",
    ),
    "catalogue song that's a music video": (
        changed(song_json(), "relationships.catalog.data.0.type", "music-videos"),
        "relationships.catalog.data[0].type",
    ),
    "catalogue song with no ID": (
        changed(song_json(), "relationships.catalog.data.0.id"),
        "relationships.catalog.data[0].id",
    ),
}


@pytest.mark.parametrize(("item", "field"), MALFORMED_ITEMS.values(), ids=MALFORMED_ITEMS.keys())
def test_a_malformed_item_is_reported_by_its_position_and_field(item: object, field: str) -> None:
    assert _refusal(_apple(song_json(), item)) == f"Apple Music sent playlist item 2 in an unexpected shape: {field}"


# Each is the catalogue song of an item, and the field that the error names.
MALFORMED_SONGS = {
    "no attributes": (changed(GET_LUCKY, "attributes"), "attributes"),
    "ISRC not a string": (changed(GET_LUCKY, "attributes.isrc", 7), "attributes.isrc"),
    "release date not a date": (changed(GET_LUCKY, "attributes.releaseDate", "soon"), "attributes.releaseDate"),
    "no relationships": (changed(GET_LUCKY, "relationships"), "relationships"),
    "no artists": (changed(GET_LUCKY, "relationships.artists"), "relationships.artists"),
    "artists with no list": (changed(GET_LUCKY, "relationships.artists", {}), "relationships.artists.data"),
    "link not a string": (changed(GET_LUCKY, "relationships.artists.next", 7), "relationships.artists.next"),
    "artist not an object": (
        changed(GET_LUCKY, "relationships.artists.data.1", "Daft Punk"),
        "relationships.artists.data[1]",
    ),
    "artist with no ID": (
        changed(GET_LUCKY, "relationships.artists.data.1.id"),
        "relationships.artists.data[1].id",
    ),
    "artist with no attributes": (
        changed(GET_LUCKY, "relationships.artists.data.1.attributes"),
        "relationships.artists.data[1].attributes",
    ),
    "artist with no name": (
        changed(GET_LUCKY, "relationships.artists.data.1.attributes.name", ""),
        "relationships.artists.data[1].attributes.name",
    ),
}


@pytest.mark.parametrize(("song", "field"), MALFORMED_SONGS.values(), ids=MALFORMED_SONGS.keys())
def test_a_malformed_catalogue_song_is_reported_by_its_items_position_and_field(song: Json, field: str) -> None:
    apple = _apple(song_json("Demo", catalogue_id=None), song_json(), catalogue=[song])

    assert _refusal(apple) == (f"Apple Music sent playlist item 2 in an unexpected shape: catalogue song {field}")


@pytest.mark.parametrize(
    ("reply", "field"),
    [
        ([], "data"),
        ({"data": {}}, "data"),
        ({"data": [GET_LUCKY, "song"]}, "data[1]"),
        ({"data": [GET_LUCKY, changed(GET_LUCKY, "id")]}, "data[1].id"),
    ],
    ids=["not an object", "data not a list", "song not an object", "song with no ID"],
)
def test_a_malformed_catalogue_reply_is_an_unreadable_playlist(reply: object, field: str) -> None:
    apple = _apple(song_json())
    apple.answers[CATALOGUE] = [reply]

    assert _refusal(apple) == f"Apple Music sent the catalogue's songs in an unexpected shape: {field}"


@pytest.mark.parametrize(
    ("page", "field"),
    [([], "data"), ({"data": None}, "data"), ({"data": [], "next": 7}, "next")],
    ids=["not an object", "data not a list", "next not a string"],
)
def test_a_malformed_page_of_tracks_is_an_unreadable_playlist(page: object, field: str) -> None:
    apple = _apple()
    apple.answers[TRACKS] = [page]

    assert _refusal(apple) == f"Apple Music sent a playlist page in an unexpected shape: {field}"


def test_a_link_that_isnt_text_is_an_unreadable_playlist() -> None:
    apple = _apple()
    # JSON can hold half a character, which can't be sent.
    apple.answers[TRACKS] = [httpx2.Response(200, text=f'{{"data": [], "next": "{TRACKS}?offset=\\ud800"}}')]

    assert _refusal(apple) == "Apple Music sent a playlist page in an unexpected shape: next"


@pytest.mark.parametrize(
    "video",
    [
        changed(song_json(), "type", "library-music-videos"),
        {"id": "i.Video", "type": "library-music-videos"},
        {"id": "i.Video", "type": "library-music-videos", "attributes": 7, "relationships": 7},
    ],
    ids=["like a song", "no details", "unexpected details"],
)
def test_a_music_video_is_told_by_its_type_alone(video: Json) -> None:
    """Nobody has seen what else Apple sends for one."""
    apple = _apple(video)

    assert apple.library().items("p.1") == [MusicVideo()]
    assert apple.paths == [TRACKS]


@pytest.mark.parametrize(
    ("reply", "field"),
    [
        ([], "data"),
        ({"data": "gb"}, "data"),
        ({"data": []}, "data[0]"),
        ({"data": ["gb"]}, "data[0]"),
        ({"data": [{"id": "gb/songs"}]}, "data[0].id"),
    ],
    ids=["not an object", "data not a list", "none", "not a storefront", "ID that leads elsewhere"],
)
def test_a_malformed_storefront_is_a_problem_with_the_whole_library(reply: object, field: str) -> None:
    apple = _apple(song_json())
    apple.answers[STOREFRONT] = [reply]

    with pytest.raises(SourceError) as error:
        apple.library().items("p.1")

    assert not isinstance(error.value, UnreadablePlaylist)
    assert str(error.value) == f"Apple Music sent the user's storefront in an unexpected shape: {field}"
