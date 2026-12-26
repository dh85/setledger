"""Playlist items pages shaped like the Spotify Web API's GET /v1/playlists/{id}/items."""

from collections.abc import Sequence
from typing import Any

API = "https://api.spotify.com/v1"
type Json = dict[str, Any]


def track(title: str, *artists: str | None, is_local: bool = False) -> Json:
    """A track. A None artist has no name, as a local file's artist can."""
    return {
        "type": "track",
        "name": title,
        "is_local": is_local,
        "artists": [{"name": artist, "type": "artist"} for artist in artists],
    }


def episode(title: str) -> Json:
    return {"type": "episode", "name": title, "is_local": False, "show": {"name": "A podcast"}}


def page(playlist_id: str, items: Sequence[Json | None], offset: int = 0, total: int | None = None) -> Json:
    """One page of items. A None item is an unavailable item."""
    total = len(items) if total is None else total
    following = offset + len(items)
    url = f"{API}/playlists/{playlist_id}/items"
    return {
        "href": f"{url}?offset={offset}&limit=50",
        "limit": 50,
        "offset": offset,
        "total": total,
        "previous": None,
        "next": f"{url}?offset={following}&limit=50" if following < total else None,
        "items": [{"item": item, "is_local": bool(item and item["is_local"])} for item in items],
    }
