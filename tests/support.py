"""Test helpers: a made-up music library, what an import stores from one, reading from and logging in to Spotify, and how
a run fails.
"""

import contextlib
import dataclasses
import errno
import io
import json
import os
import sqlite3
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import platformdirs
import pytest
import responses
import spotipy
from alembic import command
from alembic.config import Config
from spotify_json import API, page, serve_pages, track
from sqlalchemy import URL, create_engine

import setledger
from setledger import domain
from setledger.cli.main import main
from setledger.domain import NotASet, Recording, SetName
from setledger.music_library import (
    Artist,
    Item,
    MusicLibrary,
    Playlist,
    Track,
    UnreadableListing,
    UnreadablePlaylist,
)
from setledger.operations import (
    ConfirmThemes,
    ConfirmVenueNames,
    DuplicateSet,
    KeepEpisode,
    NearMisses,
    OddName,
    ReplaceUnavailable,
    SongTwice,
    ThemeSpelling,
    VenueSpelling,
    import_from_history,
    sets,
    show_set,
)
from setledger.spotify import SpotifyMusicLibrary
from setledger.storage import Archive, open_archive

# Windows has no POSIX modes: there the user's cache folder is kept private by its access control list instead.
needs_posix_modes = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no POSIX file modes")

# A playlist ID in Spotify's format, for tests that don't care which playlist it is.
PLAYLIST_ID = "37i9dQZF1DXcBWIGoYBM5M"
SCOPE = "playlist-read-private playlist-read-collaborative"
REDIRECT_URI = "https://example.com/callback"
TOKEN_ENDPOINT = "https://accounts.spotify.com/api/token"


# The day the tests' operations run on: a set dated before it is performed, and any other planned.
TODAY = date(2026, 12, 28)

# The signed-in DJ's user ID, in a music library made up for a test.
DJ_ID = "dj"

# Where Spotify gives the signed-in user's profile, and lists their playlists.
PROFILE = f"{API}/me/"
PLAYLISTS = f"{API}/me/playlists"


def source() -> SpotifyMusicLibrary:
    """The Spotify adapter, to use while `responses` is active."""
    return SpotifyMusicLibrary(spotipy.Spotify(auth="test-token", retries=0))


# Pages in the wrong shape, whether of a playlist's items or of playlists.
MALFORMED_PAGES = {
    "not JSON": "<html>Service Unavailable</html>",
    "not a mapping": [],
    "no items": {"next": None},
    "items not a list": {"items": {}, "next": None},
    "no next": {"items": []},
    "empty next": {"items": [], "next": ""},
    "next not a string": {"items": [], "next": 50},
    "next on another host": {"items": [], "next": "https://example.com/v1/playlists/x/items?offset=50"},
    "next on a look-alike host": {"items": [], "next": "https://api.spotify.com.example.com/v1/items?offset=50"},
    "next over http": {"items": [], "next": f"http://api.spotify.com/v1/playlists/{PLAYLIST_ID}/items?offset=50"},
    "next outside the API": {"items": [], "next": "https://api.spotify.com/v2/playlists/x/items?offset=50"},
}

MISSING = object()


# Tests import this as _with, the name they had for it, as Python doesn't allow a function called with.
def with_fields(item: dict[str, object], **fields: object) -> dict[str, object]:
    """The item with some fields changed. A field given as MISSING is left out."""
    return {key: value for key, value in (item | fields).items() if value is not MISSING}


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


def local_file(title: str) -> Track:
    return dataclasses.replace(made_up_track(title), id=None, artists=(Artist(None, None),), local=True)


def set_playlist(name: str, *, owned: bool = True) -> Playlist:
    """A playlist in the DJ's library with a made-up ID and change marker, found by its name."""
    return Playlist(id=f"playlist-{name}", name=name, owned=owned, change_marker=f"marker-{name}")


class FakeMusicLibrary:
    """Made-up playlists, as a MusicLibrary. Kept honest by tests/music_library/test_music_library_contract.py.

    A playlist given when it's made, by its name, is the DJ's own.
    """

    def __init__(self, items: Mapping[str, Sequence[Item]] | None = None, error: BaseException | None = None) -> None:
        self.provider = "fake"
        self.listed: list[Playlist] = []
        self.playlist_items: dict[str, list[Item]] = {}
        for name, found in (items or {}).items():
            self.add(set_playlist(name), list(found))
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


# Tests import library, recordings, songs and sometimes local_file under a leading underscore, where they have variables
# by those names.


