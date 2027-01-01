"""Listing the DJ's playlists from Spotify, and answers in the wrong shape."""

import pytest
import responses
from spotify_json import pages, serve_answers
from support import MALFORMED_PAGES, MISSING, PLAYLISTS, PROFILE, source
from support import with_fields as _with

from setledger.music_library import Playlist, SourceError, UnreadableListing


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
    assert (listed.id, listed.name, listed.owned, listed.change_marker) == (
        "playlist1",
        "DD Rock 2026.12.22",
        True,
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


@pytest.mark.parametrize("snapshot", [MISSING, None, ""], ids=["missing", "null", "empty"])
@responses.activate
def test_a_playlist_without_a_snapshot_has_an_unknown_change_marker(snapshot: object) -> None:
    _listing({"items": [_playlist(snapshot_id=snapshot)], "next": None})

    [listed] = source().playlists()

    assert isinstance(listed, Playlist)
    assert listed.change_marker is None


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
