"""A fake Apple Music API for HTTPX2's mock transport, and the playlists, songs and catalogue it holds. All made up.

Also the DJ logging in to it: their developer key, and their browser."""

import errno
import http.client
import re
import socketserver
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import platformdirs
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from support import MISSING

from setledger.apple_music import HOST, AppleMusicLibrary, connect
from setledger.json_api import JsonApi
from setledger.music_library import Item, MusicVideo, SourceError, Track, UnavailableItem

PLAYLISTS = "/v1/me/library/playlists"
STOREFRONT = "/v1/me/storefront"
CATALOGUE = "/v1/catalog/gb/songs"
KEY_CHECK = "/v1/test"
DEVELOPER_TOKEN = "made-up-developer-token"
USER_TOKEN = "made-up-user-token"
# Apple's own, for a request that doesn't ask for more.
PAGE_SIZE = 25
type Json = dict[str, Any]


def tracks_path(playlist_id: str) -> str:
    return f"{PLAYLISTS}/{playlist_id}/tracks"


def playlist_json(
    playlist_id: str = "p.1",
    name: str = "DD Rock 2026.12.22",
    *,
    can_edit: bool = True,
    modified: str | None = "2026-12-23T01:02:03Z",
) -> Json:
    """A playlist as Apple lists it. One with no last modified date leaves it out."""
    attributes = {"name": name, "canEdit": can_edit, "hasCatalog": False, "isPublic": False}
    if modified is not None:
        attributes["lastModifiedDate"] = modified
    return {"id": playlist_id, "type": "library-playlists", "attributes": attributes}


def song_json(
    title: str = "Get Lucky",
    artist: str = "Daft Punk & Pharrell Williams",
    *,
    catalogue_id: str | None = "1001",
    in_catalogue: bool = True,
) -> Json:
    """A song in a playlist, as the DJ's library has it. One that names no catalogue ID is a local file."""
    library_id = f"i.{title.replace(' ', '')}"
    play = {"id": library_id, "kind": "song", "isLibrary": True}
    if catalogue_id is not None:
        play["catalogId"] = catalogue_id
    found = [{"id": catalogue_id, "type": "songs"}] if catalogue_id is not None and in_catalogue else []
    return {
        "id": library_id,
        "type": "library-songs",
        "attributes": {
            "name": title,
            "artistName": artist,
            "durationInMillis": 200000,
            "releaseDate": "2001-03-12",
            "playParams": play,
        },
        "relationships": {"catalog": {"data": found}},
    }


def catalogue_json(song_id: str = "1001", *artists: tuple[str, str], isrc: str | None = "QZES82600001") -> Json:
    """A song as Apple's catalogue has it, by artists given as their names and IDs."""
    attributes = {"name": "The catalogue's title", "artistName": "The catalogue's artist text"}
    if isrc is not None:
        attributes["isrc"] = isrc
    linked = [{"id": artist_id, "type": "artists", "attributes": {"name": name}} for name, artist_id in artists]
    return {
        "id": song_id,
        "type": "songs",
        "attributes": attributes,
        "relationships": {"artists": {"data": linked}},
    }


def changed(entry: Json, path: str, value: object = MISSING) -> Json:
    """The entry with the field at a path changed, or left out when it's given no value. A number is a place in a list."""
    copy = deepcopy(entry)
    *holders, last = [int(key) if key.isdigit() else key for key in path.split(".")]
    holder: Any = copy
    for key in holders:
        holder = holder[key]
    if value is MISSING:
        del holder[last]
    else:
        holder[last] = value
    return copy


