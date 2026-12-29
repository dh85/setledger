"""The music library that reads playlists from the Spotify Web API. The only module that imports spotipy."""

import contextlib
import logging
import os
import re
import stat
from collections.abc import Callable, Generator
from http import HTTPStatus
from typing import TypedDict

import platformdirs
import requests
import spotipy
from spotipy.cache_handler import CacheFileHandler

from setledger.music_library import (
    Artist,
    Episode,
    InvalidPlaylist,
    Item,
    Playlist,
    SourceError,
    Track,
    UnavailableItem,
    UnreadableListing,
    UnreadablePlaylist,
)

# spotipy logs each HTTP error it raises. The error itself is reported, so keep the log off the terminal.
logging.getLogger("spotipy").addHandler(logging.NullHandler())

# Read-only access to the user's public, private and collaborative playlists.
_SCOPE = "playlist-read-private playlist-read-collaborative"

# The shape of an ID Spotify gives a playlist.
_SPOTIFY_ID = re.compile(r"[0-9A-Za-z]+")
_PLAYLIST = re.compile(
    r"spotify:playlist:(?P<uri>[0-9A-Za-z]+)"
    r"|https://open\.spotify\.com/(?:intl-[a-z-]+/)?playlist/(?P<url>[0-9A-Za-z]+)(?:\?.*)?"
    r"|(?P<id>[0-9A-Za-z]+)"
)


# spotipy sends the token to whatever URL a page names next, so only follow one into the Spotify Web API.
_API = "https://api.spotify.com/v1/"


