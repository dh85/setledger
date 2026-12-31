"""A fake Spotify Web API for `responses`, and the items its playlists hold."""

import json
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
import responses

from setledger.music_library import Episode, Item, Track, UnavailableItem

API = "https://api.spotify.com/v1"
PAGE_SIZE = 50
type Json = dict[str, Any]


def track(title: str, *artists: str | None, is_local: bool = False) -> Json:
    """A track with made-up details. A None artist has no name, as a local file's artist can."""
    return {
        "type": "track",
        "id": None if is_local else f"recording{len(title)}",
        "name": title,
        "is_local": is_local,
        "duration_ms": 200000,
        "external_ids": {} if is_local else {"isrc": "QZES82600001"},
        "album": {"name": "An album", "release_date": None if is_local else "2001-03-12"},
        "artists": [
            {"id": None if is_local or artist is None else f"artist{len(artist)}", "name": artist, "type": "artist"}
            for artist in artists
        ],
    }


def track_entry(title: str) -> Json:
    """A playlist entry holding a track by one artist, for a page written out by hand."""
    return {"item": track(title, "Artist")}


def episode(title: str | None) -> Json:
    return {"type": "episode", "name": title, "is_local": False, "show": {"name": "A podcast"}}


def item_json(item: Item) -> Json | None:
    """How Spotify sends an item of the music library. None is an unavailable item."""
    match item:
        case Track():
            return {
                "type": "track",
                "id": item.id,
                "name": item.title,
                "is_local": item.local,
                "duration_ms": item.duration_ms,
                "external_ids": {} if item.isrc is None else {"isrc": item.isrc},
                "album": {"name": "An album", "release_date": item.release_date},
                "artists": [{"id": artist.id, "name": artist.name, "type": "artist"} for artist in item.artists],
            }
        case Episode():
            return episode(item.title)
        case UnavailableItem():
            return None


class FakeSpotify:
    """The parts of the Spotify Web API that SetLedger reads, for one signed-in user.

    - GET /v1/me: the user's profile.
    - GET /v1/me/playlists: every added playlist, in pages of 50.
    - GET /v1/playlists/{id}/items: each added playlist's items in pages of 50, and a 404 for any other playlist.

    Use it while `responses` is active, for example in a test marked `@responses.activate`.
    """

    def __init__(self, user: str = "dj") -> None:
        self.user = user
        self.listed: list[Json] = []
        self.playlists: dict[str, list[Json | None]] = {}
        responses.get(f"{API}/me/", json={"id": user, "display_name": "The DJ", "type": "user"})
        responses.add_callback(responses.GET, re.compile(rf"{re.escape(API)}/me/playlists"), callback=self.serve_list)
        responses.add_callback(responses.GET, re.compile(rf"{re.escape(API)}/playlists/\w+/items"), callback=self.serve)

    def add(
        self,
        playlist_id: str,
        items: Sequence[Json | None],
        *,
        name: str = "A playlist",
        owner: str | None = None,
        snapshot: str | None = "snapshot1",
    ) -> None:
        """Give the user a playlist, owned by them unless another owner is named. A None item is an unavailable item."""
        self.playlists[playlist_id] = list(items)
        self.listed.append(
            {
                "id": playlist_id,
                "name": name,
                "type": "playlist",
                "owner": {"id": owner or self.user, "display_name": "An owner", "type": "user"},
                "snapshot_id": snapshot,
                "public": False,
                "collaborative": False,
                "items": {"href": f"{API}/playlists/{playlist_id}/items", "total": len(items)},
            }
        )

    def serve_list(self, request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        return 200, {}, json.dumps(pages(f"{API}/me/playlists", self.listed, _offset(request)))

    def serve(self, request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        playlist_id = urlsplit(str(request.url)).path.split("/")[3]
        if playlist_id not in self.playlists:
            return 404, {}, json.dumps({"error": {"status": 404, "message": "Resource not found"}})
        return 200, {}, json.dumps(page(playlist_id, self.playlists[playlist_id], _offset(request)))


def _offset(request: requests.PreparedRequest) -> int:
    return int(parse_qs(urlsplit(str(request.url)).query).get("offset", ["0"])[0])


def serve_pages(playlist_id: str, *bodies: object) -> None:
    """Spotify's answers to a playlist's items requests, one per request in order. A str is sent as the raw body."""
    serve_answers(f"{API}/playlists/{playlist_id}/items", *bodies)


def serve_answers(url: str, *bodies: object) -> None:
    """Spotify's answers to requests for a URL, one per request in order. A str is sent as the raw body."""
    for body in bodies:
        if isinstance(body, str):
            responses.get(url, body=body)
        else:
            responses.get(url, json=body)


def page(playlist_id: str, items: Sequence[Json | None], offset: int) -> Json:
    """The page of a playlist's items starting at offset, shaped like Spotify's."""
    entries = [{"item": item, "is_local": bool(item and item.get("is_local"))} for item in items]
    return pages(f"{API}/playlists/{playlist_id}/items", entries, offset)


def pages(url: str, entries: Sequence[object], offset: int) -> Json:
    """The page of entries at url starting at offset, shaped like Spotify's."""
    following = offset + PAGE_SIZE
    return {
        "href": f"{url}?offset={offset}&limit={PAGE_SIZE}",
        "limit": PAGE_SIZE,
        "offset": offset,
        "total": len(entries),
        "previous": f"{url}?offset={max(offset - PAGE_SIZE, 0)}&limit={PAGE_SIZE}" if offset else None,
        "next": f"{url}?offset={following}&limit={PAGE_SIZE}" if following < len(entries) else None,
        "items": list(entries[offset:following]),
    }
