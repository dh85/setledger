"""The music library interface, checked against every adapter: what the rest of SetLedger may rely on."""

import dataclasses
from collections.abc import Iterator
from typing import Protocol

import pytest
import responses
import spotipy
from apple_music_json import FakeAppleMusic, playlist_json
from spotify_json import FakeSpotify, item_json
from support import DJ_ID, FakeMusicLibrary, made_up_track

from setledger.music_library import (
    Artist,
    Episode,
    Item,
    MusicLibrary,
    MusicVideo,
    Playlist,
    Track,
    UnavailableItem,
    UnreadablePlaylist,
)
from setledger.spotify import SpotifyMusicLibrary

# Longer than Apple Music's pages of 100, and Spotify's of 50, to read across pages.
MANY = 110


def song(title: str, *artists: str) -> Track:
    """A made-up track, with an ID in the form that Apple Music's catalogue and Spotify both use."""
    return dataclasses.replace(made_up_track(title, *artists), id=title.replace(" ", ""))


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


class AppleMusicUnderTest:
    """Apple Music over HTTP, with the fake Apple Music API."""

    def __init__(self) -> None:
        self.apple = FakeAppleMusic()
        self.library = self.apple.library()

    def add(self, playlist: Playlist, items: list[Item]) -> None:
        self.apple.listed.append(
            playlist_json(playlist.id, playlist.name, can_edit=playlist.owned, modified=playlist.change_marker)
        )
        self.apple.add_items(playlist.id, items)


@pytest.fixture(params=["fake", "spotify", "apple music"])
def library(request: pytest.FixtureRequest) -> Iterator[Library]:
    if request.param == "fake":
        yield FakeUnderTest()
        return
    if request.param == "apple music":
        yield AppleMusicUnderTest()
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
    items: list[Item] = [song(f"Song {number}", f"Artist {number}") for number in range(MANY)]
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
    library.add(playlist(1), [get_lucky])

    assert library.library.items("playlist1") == [get_lucky]


@pytest.mark.parametrize("artist", ["My Band", None], ids=["named artist", "artist with no name"])
def test_reads_every_detail_of_a_local_file(library: Library, artist: str | None) -> None:
    demo = Track(
        title="Demo Take 3",
        artists=(Artist(artist, None),),
        id=None,
        isrc=None,
        duration_ms=181000,
        release_date=None,
        local=True,
    )
    library.add(playlist(1), [demo])

    assert library.library.items("playlist1") == [demo]


def test_keeps_a_song_that_is_in_a_playlist_twice(library: Library) -> None:
    items: list[Item] = [song("Anthem", "Artist A"), song("Ballad", "Artist A"), song("Anthem", "Artist A")]
    library.add(playlist(1), items)

    assert library.library.items("playlist1") == items


@pytest.mark.parametrize(("identifier", "isrc"), [("recording1", None), (None, "USQX91300108")], ids=["ID", "ISRC"])
def test_a_local_file_cannot_have_an_id_or_an_isrc(identifier: str | None, isrc: str | None) -> None:
    streamed = dataclasses.replace(made_up_track("Demo Take 3", "My Band"), id=identifier, isrc=isrc)

    with pytest.raises(ValueError, match="local file"):
        dataclasses.replace(streamed, local=True)


def test_keeps_an_unavailable_item_at_its_position(library: Library) -> None:
    items: list[Item] = [song("Intro", "Artist"), UnavailableItem(), song("Outro", "Artist")]
    library.add(playlist(1), items)

    assert library.library.items("playlist1") == items


@pytest.mark.parametrize("library", ["fake", "spotify"], indirect=True)
def test_keeps_an_episode_at_its_position(library: Library) -> None:
    """Apple Music playlists can't hold one."""
    items: list[Item] = [song("Intro", "Artist"), Episode("A podcast episode"), song("Outro", "Artist")]
    library.add(playlist(1), items)

    assert library.library.items("playlist1") == items


@pytest.mark.parametrize("library", ["fake", "apple music"], indirect=True)
def test_keeps_a_music_video_at_its_position(library: Library) -> None:
    """Spotify playlists can't hold one."""
    items: list[Item] = [song("Intro", "Artist"), MusicVideo(), song("Outro", "Artist")]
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
