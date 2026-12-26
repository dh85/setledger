"""Test helpers: an in-memory playlist source."""

from spotify_playlist import SourceError, Track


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