def library(*playlists: tuple[str, list[Item]], not_owned: tuple[str, ...] = ()) -> FakeMusicLibrary:
    library = FakeMusicLibrary()
    for name, items in playlists:
        library.add(set_playlist(name), items)
    for name in not_owned:
        library.add(set_playlist(name, owned=False), [made_up_track("Their Song", "Their Artist")])
    return library


def anthem_and_its_radio_edit() -> FakeMusicLibrary:
    """Two set playlists, whose recordings are grouped into one song."""
    return library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Radio Edit", "Artist A")]),
    )


def songs_library() -> FakeMusicLibrary:
    """An anthem, its radio edit, its demo and a ballad by Artist A, one to a set."""
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.21"), [made_up_track("Anthem - Demo", "Artist A", "Artist B")])
    library.add(set_playlist("DD Rock 2020.01.28"), [made_up_track("Ballad", "Artist A")])
    return library


def anthem_grouped_with_its_radio_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)


def one_song() -> bool:
    with open_archive() as archive:
        first, second = (found.tracks[0] for found in every_set(archive, date.today()))
    assert isinstance(first, Recording)
    assert isinstance(second, Recording)
    return first.song == second.song


def recordings(found: domain.Set) -> list[Recording]:
    """The set's recordings, for a set where every position is a track."""
    assert all(isinstance(track, Recording) for track in found.tracks)
    return [track for track in found.tracks if isinstance(track, Recording)]


def every_set(archive: Archive, today: date) -> list[domain.Set]:
    """Every set the archive holds with its tracks, by set date and then venue, to see what a test stored."""
    found = sets(archive, today, limit=1_000)
    assert len(found.sets) == found.total
    listed = sorted(found.sets, key=lambda one: (one.set_date, one.venue))
    return [show_set(archive, one.venue, one.set_date, today) for one in listed]


def song_recordings(archive: Archive) -> list[Recording]:
    """Every recording the archive's sets hold, once each, by where it first comes."""
    found = [track for each in every_set(archive, TODAY) for track in each.tracks if isinstance(track, Recording)]
    return list(dict.fromkeys(found))


def songs(archive: Archive) -> set[frozenset[str]]:
    """The titles of each song's recordings."""
    by_song: dict[int, set[str]] = {}
    for recording in song_recordings(archive):
        by_song.setdefault(recording.song, set()).add(recording.title)
    return {frozenset(titles) for titles in by_song.values()}


def backups(archive: Archive) -> list[Path]:
    """The backups beside the archive, oldest first, in the folder named exactly `backups`."""
    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    return sorted(folder.iterdir())


# Tests import this as _backups, the name they had for it, as the one above is called backups.
def backups_in(folder: Path) -> list[Path]:
    """The backups in the folder named exactly `backups`, oldest first. There may be none."""
    return sorted(backup for found in folder.iterdir() if found.name == "backups" for backup in found.iterdir())


def tables(database: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(database)) as connection:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


