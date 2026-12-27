"""A fake Spotify Web API for `responses`, and the items its playlists hold."""

import json
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
import responses

API = "https://api.spotify.com/v1"
PAGE_SIZE = 50
type Json = dict[str, Any]


def track(title: str, *artists: str | None, is_local: bool = False) -> Json:
    """A track. A None artist has no name, as a local file's artist can."""
    return {
        "type": "track",
        "name": title,
        "is_local": is_local,
        "artists": [{"name": artist, "type": "artist"} for artist in artists],
    }


def track_entry(title: str) -> Json:
    """A playlist entry holding a track by one artist, for a page written out by hand."""
    return {"item": track(title, "Artist")}


def episode(title: str) -> Json:
    return {"type": "episode", "name": title, "is_local": False, "show": {"name": "A podcast"}}


class FakeSpotify:
    """GET /v1/playlists/{id}/items: each added playlist's items in pages of 50, and a 404 for any other playlist.

    Use it while `responses` is active, for example in a test marked `@responses.activate`.
    """

    def __init__(self) -> None:
        self.playlists: dict[str, list[Json | None]] = {}
        responses.add_callback(responses.GET, re.compile(rf"{re.escape(API)}/playlists/\w+/items"), callback=self.serve)

    def add(self, playlist_id: str, items: Sequence[Json | None]) -> None:
        """Give a playlist its items. A None item is an unavailable item."""
        self.playlists[playlist_id] = list(items)

    def serve(self, request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        url = urlsplit(str(request.url))
        playlist_id = url.path.split("/")[3]
        if playlist_id not in self.playlists:
            return 404, {}, json.dumps({"error": {"status": 404, "message": "Resource not found"}})
        offset = int(parse_qs(url.query).get("offset", ["0"])[0])
        return 200, {}, json.dumps(page(playlist_id, self.playlists[playlist_id], offset))


def serve_pages(playlist_id: str, *bodies: object) -> None:
    """Spotify's answers to a playlist's items requests, one per request in order. A str is sent as the raw body."""
    url = f"{API}/playlists/{playlist_id}/items"
    for body in bodies:
        if isinstance(body, str):
            responses.get(url, body=body)
        else:
            responses.get(url, json=body)


def page(playlist_id: str, items: Sequence[Json | None], offset: int) -> Json:
    """The page of a playlist's items starting at offset, shaped like Spotify's."""
    url = f"{API}/playlists/{playlist_id}/items"
    following = offset + PAGE_SIZE
    return {
        "href": f"{url}?offset={offset}&limit={PAGE_SIZE}",
        "limit": PAGE_SIZE,
        "offset": offset,
        "total": len(items),
        "previous": f"{url}?offset={max(offset - PAGE_SIZE, 0)}&limit={PAGE_SIZE}" if offset else None,
        "next": f"{url}?offset={following}&limit={PAGE_SIZE}" if following < len(items) else None,
        "items": [{"item": item, "is_local": bool(item and item["is_local"])} for item in items[offset:following]],
    }
