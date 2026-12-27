"""Open bugs, each as a strict xfail naming its issue, so fixing one makes its test pass and fail the run."""

import pytest
import responses
import spotipy
from spotify_json import API
from support import PLAYLIST_ID

from spotify_playlist import SourceError
from spotify_playlist.spotify import SpotifyPlaylistSource


@pytest.mark.xfail(
    strict=True, raises=AttributeError, reason="#45: spotipy fails reading an error that isn't an object"
)
@responses.activate
def test_spotify_refusing_with_an_error_that_is_not_an_object_is_a_source_error() -> None:
    responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", status=401, json={"error": "invalid_token"})

    with pytest.raises(SourceError):
        SpotifyPlaylistSource(spotipy.Spotify(auth="test-token", retries=0)).tracks(PLAYLIST_ID)
