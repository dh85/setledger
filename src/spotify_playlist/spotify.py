"""The playlist source that reads playlists from the Spotify Web API. The only module that imports spotipy."""

import contextlib
import logging
import os
import re
import stat
from http import HTTPStatus
from typing import TypedDict

import platformdirs
import requests
import spotipy
from spotipy.cache_handler import CacheFileHandler

from spotify_playlist.playlist_source import InvalidPlaylist, SourceError, Track

# spotipy logs each HTTP error it raises. The error itself is reported, so keep the log off the terminal.
logging.getLogger("spotipy").addHandler(logging.NullHandler())

# Read-only access to the user's public, private and collaborative playlists.
_SCOPE = "playlist-read-private playlist-read-collaborative"

_PLAYLIST = re.compile(
    r"spotify:playlist:(?P<uri>[0-9A-Za-z]+)"
    r"|https://open\.spotify\.com/(?:intl-[a-z-]+/)?playlist/(?P<url>[0-9A-Za-z]+)(?:\?.*)?"
    r"|(?P<id>[0-9A-Za-z]+)"
)


# spotipy sends the token to whatever URL a page names next, so only follow one into the Spotify Web API.
_API = "https://api.spotify.com/v1/"


class _Page(TypedDict):
    """The fields of a page of playlist items that the playlist source reads."""

    items: list[object]
    next: str | None


def _page(raw: object) -> _Page:
    """A page of playlist items, checked to have the shape Spotify gives it."""
    if isinstance(raw, dict) and isinstance(raw.get("items"), list) and "next" in raw:
        following = raw["next"]
        if following is None or (isinstance(following, str) and following.startswith(_API)):
            return {"items": raw["items"], "next": following}
    raise SourceError("Spotify sent a playlist page in an unexpected shape")


class _Malformed(Exception):
    """A field of a playlist item, named by its path within the item, isn't what Spotify sends."""


def _track(entry: object) -> Track | None:
    """The track a playlist entry holds, or None for an unavailable item or one that isn't a track."""
    if not isinstance(entry, dict) or "item" not in entry:
        raise _Malformed("item")
    item = entry["item"]
    if item is None:
        return None
    if not isinstance(item, dict):
        raise _Malformed("item")
    kind = item.get("type")
    if not isinstance(kind, str):
        raise _Malformed("type")
    if kind != "track":
        return None
    title = item.get("name")
    if not isinstance(title, str):
        raise _Malformed("name")
    credited = item.get("artists")
    if not isinstance(credited, list):
        raise _Malformed("artists")
    return Track(
        artists=tuple(name for index, artist in enumerate(credited) if (name := _artist(index, artist))), title=title
    )


def _artist(index: int, artist: object) -> str | None:
    """An artist's name, which can be None or empty."""
    if not isinstance(artist, dict):
        raise _Malformed(f"artists[{index}]")
    if "name" not in artist:
        raise _Malformed(f"artists[{index}].name")
    name = artist["name"]
    if name is not None and not isinstance(name, str):
        raise _Malformed(f"artists[{index}].name")
    return name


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


def connect() -> SpotifyPlaylistSource:
    """A playlist source for the signed-in user, logging in through the browser when there's no cached token."""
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
        folder = platformdirs.user_cache_path("spotify-playlist", ensure_exists=True)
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
    return SpotifyPlaylistSource(spotipy.Spotify(auth_manager=login))


class SpotifyPlaylistSource:
    def __init__(self, client: spotipy.Spotify) -> None:
        self._client = client

    def tracks(self, playlist: str) -> list[Track]:
        identifier = _playlist_id(playlist)
        try:
            entries = self._entries(identifier)
        except spotipy.SpotifyException as error:
            raise SourceError(f"Spotify returned {error.http_status}: {_refusal(error)}") from error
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
            raise SourceError(f"Spotify returned {status}: {_phrase(status)}") from refusal
        tracks = []
        for position, entry in enumerate(entries, start=1):
            try:
                found = _track(entry)
            except _Malformed as error:
                raise SourceError(f"Spotify sent playlist item {position} in an unexpected shape: {error}") from None
            if found:
                tracks.append(found)
        return tracks

    def _entries(self, identifier: str) -> list[object]:
        page = _page(self._client.playlist_items(identifier))
        entries = page["items"]
        while page["next"] is not None:
            page = _page(self._client.next(page))
            entries.extend(page["items"])
        return entries
