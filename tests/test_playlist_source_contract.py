"""The playlist source interface, checked against every adapter: what the command line may rely on."""

from collections.abc import Iterator
from typing import Protocol

import pytest
import responses
import spotipy
from spotify_json import FakeSpotify, track
from support import PLAYLIST_ID, FakePlaylistSource

from spotify_playlist import PlaylistSource, SourceError, Track
from spotify_playlist.spotify import SpotifyPlaylistSource

KNOWN = PLAYLIST_ID
EMPTY = "0JQ5DAqbMKFQ00XGBls6ym"
MISSING = "4uLU6hMCjMI75M1A2tKUQC"


class Playlists(Protocol):
    """An adapter under test, and a way to give it playlists."""

    @property
    def source(self) -> PlaylistSource: ...

    def add(self, playlist: str, tracks: list[Track]) -> None: ...


class FakePlaylists:
    def __init__(self) -> None:
        self.source = FakePlaylistSource({})

    def add(self, playlist: str, tracks: list[Track]) -> None:
        self.source.playlists[playlist] = tracks


class SpotifyPlaylists:
    """Spotify over HTTP, with the fake Spotify Web API."""

    def __init__(self) -> None:
        self.spotify = FakeSpotify()
        self.source = SpotifyPlaylistSource(spotipy.Spotify(auth="test-token", retries=0))

    def add(self, playlist: str, tracks: list[Track]) -> None:
        self.spotify.add(playlist, [track(found.title, *found.artists) for found in tracks])


@pytest.fixture(params=["fake", "spotify"])
def playlists(request: pytest.FixtureRequest) -> Iterator[Playlists]:
    if request.param == "fake":
        yield FakePlaylists()
        return
    responses.start()
    try:
        yield SpotifyPlaylists()
    finally:
        responses.stop()
        responses.reset()


def test_gives_a_playlists_tracks_in_playlist_order(playlists: Playlists) -> None:
    tracks = [Track(("Daft Punk",), "One More Time"), Track(("Justice",), "D.A.N.C.E."), Track((), "Demo Take 3")]
    playlists.add(KNOWN, tracks)

    assert playlists.source.tracks(KNOWN) == tracks


def test_gives_no_tracks_for_an_empty_playlist(playlists: Playlists) -> None:
    playlists.add(EMPTY, [])

    assert playlists.source.tracks(EMPTY) == []


def test_a_playlist_that_does_not_exist_is_a_source_error(playlists: Playlists) -> None:
    with pytest.raises(SourceError):
        playlists.source.tracks(MISSING)
