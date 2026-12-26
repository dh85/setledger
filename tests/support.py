"""Test helpers: an in-memory playlist source."""

from spotify_playlist import Track


class FakePlaylistSource:
    """Serves made-up playlists by name, as a PlaylistSource."""

    def __init__(self, playlists: dict[str, list[Track]], error: Exception | None = None) -> None:
        self.playlists = playlists
        self.error = error

    def tracks(self, playlist: str) -> list[Track]:
        if self.error:
            raise self.error
        return self.playlists[playlist]
