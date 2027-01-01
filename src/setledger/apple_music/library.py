"""The music library that reads playlists from the Apple Music API."""

import contextlib
import re
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from functools import cached_property
from http import HTTPStatus
from urllib.parse import parse_qsl, urlencode

from setledger.apple_music.key import developer_key
from setledger.apple_music.login import user_token
from setledger.json_api import JsonApi, LinkRefused, NotJson, ProxyUnusable, ReadFailed, Refused
from setledger.music_library import (
    Artist,
    Item,
    Playlist,
    SourceError,
    Track,
    UnavailableItem,
    UnreadableListing,
    UnreadablePlaylist,
)

HOST = "api.music.apple.com"

# How long the DJ has to log in, in seconds.
_PATIENCE = 5 * 60

# The most entries Apple puts in a page.
_PAGE_SIZE = "100"

# The most catalogue songs Apple gives in one reply.
_MOST_SONGS = 300

# The shape of an ID, whether a playlist's, a catalogue song's or a storefront's. Each goes into a request, where
# anything else could change what's asked for.
_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]*")

# A release date as Apple gives it, to the precision it knows.
_RELEASE_DATE = re.compile(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?")


class _Malformed(Exception):
    """A field, named by its path within what holds it, isn't what Apple sends."""


class _MusicVideo(Exception):
    """An item is a music video, which SetLedger can't read yet."""


class _AboutThePlaylist(SourceError):
    """What Apple sent for a request is wrong, or the thing asked for wasn't found: a problem with that playlist alone
    when it's a playlist being read, but with the whole library when it's the list of playlists."""


@dataclass(frozen=True)
class _LibrarySong:
    """A song in a playlist, as the DJ's library has it."""

    title: str
    artist: str | None
    """Every artist credited, in one text."""
    catalogue_id: str | None
    """The catalogue ID it names, even when the catalogue no longer has that song."""
    in_catalogue: bool
    duration_ms: int | None
    release_date: str | None


@contextlib.contextmanager
def connect(
    *,
    log_in: bool,
    make_api: Callable[[str], JsonApi] = JsonApi,
    wait: Callable[[float], None] = time.sleep,
    patience: float = _PATIENCE,
) -> Generator[AppleMusicLibrary]:
    """The DJ's own music library, for the length of a run, read with their own developer key and their saved login.

    With no login saved, they log in through the browser, unless `log_in` is False: then it's a SourceError, as is every
    other reason there's no reading the library. `wait` is between tries of a refused key, and `patience` is how many
    seconds they have to log in.
    """
    key = developer_key()
    try:
        api = make_api(HOST)
    except ProxyUnusable as error:
        raise SourceError(str(error)) from error
    with api:
        user = user_token(key, api, log_in=log_in, wait=wait, patience=patience)
        yield AppleMusicLibrary(api, developer_token=key.token(), user_token=user)


class AppleMusicLibrary:
    provider = "apple_music"

    def __init__(self, api: JsonApi, *, developer_token: str, user_token: str) -> None:
        """Reads through `api`, which is for `HOST`. The user token says whose library it is."""
        self._api = api
        self._headers = {"Authorization": f"Bearer {developer_token}", "Music-User-Token": user_token}

    def playlists(self) -> list[Playlist | UnreadableListing]:
        asked = {"limit": _PAGE_SIZE}
        first = self._read(_asking("/v1/me/library/playlists", asked))
        try:
            entries = self._entries(first, asked)
        except _Malformed as error:
            raise _unexpected("a page of playlists", error) from None
        listed: list[Playlist | UnreadableListing] = []
        for position, entry in enumerate(entries, start=1):
            try:
                found = _playlist(entry)
            except _Malformed as error:
                # One bad entry doesn't hide the rest. One known to be someone else's could never be a set: left out.
                if _loosely(entry, "attributes", "canEdit") is not False:
                    name = _loosely(entry, "attributes", "name")
                    listed.append(UnreadableListing(position, name if isinstance(name, str) else None, str(error)))
            else:
                if found is not None:
                    listed.append(found)
        return listed

    def items(self, playlist: str) -> list[Item]:
        try:
            return self._items(playlist)
        except _AboutThePlaylist as error:
            raise UnreadablePlaylist(str(error)) from error.__cause__

    def _items(self, playlist: str) -> list[Item]:
        # Asking for the catalogue's songs here gives their IDs but not their artists, which take a request of their own.
        asked = {"include": "catalog", "limit": _PAGE_SIZE}
        first = self._read(_asking(f"/v1/me/library/playlists/{playlist}/tracks", asked))
        try:
            entries = self._entries(first, asked)
        except _Malformed as error:
            raise _unexpected("a playlist page", error) from None
        found = [_at(position, lambda entry=entry: _library_item(entry)) for position, entry in enumerate(entries, 1)]
        catalogue = self._catalogue_songs(
            [
                item.catalogue_id
                for item in found
                if isinstance(item, _LibrarySong) and item.in_catalogue and item.catalogue_id is not None
            ]
        )
        return [
            _at(position, lambda item=item: self._track(item, catalogue)) if isinstance(item, _LibrarySong) else item
            for position, item in enumerate(found, start=1)
        ]

    def _catalogue_songs(self, ids: list[str]) -> dict[str, dict[str, object]]:
        """The catalogue's songs with those IDs, by ID. One the catalogue doesn't have is left out."""
        songs: dict[str, dict[str, object]] = {}
        wanted = list(dict.fromkeys(ids))
        for start in range(0, len(wanted), _MOST_SONGS):
            asked = {"ids": ",".join(wanted[start : start + _MOST_SONGS]), "include": "artists"}
            reply = self._read(_asking(f"/v1/catalog/{self._storefront}/songs", asked))
            try:
                for index, entry in enumerate(_list(_object(reply, "data"), "data", "data")):
                    song = _object(entry, f"data[{index}]")
                    songs[_id(song, "id", f"data[{index}].id")] = song
            except _Malformed as error:
                raise _unexpected("the catalogue's songs", error) from None
        return songs

    @cached_property
    def _storefront(self) -> str:
        """The user's country, which every catalogue request names. It's asked for once a run."""
        try:
            entries = _list(_object(self._read("/v1/me/storefront"), "data"), "data", "data")
            return _id(_object(entries[0] if entries else None, "data[0]"), "id", "data[0].id")
        except _Malformed as error:
            # Without it, no playlist can be read.
            raise SourceError(str(_unexpected("the user's storefront", error))) from None
        except _AboutThePlaylist as error:
            raise SourceError(str(error)) from error.__cause__

    def _track(self, song: _LibrarySong, catalogue: Mapping[str, dict[str, object]]) -> Track:
        isrc, released, artists = None, None, ()
        if song.catalogue_id is not None and (entry := catalogue.get(song.catalogue_id)) is not None:
            attributes = _mapping(entry, "attributes", "catalogue song attributes")
            isrc = _detail(attributes, "isrc", "catalogue song attributes.isrc")
            released = _release_date(attributes, "catalogue song attributes.releaseDate")
            artists = self._artists(entry)
        if not artists:
            # The library's text is never split, as some artists' names hold an "&" or a comma.
            if song.artist is None and song.catalogue_id is not None:
                raise _Malformed("attributes.artistName")
            artists = (Artist(name=song.artist, id=None),)
        return Track(
            title=song.title,
            artists=artists,
            id=song.catalogue_id,
            isrc=isrc,
            duration_ms=song.duration_ms,
            release_date=song.release_date or released,
            local=song.catalogue_id is None,
        )

    def _artists(self, song: dict[str, object]) -> tuple[Artist, ...]:
        """Every artist the catalogue links a song to, in its order."""
        path = "catalogue song relationships"
        linked = _mapping(_mapping(song, "relationships", path), "artists", f"{path}.artists")
        # Apple gives the first 10, and a link to the rest.
        entries = self._entries(linked, {}, f"{path}.artists.")
        return tuple(_artist(entry, f"{path}.artists.data[{index}]") for index, entry in enumerate(entries))

    def _entries(self, page: object, asked: Mapping[str, str], path: str = "") -> list[object]:
        """The entries of a page and of every page after it, each asked for as the first was."""
        entries, following = _page(page, path)
        followed: set[str] = set()
        while following is not None:
            # A link back to a page already read would go round for ever.
            if following in followed:
                raise _Malformed(f"{path}next")
            followed.add(following)
            try:
                link = _asking(following, asked)
            except UnicodeEncodeError:
                # JSON can hold half a character, which can't be sent.
                raise _Malformed(f"{path}next") from None
            more, following = _page(self._read(link), path)
            entries += more
        return entries

    def _read(self, link: str) -> object:
        try:
            return self._api.read(link, self._headers)
        except (LinkRefused, NotJson) as error:
            raise _AboutThePlaylist(f"Apple Music: {error}") from error
        except Refused as error:
            kind = _AboutThePlaylist if error.status == HTTPStatus.NOT_FOUND else SourceError
            raise kind(f"Apple Music: {error}") from error
        except ReadFailed as error:
            raise SourceError(f"could not reach Apple Music: {error}") from error


def _asking(link: str, asked: Mapping[str, str]) -> str:
    """The link, asking for that too. Apple's links to a next page say where it starts, but not what was asked for."""
    path, _, query = link.partition("?")
    return f"{path}?{urlencode({**dict(parse_qsl(query)), **asked})}"


def _unexpected(what: str, error: _Malformed) -> _AboutThePlaylist:
    return _AboutThePlaylist(f"Apple Music sent {what} in an unexpected shape: {error}")


def _at[T](position: int, read: Callable[[], T]) -> T:
    """What's read from the item at a position, or an error naming the position and what's wrong."""
    try:
        return read()
    except _Malformed as error:
        raise _unexpected(f"playlist item {position}", error) from None
    except _MusicVideo:
        raise _AboutThePlaylist(f"playlist item {position} is a music video, which SetLedger can't read yet") from None


def _object(value: object, path: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _Malformed(path)
    return value


def _mapping(fields: dict[str, object], key: str, path: str) -> dict[str, object]:
    return _object(fields.get(key), path)


def _details(fields: dict[str, object], key: str, path: str) -> dict[str, object]:
    """Details held in an object that's unknown when it's missing or null."""
    return {} if fields.get(key) is None else _mapping(fields, key, path)


def _list(fields: dict[str, object], key: str, path: str) -> list[object]:
    value = fields.get(key)
    if not isinstance(value, list):
        raise _Malformed(path)
    return value


def _page(raw: object, path: str) -> tuple[list[object], str | None]:
    """A page's entries, and the link to the next one. Apple leaves the link out of the last."""
    fields = _object(raw, f"{path}data")
    following = fields.get("next")
    # An empty link would end the list early without a word.
    if following is not None and (not isinstance(following, str) or not following):
        raise _Malformed(f"{path}next")
    return [*_list(fields, "data", f"{path}data")], following


def _detail(fields: dict[str, object], key: str, path: str) -> str | None:
    """A detail that's unknown when it's missing, null or empty."""
    value = fields.get(key)
    if value is not None and not isinstance(value, str):
        raise _Malformed(path)
    return value or None


def _string(fields: dict[str, object], key: str, path: str) -> str:
    """A field Apple always sends, and never empty."""
    value = _detail(fields, key, path)
    if value is None:
        raise _Malformed(path)
    return value


def _id_or_none(fields: dict[str, object], key: str, path: str) -> str | None:
    value = _detail(fields, key, path)
    if value is not None and not _ID.fullmatch(value):
        raise _Malformed(path)
    return value


def _id(fields: dict[str, object], key: str, path: str) -> str:
    value = _id_or_none(fields, key, path)
    if value is None:
        raise _Malformed(path)
    return value


def _release_date(attributes: dict[str, object], path: str) -> str | None:
    value = _detail(attributes, "releaseDate", path)
    if value is not None and not _RELEASE_DATE.fullmatch(value):
        raise _Malformed(path)
    return value


def _loosely(raw: object, *path: str) -> object:
    """What's at a path in an entry that may be malformed, or None when there's nothing."""
    for key in path:
        if not isinstance(raw, dict):
            return None
        raw = raw.get(key)
    return raw


def _playlist(raw: object) -> Playlist | None:
    """A playlist as Apple lists it, or None for one with no name, which can't be a set's."""
    fields = _object(raw, "playlist")
    attributes = _mapping(fields, "attributes", "attributes")
    name = _detail(attributes, "name", "attributes.name")
    if name is None:
        return None
    editable = attributes.get("canEdit")
    if not isinstance(editable, bool):
        raise _Malformed("attributes.canEdit")
    return Playlist(
        id=_id(fields, "id", "id"),
        name=name,
        owned=editable,
        # Apple doesn't document it for a library playlist, so SetLedger does without it when it isn't there.
        change_marker=_detail(attributes, "lastModifiedDate", "attributes.lastModifiedDate"),
    )


def _library_item(raw: object) -> _LibrarySong | UnavailableItem:
    """What an entry in a playlist holds."""
    fields = _object(raw, "item")
    kind = _string(fields, "type", "type")
    if kind == "library-music-videos":
        raise _MusicVideo
    if kind != "library-songs":
        raise _Malformed("type")
    attributes = _details(fields, "attributes", "attributes")
    title = _detail(attributes, "name", "attributes.name")
    if title is None:
        return UnavailableItem()
    duration = attributes.get("durationInMillis")
    if duration is not None and (not isinstance(duration, int) or isinstance(duration, bool) or duration < 0):
        raise _Malformed("attributes.durationInMillis")
    play = _details(attributes, "playParams", "attributes.playParams")
    named = _id_or_none(play, "catalogId", "attributes.playParams.catalogId")
    found = _catalogue_id(fields)
    return _LibrarySong(
        title=title,
        artist=_detail(attributes, "artistName", "attributes.artistName"),
        catalogue_id=found or named,
        in_catalogue=found is not None,
        duration_ms=duration,
        release_date=_release_date(attributes, "attributes.releaseDate"),
    )


def _catalogue_id(song: dict[str, object]) -> str | None:
    """The ID of the catalogue song that a library song comes with, or None when it comes with none."""
    path = "relationships.catalog"
    catalogue = _details(_details(song, "relationships", "relationships"), "catalog", path)
    if not catalogue:
        return None
    entries = _list(catalogue, "data", f"{path}.data")
    if not entries:
        return None
    found = _object(entries[0], f"{path}.data[0]")
    # Anything else, such as a music video, would look like a song the catalogue no longer has.
    if found.get("type") != "songs":
        raise _Malformed(f"{path}.data[0].type")
    return _id(found, "id", f"{path}.data[0].id")


def _artist(raw: object, path: str) -> Artist:
    fields = _object(raw, path)
    attributes = _mapping(fields, "attributes", f"{path}.attributes")
    return Artist(name=_string(attributes, "name", f"{path}.attributes.name"), id=_string(fields, "id", f"{path}.id"))
