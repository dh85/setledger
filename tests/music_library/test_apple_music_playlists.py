"""Listing the DJ's playlists from Apple Music, and answers in the wrong shape."""

import pytest
from apple_music_json import PLAYLISTS, FakeAppleMusic, Json, changed, playlist_json

from setledger.music_library import Playlist, SourceError, UnreadableListing


def _listed(*entries: object) -> list[Playlist | UnreadableListing]:
    apple = FakeAppleMusic()
    apple.listed.extend(entries)
    return apple.library().playlists()


def test_lists_a_playlist_with_its_details() -> None:
    assert _listed(playlist_json()) == [
        Playlist(id="p.1", name="DD Rock 2026.12.22", owned=True, change_marker="2026-12-23T01:02:03Z")
    ]


def test_lists_100_playlists_with_each_request() -> None:
    apple = FakeAppleMusic()
    apple.listed.extend(playlist_json(f"p.{number}") for number in range(200))

    found = apple.library().playlists()

    assert [listed.id for listed in found if isinstance(listed, Playlist)] == [f"p.{number}" for number in range(200)]
    assert apple.paths == [PLAYLISTS, PLAYLISTS]


@pytest.mark.parametrize("modified", [None, ""], ids=["null", "empty"])
def test_a_playlist_with_no_last_modified_date_has_an_unknown_change_marker(modified: str | None) -> None:
    [listed] = _listed(changed(playlist_json(), "attributes.lastModifiedDate", modified))

    assert isinstance(listed, Playlist)
    assert listed.change_marker is None


@pytest.mark.parametrize(
    "nameless",
    [
        changed(playlist_json(), "attributes.name"),
        changed(playlist_json(), "attributes.name", None),
        changed(playlist_json(), "attributes.name", ""),
    ],
    ids=["missing", "null", "empty"],
)
def test_a_playlist_with_no_name_is_left_out(nameless: Json) -> None:
    [listed] = _listed(nameless, playlist_json("p.2"))

    assert isinstance(listed, Playlist)
    assert listed.id == "p.2"


# Each is one entry in the list of playlists, and the field that the error names.
MALFORMED_PLAYLISTS = {
    "not an object": ("p.2", "playlist"),
    "null": (None, "playlist"),
    "no ID": (changed(playlist_json(), "id"), "id"),
    "empty ID": (changed(playlist_json(), "id", ""), "id"),
    "ID not a string": (changed(playlist_json(), "id", 7), "id"),
    "ID that leads elsewhere": (changed(playlist_json(), "id", "../p.2"), "id"),
    "ID with a query": (changed(playlist_json(), "id", "p.2?limit=1"), "id"),
    "no attributes": (changed(playlist_json(), "attributes"), "attributes"),
    "attributes not an object": (changed(playlist_json(), "attributes", []), "attributes"),
    "name not a string": (changed(playlist_json(), "attributes.name", 7), "attributes.name"),
    "no canEdit": (changed(playlist_json(), "attributes.canEdit"), "attributes.canEdit"),
    "canEdit not true or false": (changed(playlist_json(), "attributes.canEdit", "true"), "attributes.canEdit"),
    "date not a string": (
        changed(playlist_json(), "attributes.lastModifiedDate", 7),
        "attributes.lastModifiedDate",
    ),
}


@pytest.mark.parametrize(("entry", "field"), MALFORMED_PLAYLISTS.values(), ids=MALFORMED_PLAYLISTS.keys())
def test_a_malformed_playlist_is_listed_as_unreadable_by_its_position_and_field(entry: object, field: str) -> None:
    first, unreadable, third = _listed(playlist_json("p.1"), entry, playlist_json("p.3"))

    assert isinstance(first, Playlist)
    assert isinstance(third, Playlist)
    assert (first.id, third.id) == ("p.1", "p.3")
    assert isinstance(unreadable, UnreadableListing)
    assert (unreadable.position, unreadable.reason) == (2, field)


@pytest.mark.parametrize(
    ("entry", "name"),
    [
        (changed(playlist_json(), "id", 7), "DD Rock 2026.12.22"),
        (changed(playlist_json(), "attributes.name", 7), None),
        (None, None),
    ],
    ids=["with its name", "name not a string", "null"],
)
def test_an_unreadable_playlist_keeps_its_name_when_apple_sent_one(entry: object, name: str | None) -> None:
    [unreadable] = _listed(entry)

    assert isinstance(unreadable, UnreadableListing)
    assert unreadable.name == name


def test_a_malformed_playlist_the_dj_cant_edit_is_left_out() -> None:
    assert _listed(changed(playlist_json(can_edit=False), "id", 7)) == []


# Each is a page of playlists, and the field that the error names.
MALFORMED_PAGES = {
    "not an object": ([], "data"),
    "no data": ({"next": None}, "data"),
    "data not a list": ({"data": {}}, "data"),
    "empty next": ({"data": [], "next": ""}, "next"),
    "next not a string": ({"data": [], "next": 50}, "next"),
}


@pytest.mark.parametrize(("page", "field"), MALFORMED_PAGES.values(), ids=MALFORMED_PAGES.keys())
@pytest.mark.parametrize("earlier", [0, 1], ids=["first page", "later page"])
def test_a_malformed_page_of_playlists_is_a_source_error(page: object, field: str, earlier: int) -> None:
    apple = FakeAppleMusic()
    apple.answers[PLAYLISTS] = [{"data": [playlist_json()], "next": f"{PLAYLISTS}?offset=100"}] * earlier + [page]

    with pytest.raises(SourceError) as error:
        apple.library().playlists()

    assert str(error.value) == f"Apple Music sent a page of playlists in an unexpected shape: {field}"


def test_a_page_that_leads_back_to_itself_is_a_source_error() -> None:
    apple = FakeAppleMusic()
    apple.answers[PLAYLISTS] = [{"data": [], "next": f"{PLAYLISTS}?offset=100"}] * 3

    with pytest.raises(SourceError, match="unexpected shape: next"):
        apple.library().playlists()

    assert len(apple.requests) == 2