# A release date as Spotify gives it, to the precision it knows.
_RELEASE_DATE = re.compile(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?")


class _Page(TypedDict):
    """The fields of a page that the music library reads, whether of playlists or of a playlist's items."""

    items: list[object]
    next: str | None


def _page(raw: object, what: str) -> _Page:
    """A page, checked to have the shape Spotify gives it."""
    if isinstance(raw, dict) and isinstance(raw.get("items"), list) and "next" in raw:
        following = raw["next"]
        if following is None or (isinstance(following, str) and following.startswith(_API)):
            return {"items": raw["items"], "next": following}
    raise _AboutThePlaylist(f"Spotify sent {what} in an unexpected shape")


class _Malformed(Exception):
    """A field, named by its path within what holds it, isn't what Spotify sends."""


def _string(fields: dict[str, object], key: str, path: str) -> str:
    value = fields.get(key)
    if not isinstance(value, str):
        raise _Malformed(path)
    return value


def _string_or_none(fields: dict[str, object], key: str, path: str) -> str | None:
    """A field Spotify always sends, which can be null."""
    if key not in fields:
        raise _Malformed(path)
    value = fields[key]
    if value is not None and not isinstance(value, str):
        raise _Malformed(path)
    return value


def _mapping(fields: dict[str, object], key: str, path: str) -> dict[str, object]:
    value = fields.get(key)
    if not isinstance(value, dict):
        raise _Malformed(path)
    return value


# Spotify has dropped fields before: external_ids went in February 2026 and came back in March. So a detail the track
# list doesn't show is unknown when it's missing or null, rather than failing the track list. One that's there is
# still checked.


def _detail(fields: dict[str, object], key: str, path: str) -> str | None:
    """A detail that's unknown when it's missing or null."""
    value = fields.get(key)
    if value is not None and not isinstance(value, str):
        raise _Malformed(path)
    return value


def _details(fields: dict[str, object], key: str, path: str) -> dict[str, object]:
    """Details held in an object that's unknown when it's missing or null."""
    return {} if fields.get(key) is None else _mapping(fields, key, path)


def _loosely(raw: object, *path: str) -> str | None:
    """The string at a path in an entry that may be malformed, or None when there isn't one."""
    for key in path:
        if not isinstance(raw, dict):
            return None
        raw = raw.get(key)
    return raw if isinstance(raw, str) else None


def _playlist(raw: object, user: str) -> Playlist:
    if not isinstance(raw, dict):
        raise _Malformed("playlist")
    identifier = _string(raw, "id", "id")
    if not _SPOTIFY_ID.fullmatch(identifier):
        raise _Malformed("id")
    owner = _string(_mapping(raw, "owner", "owner"), "id", "owner.id")
    return Playlist(
        id=identifier,
        name=_string(raw, "name", "name"),
        owner=owner,
        owned=owner == user,
        change_marker=_string(raw, "snapshot_id", "snapshot_id"),
    )


def _item(entry: object) -> Item:
    """The item a playlist entry holds."""
    if not isinstance(entry, dict) or "item" not in entry:
        raise _Malformed("item")
    item = entry["item"]
    if item is None:
        return UnavailableItem()
    if not isinstance(item, dict):
        raise _Malformed("item")
    kind = _string(item, "type", "type")
    if kind == "episode":
        return Episode(title=_detail(item, "name", "name"))
    if kind != "track":
        # Another kind of item, such as an audiobook chapter, isn't music SetLedger can play.
        return UnavailableItem()
    return _track(item)


def _track(item: dict[str, object]) -> Track:
    title = _string(item, "name", "name")
    credited = item.get("artists")
    if not isinstance(credited, list):
        raise _Malformed("artists")
    artists = tuple(_artist(index, artist) for index, artist in enumerate(credited))
    local = item.get("is_local")
    if local is not None and not isinstance(local, bool):
        raise _Malformed("is_local")
    identifier = _detail(item, "id", "id")
    duration = item.get("duration_ms")
    if duration is not None and (not isinstance(duration, int) or isinstance(duration, bool) or duration < 0):
        raise _Malformed("duration_ms")
    isrc = _detail(_details(item, "external_ids", "external_ids"), "isrc", "external_ids.isrc")
    released = _detail(_details(item, "album", "album"), "release_date", "album.release_date")
    if released is not None and not _RELEASE_DATE.fullmatch(released):
        raise _Malformed("album.release_date")
    if local is None:
        # Spotify documents that a local file has no ID, so having none is the best sign of one.
        local = identifier is None
    if local:
        # A local file has neither, whatever Spotify sends.
        identifier = isrc = None
    return Track(
        title=title,
        artists=artists,
        id=identifier,
        isrc=isrc,
        duration_ms=duration,
        release_date=released,
        local=local,
    )


def _artist(index: int, artist: object) -> Artist:
    """An artist as a track credits them. A local file's artist can have no name, or an empty one, and no ID."""
    if not isinstance(artist, dict):
        raise _Malformed(f"artists[{index}]")
    return Artist(
        name=_string_or_none(artist, "name", f"artists[{index}].name"),
        id=_detail(artist, "id", f"artists[{index}].id"),
    )


def _refusal(error: spotipy.SpotifyException) -> str:
    """Why Spotify refused a request, on one line: its own message, or the HTTP status's phrase when it gave none."""
    # spotipy's message is the request URL, a line break, then Spotify's message, or "None" when it sent none.
    # Without the line break there's no telling Spotify's message from the URL, so it counts as no message.
    reason = " ".join(str(error.msg).partition("\n")[2].split())
    # An HTML page is a proxy's or a load balancer's, not an explanation.
    if reason in ("", "None") or reason.startswith("<"):
        return _phrase(error.http_status)
    return reason


def _phrase(status: int) -> str:
    """The HTTP status's phrase, for a refusal Spotify gave no reason for."""
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "no reason given"


def _playlist_id(playlist: str) -> str:
    match = _PLAYLIST.fullmatch(playlist)
    if not match:
        raise InvalidPlaylist(f"not a playlist URL, URI or ID: {playlist}")
    return match["uri"] or match["url"] or match["id"]


def connect() -> SpotifyMusicLibrary:
    """The signed-in user's music library, logging in through the browser when there's no cached token."""
    # spotipy reads the app's client ID and redirect URI from these.
    for variable in ("SPOTIPY_CLIENT_ID", "SPOTIPY_REDIRECT_URI"):
        if not os.environ.get(variable):
            raise SourceError(f"set {variable} to your Spotify app's details")
    # The token lets anyone read the user's playlists, so keep it from other users, even a token stored by an earlier
    # version. With the folder private, no one else can open the token while spotipy writes it, before it restricts
    # the file to 0600. On Windows the chmods only clear the read-only flag: the folder is already the user's own there.
    try:
        # spotipy only warns when it can't write the token, so make sure its folder exists. platformdirs refuses a
        # folder that any user can write to.
        folder = platformdirs.user_cache_path("setledger", ensure_exists=True)
        token = folder / "token.json"
        folder.chmod(0o700)
        # Someone who could write to the folder before it was made private could have left a link there, symbolic or
        # hard, and spotipy would write the token over whatever it leads to. The folder being private stops more being
        # added, as long as no one else can write to the folder it's in.
        # A hard link is the token itself as well, so it's made private before it's refused: a symbolic one isn't.
        with contextlib.suppress(FileNotFoundError):
            entry = token.lstat()
            symbolic = stat.S_ISLNK(entry.st_mode)
            if not symbolic:
                token.chmod(0o600)
            if symbolic or entry.st_nlink > 1:
                raise SourceError(f"could not keep the Spotify token private: {token} is a link to another file")
    except OSError as error:
        # For example when root owns the cache, after a run with sudo. Using the token anyway would leave it readable.
        # platformdirs' own refusals name the folder in their message rather than as the error's filename.
        reason = f"{error.filename}: {error.strerror}" if error.filename else str(error)
        raise SourceError(f"could not keep the Spotify token private: {reason}") from error
    cache = CacheFileHandler(cache_path=str(token))
    login = spotipy.SpotifyPKCE(scope=_SCOPE, cache_handler=cache)
    return SpotifyMusicLibrary(spotipy.Spotify(auth_manager=login))


class SpotifyMusicLibrary:
    provider = "spotify"

    def __init__(self, client: spotipy.Spotify) -> None:
        self._client = client

    def playlists(self) -> list[Playlist | UnreadableListing]:
        with _reporting():
            profile = self._client.current_user()
            if not isinstance(profile, dict) or not isinstance(profile.get("id"), str):
                raise SourceError("Spotify sent the signed-in user's profile in an unexpected shape")
            entries = self._entries(self._client.current_user_playlists(), "a page of playlists")
        user = profile["id"]
        listed: list[Playlist | UnreadableListing] = []
        for position, entry in enumerate(entries, start=1):
            try:
                listed.append(_playlist(entry, user))
            except _Malformed as error:
                # One bad entry doesn't hide the rest. One known to be someone else's could never be a set: left out.
                if _loosely(entry, "owner", "id") in {None, user}:
                    listed.append(UnreadableListing(position, _loosely(entry, "name"), str(error)))
        return listed

    def items(self, playlist: str) -> list[Item]:
        identifier = _playlist_id(playlist)
        try:
            with _reporting():
                entries = self._entries(self._client.playlist_items(identifier), "a playlist page")
            return [_at(position, entry, _item, "playlist item {}") for position, entry in enumerate(entries, start=1)]
        except _AboutThePlaylist as error:
            raise UnreadablePlaylist(str(error)) from error.__cause__

    def _entries(self, first: object, what: str) -> list[object]:
        page = _page(first, what)
        entries = page["items"]
        while page["next"] is not None:
            page = _page(self._client.next(page), what)
            entries.extend(page["items"])
        return entries


def _at[T](position: int, entry: object, read: Callable[[object], T], what: str) -> T:
    """What an entry at a position holds, or a source error naming the position and the field that's wrong."""
    try:
        return read(entry)
    except _Malformed as error:
        raise _AboutThePlaylist(f"Spotify sent {what.format(position)} in an unexpected shape: {error}") from None


class _AboutThePlaylist(SourceError):
    """What Spotify sent for a request is wrong, or the thing asked for wasn't found: a problem with that playlist alone
    when it's a playlist being read, but with the whole library when it's the list of playlists."""


def _refused(status: int | None, reason: str) -> SourceError:
    """The error for Spotify refusing a request. Not finding what was asked for is about that thing alone."""
    message = f"Spotify returned {status}: {reason}"
    return _AboutThePlaylist(message) if status == HTTPStatus.NOT_FOUND else SourceError(message)


@contextlib.contextmanager
def _reporting() -> Generator[None]:
    """Report Spotify refusing a request, or not being reached, as a source error."""
    try:
        yield
    except spotipy.SpotifyException as error:
        raise _refused(error.http_status, _refusal(error)) from error
    except spotipy.SpotifyOauthError as error:
        raise SourceError(f"could not log in to Spotify: {error.error_description or error}") from error
    except requests.RequestException as error:
        raise SourceError(f"could not reach Spotify: {error}") from error
    except AttributeError as error:
        # spotipy 2.26 fails this way reading an error body whose "error" isn't an object (#45). It does so while
        # handling the HTTP error, so only that is a refusal: any other AttributeError is a bug to report as one.
        refusal = error.__context__
        if not isinstance(refusal, requests.HTTPError) or refusal.response is None:
            raise
        status = refusal.response.status_code
        raise _refused(status, _phrase(status)) from refusal
