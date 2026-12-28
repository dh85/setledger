"""Test helpers: an in-memory music library, the user's side of logging in to Spotify, and the ways a run fails."""

import contextlib
import errno
import io
import json
import sqlite3
import sys
import time
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import platformdirs
import pytest
import responses
from alembic import command
from alembic.config import Config
from spotify_json import API, page, serve_pages, track
from sqlalchemy import URL, create_engine

import setledger
from setledger.music_library import (
    Artist,
    InvalidPlaylist,
    Item,
    MusicLibrary,
    Playlist,
    Track,
    UnreadableListing,
    UnreadablePlaylist,
)

# Windows has no POSIX modes: there the user's cache folder is kept private by its access control list instead.
needs_posix_modes = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no POSIX file modes")

# A playlist ID in Spotify's format, for tests that don't care which playlist it is.
PLAYLIST_ID = "37i9dQZF1DXcBWIGoYBM5M"
SCOPE = "playlist-read-private playlist-read-collaborative"
REDIRECT_URI = "https://example.com/callback"
TOKEN_ENDPOINT = "https://accounts.spotify.com/api/token"


# The signed-in DJ's user ID, in a music library made up for a test.
DJ = "dj"


def made_up_track(title: str, *artists: str) -> Track:
    """A track with made-up details, by artists with made-up IDs."""
    return Track(
        title=title,
        artists=tuple(Artist(name, f"artist-{name}") for name in artists),
        id=f"recording-{title}",
        isrc=None,
        duration_ms=200000,
        release_date="2001",
        local=False,
    )


def set_playlist(name: str, owner: str = DJ) -> Playlist:
    """A playlist in the DJ's library with a made-up ID and change marker, found by its name."""
    return Playlist(id=f"playlist-{name}", name=name, owner=owner, owned=owner == DJ, change_marker=f"marker-{name}")


class FakeMusicLibrary:
    """Made-up playlists, as a MusicLibrary. Kept honest by tests/test_music_library_contract.py.

    A playlist given when it's made is found by that name, and is in no list of playlists.
    """

    def __init__(self, items: Mapping[str, Sequence[Item]] | None = None, error: BaseException | None = None) -> None:
        self.provider = "fake"
        self.listed: list[Playlist] = []
        self.playlist_items = {playlist: list(found) for playlist, found in (items or {}).items()}
        self.error = error
        # Raised by every read of a playlist's items, but not by listing playlists.
        self.reading_error: BaseException | None = None
        # Raised by reading the items of the playlist with that ID.
        self.reading_errors: dict[str, BaseException] = {}
        # Entries in the list of playlists that the library couldn't read, listed after the playlists.
        self.unreadable_listings: list[UnreadableListing] = []

    def add(self, playlist: Playlist, items: list[Item]) -> None:
        self.listed.append(playlist)
        self.playlist_items[playlist.id] = list(items)

    def playlists(self) -> list[Playlist | UnreadableListing]:
        if self.error:
            raise self.error
        return [*self.listed, *self.unreadable_listings]

    def items(self, playlist: str) -> list[Item]:
        if self.error:
            raise self.error
        if self.reading_error:
            raise self.reading_error
        if playlist in self.reading_errors:
            raise self.reading_errors[playlist]
        if playlist not in self.playlist_items:
            raise UnreadablePlaylist(f"no playlist {playlist}")
        return list(self.playlist_items[playlist])


class Interrupted(io.StringIO):
    """A terminal where the DJ presses Ctrl-C at the first prompt."""

    def readline(self, _: int | None = -1) -> str:
        raise KeyboardInterrupt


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
        cache = platformdirs.user_cache_path("setledger") / "token.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        token = {"access_token": "test-token", "token_type": "Bearer", "expires_in": 3600, "scope": SCOPE}
        cache.write_text(json.dumps(token | {"refresh_token": "refresh", "expires_at": int(time.time()) + 3600}))
        return cache

    def cannot_make_private(self, path: Path) -> None:
        """The path's permissions can't be changed, as when root owns it after a `sudo` run."""
        change = Path.chmod

        def chmod(self: Path, mode: int, *, follow_symlinks: bool = True) -> None:
            if self == path:
                raise PermissionError(errno.EPERM, "Operation not permitted", str(self))
            change(self, mode, follow_symlinks=follow_symlinks)

        self.monkeypatch.setattr(Path, "chmod", chmod)

    def logs_in_with_browser(self, code: str) -> None:
        """The browser opens Spotify's login page (recorded in `opened`), and the user pastes the redirect URL back."""
        self.monkeypatch.setattr(webbrowser, "open", lambda url, *_, **__: self.opened.append(url) or True)
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(f"{REDIRECT_URI}?code={code}\n"))

    def spotify_grants_token(self, access_token: str) -> None:
        token = {"access_token": access_token, "token_type": "Bearer", "expires_in": 3600, "scope": SCOPE}
        responses.post(TOKEN_ENDPOINT, json=token | {"refresh_token": "refresh"})

    def spotify_refuses_login(self, description: str) -> None:
        responses.post(TOKEN_ENDPOINT, status=400, json={"error": "invalid_grant", "error_description": description})


