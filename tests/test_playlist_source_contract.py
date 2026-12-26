"""The playlist source interface, checked against every adapter: what the command line may rely on."""

import json
import re
from collections.abc import Iterator
from typing import Protocol

import pytest
import requests
import responses
import spotipy
from spotify_json import API, page, track
from support import FakePlaylistSource

from spotify_playlist import PlaylistSource, SourceError, Track
from spotify_playlist.spotify import SpotifyPlaylistSource

KNOWN = "37i9dQZF1DXcBWIGoYBM5M"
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
    """Spotify over HTTP, serving the playlists added and a 404 for any other."""

    def __init__(self, http: responses.RequestsMock) -> None:
        self.pages: dict[str, dict[str, object]] = {}
        self.source = SpotifyPlaylistSource(spotipy.Spotify(auth="test-token", retries=0))
        http.add_callback(responses.GET, re.compile(rf"{API}/playlists/(\w+)/items"), callback=self.serve)

    def add(self, playlist: str, tracks: list[Track]) -> None:
        self.pages[playlist] = page(playlist, [track(found.title, *found.artists) for found in tracks])

    def serve(self, request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        playlist = str(request.path_url).split("/")[3]
        if playlist not in self.pages:
            return 404, {}, json.dumps({"error": {"status": 404, "message": "Resource not found"}})
        return 200, {}, json.dumps(self.pages[playlist])


@pytest.fixture(params=["fake", "spotify"])
def playlists(request: pytest.FixtureRequest) -> Iterator[Playlists]:
    if request.param == "fake":
        yield FakePlaylists()
        return
    with responses.RequestsMock(assert_all_requests_are_fired=False) as http:
        yield SpotifyPlaylists(http)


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
