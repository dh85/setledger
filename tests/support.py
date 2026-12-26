"""Test helpers: an in-memory playlist source, and the user's side of logging in to Spotify."""

import io
import json
import sys
import time
import webbrowser
from pathlib import Path

import platformdirs
import pytest
import responses

from spotify_playlist import SourceError, Track

# A playlist ID in Spotify's format, for tests that don't care which playlist it is.
PLAYLIST_ID = "37i9dQZF1DXcBWIGoYBM5M"
SCOPE = "playlist-read-private playlist-read-collaborative"
REDIRECT_URI = "https://example.com/callback"
TOKEN_ENDPOINT = "https://accounts.spotify.com/api/token"


class FakePlaylistSource:
    """Serves made-up playlists by name, as a PlaylistSource. Kept honest by tests/test_playlist_source_contract.py."""

    def __init__(self, playlists: dict[str, list[Track]], error: Exception | None = None) -> None:
        self.playlists = playlists
        self.error = error

    def tracks(self, playlist: str) -> list[Track]:
        if self.error:
            raise self.error
        if playlist not in self.playlists:
            raise SourceError(f"no playlist {playlist}")
        return self.playlists[playlist]


class SpotifyLogin:
    """What the user does to log in, and what Spotify's token endpoint answers. Token answers need `responses` active."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.opened: list[str] = []

    def app_details(self) -> None:
        """The user has set their Spotify app's client ID and redirect URI."""
        self.monkeypatch.setenv("SPOTIPY_CLIENT_ID", "test-client-id")
        self.monkeypatch.setenv("SPOTIPY_REDIRECT_URI", REDIRECT_URI)

    def stored_token(self) -> Path:
        """The user logged in before: a valid token is in the app's cache."""
        cache = platformdirs.user_cache_path("spotify-playlist") / "token.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        token = {"access_token": "test-token", "token_type": "Bearer", "expires_in": 3600, "scope": SCOPE}
        cache.write_text(json.dumps(token | {"refresh_token": "refresh", "expires_at": int(time.time()) + 3600}))
        return cache

    def logs_in_with_browser(self, code: str) -> None:
        """The browser opens Spotify's login page (recorded in `opened`), and the user pastes the redirect URL back."""
        self.monkeypatch.setattr(webbrowser, "open", lambda url, *_, **__: self.opened.append(url) or True)
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(f"{REDIRECT_URI}?code={code}\n"))

    def spotify_grants_token(self, access_token: str) -> None:
        token = {"access_token": access_token, "token_type": "Bearer", "expires_in": 3600, "scope": SCOPE}
        responses.post(TOKEN_ENDPOINT, json=token | {"refresh_token": "refresh"})

    def spotify_refuses_login(self, description: str) -> None:
        responses.post(TOKEN_ENDPOINT, status=400, json={"error": "invalid_grant", "error_description": description})