class DJ:
    """Answers the import's questions as a test says, and records each question asked."""

    def __init__(
        self,
        rejects: frozenset[str] = frozenset(),
        replaces: frozenset[str] = frozenset(),
        resolves: Mapping[str, SetName | NotASet | None] | None = None,
        chooses: Mapping[tuple[str, date], int] | None = None,
        spellings: Mapping[str, str] | None = None,
        mistakes: frozenset[tuple[str, int]] = frozenset(),
        songs_twice: Mapping[str, frozenset[int] | None] | None = None,
        near_misses: Mapping[frozenset[str], bool | None] | None = None,
    ) -> None:
        self.rejects = rejects
        """The venue names and themes the DJ doesn't confirm."""
        self.replaces = replaces
        """The set playlists whose unavailable items the DJ can replace."""
        self.asked: list[ConfirmVenueNames] = []
        self.asked_to_replace: list[ReplaceUnavailable] = []
        self.odd_names: list[OddName] = []
        self.asked_themes: list[ConfirmThemes] = []
        self.resolves = resolves or {}
        """How the DJ answers each odd name, by the playlist's name. Any other is not a set."""
        self.chooses = chooses or {}
        """Where the playlist the DJ chooses for each duplicate set comes, by its venue and set date. Any other waits."""
        self.duplicate_sets: list[DuplicateSet] = []
        self.spellings = spellings or {}
        """The venue or theme the DJ gives for each spelling of one they don't confirm. Any other waits for later."""
        self.asked_spellings: list[VenueSpelling] = []
        self.asked_theme_spellings: list[ThemeSpelling] = []
        self.mistakes = mistakes
        """The episodes the DJ calls mistakes, by set playlist name and position. They keep any other."""
        self.asked_episodes: list[KeepEpisode] = []
        self.songs_twice = songs_twice or {}
        """The positions the DJ leaves out for a song twice, by set playlist name, or None for later. They keep any other."""
        self.asked_songs_twice: list[SongTwice] = []
        self.near_misses = near_misses or {}
        """Whether the DJ says each near-miss is one song, by the two recordings' titles. Any other waits for later."""
        self.asked_near_misses: list[NearMisses] = []

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        self.asked.append(question)
        return frozenset(question.names) - self.rejects

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        self.asked_to_replace.append(question)
        return question.name in self.replaces

    def confirm_themes(self, question: ConfirmThemes) -> frozenset[str]:
        self.asked_themes.append(question)
        return frozenset(question.themes) - self.rejects

    def resolve_odd_name(self, question: OddName) -> SetName | NotASet | None:
        self.odd_names.append(question)
        return self.resolves.get(question.name, NotASet())

    def resolve_venue_spelling(self, question: VenueSpelling) -> str | None:
        self.asked_spellings.append(question)
        return self.spellings.get(question.name)

    def resolve_theme_spelling(self, question: ThemeSpelling) -> str | None:
        self.asked_theme_spellings.append(question)
        return self.spellings.get(question.theme)

    def keep_episode(self, question: KeepEpisode) -> bool:
        self.asked_episodes.append(question)
        return (question.name, question.position) not in self.mistakes

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        self.asked_songs_twice.append(question)
        return self.songs_twice.get(question.name, frozenset())

    def resolve_duplicate_set(self, question: DuplicateSet) -> int | None:
        self.duplicate_sets.append(question)
        return self.chooses.get((question.venue, question.set_date))

    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        self.asked_near_misses.append(question)
        return tuple(self.near_misses.get(frozenset({pair.first.title, pair.second.title})) for pair in question.pairs)

    def asked_pairs(self) -> list[frozenset[str]]:
        """Every near-miss asked about, by the two recordings' titles, in the order asked."""
        return [
            frozenset({pair.first.title, pair.second.title})
            for question in self.asked_near_misses
            for pair in question.pairs
        ]