class FakeAppleMusic:
    """The parts of the Apple Music API that SetLedger reads, for one signed-in user in the UK.

    - GET /v1/me/storefront: the user's country.
    - GET /v1/me/library/playlists: every added playlist.
    - GET /v1/me/library/playlists/{id}/tracks: each added playlist's tracks, and a 404 for any other playlist.
    - GET /v1/catalog/gb/songs: the added catalogue songs, of those asked for. They come in an order of Apple's own.

    As Apple documents, pages hold 25 entries unless more are asked for, 100 at most, and a link to the next page says
    only where it starts. Apple's replies can be replaced with `answers`.
    """

    def __init__(self) -> None:
        self.listed: list[object] = []
        self.tracks: dict[str, list[object]] = {}
        self.catalogue: dict[str, Json] = {}
        self.answers: dict[str, list[object]] = {}
        """What Apple sends for a path instead, one for each request in order: a response, an error or a reply's JSON."""
        self.requests: list[httpx2.Request] = []

    @property
    def paths(self) -> list[str]:
        """The path of each request made."""
        return [request.url.path for request in self.requests]

    def library(self) -> AppleMusicLibrary:
        """The library, read with tokens that Apple accepts. What SetLedger does when it doesn't is for `AppleLogin`."""
        api = JsonApi(HOST, transport=httpx2.MockTransport(self._answer_the_user), wait=lambda _: None)
        tokens = {"Authorization": f"Bearer {DEVELOPER_TOKEN}", "Music-User-Token": USER_TOKEN}
        return AppleMusicLibrary(lambda link: api.read(link, tokens))

    def add(self, playlist_id: str, *tracks: object) -> None:
        self.tracks[playlist_id] = list(tracks)

    def add_items(self, playlist_id: str, items: Sequence[Item]) -> None:
        """Give a playlist items of the music library, with the songs in the catalogue that they're of."""
        self.add(playlist_id, *(self._track(item) for item in items))

    def _track(self, item: Item) -> Json:
        match item:
            case UnavailableItem():
                return {"id": "i.gone", "type": "library-songs"}
            case MusicVideo():
                return changed(song_json("A music video"), "type", "library-music-videos")
            case Track():
                names = [artist.name for artist in item.artists if artist.name is not None]
                sent = song_json(item.title, " & ".join(names), catalogue_id=item.id)
                sent["attributes"]["durationInMillis"] = item.duration_ms
                sent["attributes"]["releaseDate"] = item.release_date
                if item.id is not None:
                    credited = [(artist.name or "", artist.id or "") for artist in item.artists]
                    self.catalogue[item.id] = catalogue_json(item.id, *credited, isrc=item.isrc)
                return sent
            case _:
                raise ValueError(f"Apple Music has nothing like {item}")

    def _answer_the_user(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == f"Bearer {DEVELOPER_TOKEN}"
        assert request.headers["Music-User-Token"] == USER_TOKEN
        return self.answer(request)

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        path = request.url.path
        if self.answers.get(path):
            answer = self.answers[path].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, httpx2.Response) else httpx2.Response(200, json=answer)
        if path == STOREFRONT:
            return httpx2.Response(200, json={"data": [{"id": "gb", "type": "storefronts"}]})
        if path == CATALOGUE:
            return self._catalogue_songs(request)
        if path == PLAYLISTS:
            return _page(request, self.listed)
        for playlist_id, tracks in self.tracks.items():
            if path == tracks_path(playlist_id):
                with_catalogue = request.url.params.get("include") == "catalog"
                return _page(request, tracks if with_catalogue else [_without_relationships(track) for track in tracks])
        return httpx2.Response(404, json={"errors": [{"status": "404"}]})

    def _catalogue_songs(self, request: httpx2.Request) -> httpx2.Response:
        asked = request.url.params["ids"].split(",")
        assert len(asked) == len(set(asked)) <= 300
        found = [song for song_id, song in sorted(self.catalogue.items(), reverse=True) if song_id in asked]
        if request.url.params.get("include") != "artists":
            found = [_without_relationships(song) for song in found]
        return httpx2.Response(200, json={"data": found})


def _without_relationships(entry: object) -> object:
    return {key: value for key, value in entry.items() if key != "relationships"} if isinstance(entry, dict) else entry


def _page(request: httpx2.Request, entries: Sequence[object]) -> httpx2.Response:
    asked = request.url.params
    size, offset = int(asked.get("limit", PAGE_SIZE)), int(asked.get("offset", 0))
    assert size <= 100
    following = offset + size
    body: Json = {"data": list(entries[offset:following]), "meta": {"total": len(entries)}}
    if following < len(entries):
        body["next"] = f"{request.url.path}?offset={following}"
    return httpx2.Response(200, json=body)


