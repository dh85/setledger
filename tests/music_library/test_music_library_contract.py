"""The music library interface, checked against every adapter: what the rest of SetLedger may rely on."""

import dataclasses
from collections.abc import Iterator
from typing import Protocol

import pytest
import responses
import spotipy
from spotify_json import FakeSpotify, item_json
from support import DJ_ID, FakeMusicLibrary, made_up_track

from setledger.music_library import (
    Artist,
    Episode,
    Item,
    MusicLibrary,
    Playlist,
    Track,
    UnavailableItem,
    UnreadablePlaylist,
)
from setledger.spotify import SpotifyMusicLibrary

# Longer than Spotify's pages of 50, to read across pages.
MANY = 60


def playlist(number: int, *, owned: bool = True) -> Playlist:
    return Playlist(
        id=f"playlist{number}",
        name=f"DD Rock 2026.01.{number % 28 + 1:02}",
        owned=owned,
        change_marker=f"marker{number}",
    )


class Library(Protocol):
    """An adapter under test, and a way to give it playlists."""

    @property
    def library(self) -> MusicLibrary: ...

    def add(self, playlist: Playlist, items: list[Item]) -> None: ...


class FakeUnderTest:
    def __init__(self) -> None:
        self.library = FakeMusicLibrary()

    def add(self, playlist: Playlist, items: list[Item]) -> None:
        self.library.add(playlist, items)


class SpotifyUnderTest:
    """Spotify over HTTP, with the fake Spotify Web API."""

    def __init__(self) -> None:
        self.spotify = FakeSpotify(user=DJ_ID)
        self.library = SpotifyMusicLibrary(spotipy.Spotify(auth="test-token", retries=0))

    def add(self, playlist: Playlist, items: list[Item]) -> None:
        self.spotify.add(
            playlist.id,
            [item_json(item) for item in items],
            name=playlist.name,
            owner=None if playlist.owned else "another-user",
            snapshot=playlist.change_marker,
        )


@pytest.fixture(params=["fake", "spotify"])
def library(request: pytest.FixtureRequest) -> Iterator[Library]:
    if request.param == "fake":
        yield FakeUnderTest()
        return
    responses.start()
    try:
        yield SpotifyUnderTest()
    finally:
        responses.stop()
        responses.reset()


def test_lists_the_djs_own_playlists_across_pages(library: Library) -> None:
    owned = [playlist(number) for number in range(MANY)]
    for found in owned:
        library.add(found, [])

    assert library.library.playlists() == owned


def test_lists_playlists_the_dj_only_follows_as_not_owned(library: Library) -> None:
    library.add(playlist(1), [])
    library.add(playlist(2, owned=False), [])
    library.add(playlist(3), [])

    assert [(found.id, found.owned) for found in library.library.playlists() if isinstance(found, Playlist)] == [
        ("playlist1", True),
        ("playlist2", False),
        ("playlist3", True),
    ]


def test_lists_a_playlist_whose_change_marker_is_unknown(library: Library) -> None:
    unknown = dataclasses.replace(playlist(1), change_marker=None)
    library.add(unknown, [])
    library.add(playlist(2), [])

    assert library.library.playlists() == [unknown, playlist(2)]


def test_lists_no_playlists_when_the_dj_has_none(library: Library) -> None:
    assert library.library.playlists() == []


def test_reads_a_playlists_items_in_playlist_order_across_pages(library: Library) -> None:
    items: list[Item] = [made_up_track(f"Song {number}", f"Artist {number}") for number in range(MANY)]
    library.add(playlist(1), items)

    assert library.library.items("playlist1") == items


def test_reads_every_detail_of_a_track(library: Library) -> None:
    get_lucky = Track(
        title="Get Lucky",
        artists=(Artist("Daft Punk", "artist1"), Artist("Pharrell Williams", "artist2")),
        id="recording1",
        isrc="USQX91300108",
        duration_ms=369626,
        release_date="2013-05-17",
        local=False,
    )
    demo = Track(
        title="Demo Take 3",
        artists=(Artist("My Band", None), Artist(None, None)),
        id=None,
        isrc=None,
        duration_ms=181000,
        release_date=None,
        local=True,
    )
    library.add(playlist(1), [get_lucky, demo])

    assert library.library.items("playlist1") == [get_lucky, demo]


@pytest.mark.parametrize(("identifier", "isrc"), [("recording1", None), (None, "USQX91300108")], ids=["ID", "ISRC"])
def test_a_local_file_cannot_have_an_id_or_an_isrc(identifier: str | None, isrc: str | None) -> None:
    streamed = dataclasses.replace(made_up_track("Demo Take 3", "My Band"), id=identifier, isrc=isrc)

    with pytest.raises(ValueError, match="local file"):
        dataclasses.replace(streamed, local=True)


def test_keeps_an_unavailable_item_and_an_episode_at_their_positions(library: Library) -> None:
    items = [made_up_track("Intro", "Artist"), UnavailableItem(), Episode("A podcast episode"), made_up_track("Outro")]
    library.add(playlist(1), items)

    assert library.library.items("playlist1") == items


def test_an_empty_playlist_has_no_items(library: Library) -> None:
    library.add(playlist(1), [])

    assert library.library.items("playlist1") == []


def test_a_playlist_that_does_not_exist_is_an_unreadable_playlist(library: Library) -> None:
    library.add(playlist(1), [made_up_track("Song", "Artist")])

    with pytest.raises(UnreadablePlaylist):
        library.library.items("playlist2")


def test_names_its_provider(library: Library) -> None:
    provider = library.library.provider

    assert isinstance(provider, str)
    assert provider