class Interrupted(io.StringIO):
    """A terminal where the DJ gives these answers, if any, and presses Ctrl-C at the next prompt."""

    def readline(self, size: int | None = -1) -> str:
        if answer := super().readline(-1 if size is None else size):
            return answer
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

    test_now_playing.py checks each one's exit code and test_general_screens.py its exact message, so the setup lives
    here once.
    """

    name: str
    arrange: Callable[[SpotifyLogin, pytest.MonkeyPatch], tuple[Sequence[str], MusicLibrary | None]]


def _link(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
    login.app_details()
    login.stored_token()
    _spotify_lists_the_playlist()
    return [f"https://open.spotify.com/playlist/{PLAYLIST_ID}"], None


def _two_playlists_with_that_name(*_: object) -> tuple[Sequence[str], MusicLibrary]:
    library = FakeMusicLibrary({"party": [made_up_track("One More Time")]})
    library.add(dataclasses.replace(set_playlist("party"), id="another-party"), [made_up_track("Another Song")])
    return ["party"], library


def _unreadable_playlist_with_that_name(*_: object) -> tuple[Sequence[str], MusicLibrary]:
    library = FakeMusicLibrary()
    library.unreadable_listings = [UnreadableListing(1, "party", "id")]
    return ["party"], library


def _unreadable_playlists_with_no_name(count: int) -> Callable[..., tuple[Sequence[str], MusicLibrary]]:
    def arrange(*_: object) -> tuple[Sequence[str], MusicLibrary]:
        library = FakeMusicLibrary({"another": []})
        library.unreadable_listings = [UnreadableListing(position, None, "name") for position in range(2, count + 2)]
        # Its name was read, so it can't be the one asked for.
        library.unreadable_listings.append(UnreadableListing(count + 2, "a third", "id"))
        return ["party"], library

    return arrange


def _spotify_lists_the_playlist() -> None:
    """Spotify lists one playlist, named party, and the test says what it answers for its items."""
    responses.get(PROFILE, json={"id": DJ_ID})
    listed = {"id": PLAYLIST_ID, "name": "party", "owner": {"id": DJ_ID}, "snapshot_id": "snapshot1"}
    responses.get(PLAYLISTS, json={"items": [listed], "next": None})


def _no_app_detail(variable: str) -> Callable[[SpotifyLogin, pytest.MonkeyPatch], tuple[Sequence[str], None]]:
    def arrange(login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
        login.app_details()
        login.stored_token()
        monkeypatch.delenv(variable)
        return ["party"], None

    return arrange


def _failed_login(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
    login.app_details()
    login.logs_in_with_browser(code="stale-code")
    login.spotify_refuses_login("Invalid authorization code")
    return ["party"], None


def _malformed_second_page(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
    login.app_details()
    login.stored_token()
    _spotify_lists_the_playlist()
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(PLAYLIST_ID, first, {"items": "not a list", "next": None})
    return ["party"], None


def _malformed_track_on_second_page(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
    login.app_details()
    login.stored_token()
    _spotify_lists_the_playlist()
    first = page(PLAYLIST_ID, [track(f"Song {number}", "Artist") for number in range(51)], 0)
    serve_pages(
        PLAYLIST_ID, first, {"items": [{"item": track("Song 51", "Artist") | {"artists": "Artist"}}], "next": None}
    )
    return ["party"], None


def _spotify_refuses(
    body: dict[str, object],
) -> Callable[[SpotifyLogin, pytest.MonkeyPatch], tuple[Sequence[str], None]]:
    def arrange(login: SpotifyLogin, _: pytest.MonkeyPatch) -> tuple[Sequence[str], None]:
        login.app_details()
        login.stored_token()
        _spotify_lists_the_playlist()
        responses.get(f"{API}/playlists/{PLAYLIST_ID}/items", status=404, json=body)
        return ["party"], None

    return arrange


# Run each with `responses` active, for the login scenarios.
ERROR_SCENARIOS = [
    ErrorScenario("no playlist argument", lambda *_: ([], FakeMusicLibrary({}))),
    ErrorScenario("no playlist with that name", lambda *_: (["nope\nnope"], FakeMusicLibrary({"party": []}))),
    ErrorScenario("a playlist's ID", lambda *_: ([set_playlist("party").id], FakeMusicLibrary({"party": []}))),
    ErrorScenario("a playlist's link", _link),
    ErrorScenario("two playlists with that name", _two_playlists_with_that_name),
    ErrorScenario("unreadable playlist with that name", _unreadable_playlist_with_that_name),
    ErrorScenario("no playlist with that name, one with no name", _unreadable_playlists_with_no_name(1)),
    ErrorScenario("no playlist with that name, two with no name", _unreadable_playlists_with_no_name(2)),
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


@contextlib.contextmanager
def import_running_in_another_process(database: Path) -> Generator[subprocess.Popen[str]]:
    """An import into the archive, in a process of its own, that has stored a set and is reading the next playlist.

    It goes no further, and is killed at the end if the test hasn't killed it already.
    """
    script = "import sys, support; support.import_that_never_finishes(sys.argv[1])"
    with subprocess.Popen(
        [sys.executable, "-c", script, str(database)],
        # Kept open, so the import waits until it's killed.
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
    ) as running:
        try:
            assert running.stdout is not None
            assert running.stdout.readline() == "reading\n"
            yield running
        finally:
            running.kill()


def import_that_never_finishes(database: str) -> None:
    """What import_running_in_another_process runs there. It says when it's reading the second playlist."""

    class NeverRead(FakeMusicLibrary):
        def items(self, playlist: str) -> list[Item]:
            if playlist == second.id:
                print("reading", flush=True)
                sys.stdin.read()
            return super().items(playlist)

    second = set_playlist("Peaches & Cream 2025.02.02")
    library = NeverRead()
    library.add(set_playlist("Peaches & Cream 2025.02.01"), [made_up_track("Stored Song", "Artist D")])
    library.add(second, [made_up_track("Unread Song", "Artist D")])
    with open_archive(Path(database)) as archive:
        import_from_history(archive, library, DJ(), TODAY)


def opened_by_two_processes_at_once(database: Path) -> list[str]:
    """How many sets each of two processes finds, opening the archive at the same moment."""
    script = "import sys, support; support.open_when_told(sys.argv[1])"
    with contextlib.ExitStack() as stack:
        both = [
            stack.enter_context(
                subprocess.Popen(
                    [sys.executable, "-c", script, str(database)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                    env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
                )
            )
            for _ in range(2)
        ]
        # Each has started and imported everything, so neither gets ahead of the other.
        for process in both:
            assert process.stdout is not None
            assert process.stdout.readline() == "ready\n"
        for process in both:
            assert process.stdin is not None
            process.stdin.write("open\n")
            process.stdin.flush()
        return [process.communicate()[0].strip() for process in both]


def open_when_told(database: str) -> None:
    """What opened_by_two_processes_at_once runs in each. It says how many sets it found."""
    print("ready", flush=True)
    sys.stdin.readline()
    with open_archive(Path(database)) as archive:
        print(f"{len(every_set(archive, TODAY))} sets")