class AppleLogin:
    """The DJ's Apple developer key and saved login, their browser, and what Apple answers while they log in."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
        self._monkeypatch = monkeypatch
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.key_file = folder / "AuthKey_KEY1234567.p8"
        self.token_file = platformdirs.user_cache_path("setledger") / "apple-music-token"
        self.key_answers: list[object] = []
        """What Apple sends when the key is checked alone, in order. After them, it accepts the key."""
        self.apple = FakeAppleMusic()
        """What Apple sends for every other request."""
        self.requests: list[httpx2.Request] = []
        self.waits: list[float] = []
        """The waits before trying a refused request again."""
        self.opened: list[str] = []
        """The address of each page the browser opened."""

    def key_settings(self) -> None:
        """The DJ has a key, and has set the three settings that name it."""
        self.key_file.write_bytes(self.key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        self._monkeypatch.setenv("APPLE_TEAM_ID", "TEAM123456")
        self._monkeypatch.setenv("APPLE_KEY_ID", "KEY1234567")
        self._monkeypatch.setenv("APPLE_KEY_FILE", str(self.key_file))

    def saved(self, token: bytes = USER_TOKEN.encode()) -> Path:
        """The DJ logged in before, and that user token was saved."""
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_bytes(token)
        return self.token_file

    def browser(self, does: Callable[[str], object], *, opens: bool = True) -> None:
        """What the browser, or anything else on the computer, does once SetLedger opens its page's address."""

        # SetLedger opens it in a thread of its own, so nothing it does may outlast what the test waits for.
        def open_page(url: str) -> bool:
            self.opened.append(url)
            does(url)
            return opens

        self._monkeypatch.setattr(webbrowser, "open", open_page)

    def cannot_serve(self) -> None:
        """No page can be served on this computer, as in a sandbox that forbids listening."""

        def refuse(_: socketserver.TCPServer) -> None:
            raise PermissionError(errno.EPERM, "Operation not permitted")

        self._monkeypatch.setattr(socketserver.TCPServer, "server_bind", refuse)

    def connect(self, *, log_in: bool = True, patience: float = 2) -> AbstractContextManager[AppleMusicLibrary]:
        return connect(
            log_in=log_in,
            make_api=lambda host: JsonApi(host, transport=httpx2.MockTransport(self._answer), wait=lambda _: None),
            wait=self.waits.append,
            patience=patience,
        )

    def failure(self, *, log_in: bool = True, patience: float = 2) -> str:
        """The message of the source error that connecting fails with."""
        with pytest.raises(SourceError) as error, self.connect(log_in=log_in, patience=patience):
            pass
        return str(error.value)

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == HOST
        self.requests.append(request)
        if request.url.path != KEY_CHECK:
            return self.apple.answer(request)
        if self.key_answers:
            answer = self.key_answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            assert isinstance(answer, httpx2.Response)
            return answer
        return httpx2.Response(200, json={"data": []})

    @property
    def paths(self) -> list[str]:
        """The path of each request made, the key's checks included."""
        return [request.url.path for request in self.requests]


def ask(
    url: str, method: str = "GET", body: bytes | None = None, headers: Mapping[str, str | None] | None = None
) -> tuple[int, str]:
    """Send a request to SetLedger's login page, and give the reply's status and text.

    It names the page's own address as its host, and as its origin when it posts, as a browser does. `headers` replaces
    those, and None leaves one out.
    """
    address = urlsplit(url)
    assert address.hostname == "127.0.0.1"
    sent: dict[str, str | None] = {"Host": address.netloc}
    if method == "POST":
        sent |= {"Origin": f"http://{address.netloc}", "Content-Length": str(len(body or b""))}
    connection = http.client.HTTPConnection(address.netloc, timeout=10)
    try:
        connection.putrequest(method, address.path, skip_host=True, skip_accept_encoding=True)
        for name, value in {**sent, **(headers or {})}.items():
            if value is not None:
                connection.putheader(name, value)
        connection.endheaders(body)
        reply = connection.getresponse()
        return reply.status, reply.read().decode()
    finally:
        connection.close()


def log_in(url: str, user_token: str = USER_TOKEN) -> None:
    """Log in on the page as the DJ does, which hands back the user token."""
    status, page = ask(url)
    assert status == 200
    assert re.search(r"authorize\(\)", page)
    assert ask(url, "POST", user_token.encode())[0] == 204