@dataclass(frozen=True)
class ErrorScenario:
    """A way a now-playing run fails: set up what's needed, then give its arguments and the music library to run with.

    test_cli.py checks each one's exit code and test_screens.py its exact message, so the setup lives here once.
    """

    name: str
    arrange: Callable[[SpotifyLogin, pytest.MonkeyPatch], tuple[Sequence[str], MusicLibrary | None]]


def _no_app_detail(variable: str) -> Callable[[SpotifyLogin, pytest.MonkeyPatch], tuple[Sequence[str], None]]:
    def arrange(login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
        login.app_details()
        login.stored_token()
        monkeypatch.delenv(variable)
        return [PLAYLIST_ID], None

    return arrange


def _failed_login(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
    login.app_details()
    login.logs_in_with_browser(code="stale-code")
    login.spotify_refuses_login("Invalid authorization code")
    return [PLAYLIST_ID], None


def _malformed_second_page(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
    login.app_details()
    login.stored_token()
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(PLAYLIST_ID, first, {"items": "not a list", "next": None})
    return [PLAYLIST_ID], None


def _malformed_track_on_second_page(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
    login.app_details()
    login.stored_token()
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(
        PLAYLIST_ID, first, {"items": [{"item": track("Song 51", "Artist") | {"artists": "Artist"}}], "next": None}
    )
    return [PLAYLIST_ID], None


def _spotify_refuses(
    body: dict[str, object],
) -> Callable[[SpotifyLogin, pytest.MonkeyPatch], tuple[Sequence[str], None]]:
    def arrange(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
        login.app_details()
        login.stored_token()
        responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", status=404, json=body)
        return [PLAYLIST_ID], None

    return arrange


# Run each with `responses` active, for the login scenarios.
ERROR_SCENARIOS = [
    ErrorScenario("no playlist argument", lambda *_: ([], FakeMusicLibrary({}))),
    ErrorScenario(
        "invalid playlist",
        lambda *_: (["nope"], FakeMusicLibrary({}, error=InvalidPlaylist("not a playlist URL, URI or ID: nope"))),
    ),
    ErrorScenario("Spotify refuses", _spotify_refuses({"error": {"status": 404, "message": "Resource not found"}})),
    ErrorScenario("Spotify refuses without a reason", _spotify_refuses({"error": {"status": 404}})),
    ErrorScenario("no client ID", _no_app_detail("SPOTIPY_CLIENT_ID")),
    ErrorScenario("no redirect URI", _no_app_detail("SPOTIPY_REDIRECT_URI")),
    ErrorScenario("failed login", _failed_login),
    ErrorScenario("malformed page", _malformed_second_page),
    ErrorScenario("malformed track", _malformed_track_on_second_page),
]


def archive_at(database: Path, revision: str) -> None:
    """Make an archive at an earlier revision of the schema."""
    config = Config()
    config.set_main_option("script_location", str(Path(setledger.__file__).parent / "migrations"))
    engine = create_engine(URL.create("sqlite", database=str(database)))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, revision)
    engine.dispose()


def archive_from_before_songs(database: Path) -> None:
    """An archive from before songs, holding one set: "Anthem", its radio edit and a local file, all by Artist A."""
    archive_at(database, "0004")
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("INSERT INTO venues (id, name) VALUES (1, 'DD Rock')")
        connection.execute("INSERT INTO sets (id, venue_id, set_date) VALUES (1, 1, '2025-01-07')")
        connection.execute("INSERT INTO artists (id, name) VALUES (1, 'Artist A')")
        connection.execute("INSERT INTO artist_ids (artist_id, provider, provider_id) VALUES (1, 'fake', 'artist-a')")
        connection.executemany(
            "INSERT INTO recordings (id, title) VALUES (?, ?)",
            [(1, "Anthem"), (2, "Anthem - Radio Edit"), (3, "Anthem")],
        )
        connection.executemany(
            "INSERT INTO recording_ids (recording_id, provider, provider_id) VALUES (?, 'fake', ?)",
            [(1, "recording-anthem"), (2, "recording-radio-edit")],
        )
        connection.executemany(
            "INSERT INTO credits (recording_id, position, artist_id) VALUES (?, 0, 1)", [(1,), (2,), (3,)]
        )
        connection.executemany(
            "INSERT INTO tracks (set_id, position, kind, recording_id) VALUES (1, ?, 'track', ?)",
            [(0, 1), (1, 2), (2, 3)],
        )
        connection.commit()
