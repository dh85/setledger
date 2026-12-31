"""Made-up tracks and set playlists for the tests that generate sequences of operations.

No other test uses these, so mutation runs don't depend on them.
"""

import dataclasses
from dataclasses import dataclass

from hypothesis import strategies as st
from support import local_file

from setledger.domain import Recording
from setledger.music_library import Artist, Episode, Item, Track, UnavailableItem


@dataclass(frozen=True)
class Streamed:
    provider: str
    id: str
    title: str
    artists: tuple[str, ...]


# Each streamed track, by a name of its own. Some of a provider's are one song automatically, others are near-misses. The
# second provider gives its tracks and artists IDs the first gives to others, so mistaking one for the other shows.
STREAMED = {
    "single": Streamed("fake", "1", "Anthem", ("Artist A",)),
    "album": Streamed("fake", "2", "Anthem", ("Artist A",)),
    "radio edit": Streamed("fake", "3", "Anthem - Radio Edit", ("Artist A",)),
    "extended mix": Streamed("fake", "4", "Anthem (Extended Mix)", ("Artist A",)),
    "remaster": Streamed("fake", "5", "Anthem - 2011 Remaster", ("Artist A",)),
    "demo": Streamed("fake", "6", "Anthem - Demo", ("Artist A", "Artist B")),
    "old demo": Streamed("fake", "7", "Anthem - 1999 Demo", ("Artist A",)),
    "other single": Streamed("other", "1", "Ballad", ("Artist C",)),
    "other radio edit": Streamed("other", "3", "Ballad - Radio Edit", ("Artist C",)),
    "other demo": Streamed("other", "6", "Ballad - Demo", ("Artist C", "Artist D")),
}
# Every two are near-misses, so with a few other tracks there are more than are asked about at once. The interrupted import
# uses them, but the state machine doesn't.
DEMOS = {
    f"{year} demo": Streamed("fake", f"demo-{year}", f"Anthem - {year} Demo", ("Artist A",))
    for year in range(2001, 2007)
}
ARTIST_IDS = {"Artist A": "1", "Artist B": "2", "Artist C": "1", "Artist D": "2"}
PROVIDERS = ["fake", "other"]
# The artist each local file credits, if any. One is named like a streamed artist, so in a song with them it's them.
LOCAL_FILES = {"my edit": None, "my other edit": "Artist A"}
EPISODES = ["an interview", "a podcast"]
UNAVAILABLE = "unavailable"
# Fewer than the streamed tracks, so some always turn out to be the same recording once their ISRCs appear.
ISRCS = ["GBAAA2500001", "GBAAA2500002", "GBAAA2500003"]
# Each track has a length of its own, so what the archive or a question holds shows which track it came from.
LENGTHS = {name: 200_000 + at for at, name in enumerate([*STREAMED, *LOCAL_FILES, *DEMOS])}
NAMES = {length: name for name, length in LENGTHS.items()}
VENUES = ["DD Rock", "Pepsi Blues", "Peaches & Cream"]


@dataclass(frozen=True)
class SetPlaylist:
    provider: str
    venue: str
    planned: bool
    items: list[str]
    with_isrcs: list[str]
    """The tracks the provider gives an ISRC for this time. Any not in the playlist make no difference."""

    def has_isrc(self, name: str) -> bool:
        return name in STREAMED and name in self.with_isrcs


def tracks_from(provider: str) -> list[str]:
    return [name for name, track in STREAMED.items() if track.provider == provider]


def _with_unusual_items(tracks: list[str], unusual: list[tuple[str | None, int]]) -> list[str]:
    """The tracks with each unusual item put in at its position, or the first track again for None."""
    items = list(tracks)
    for item, position in unusual:
        items.insert(position, item or tracks[0])
    return items


def set_playlists(provider: str, fewest: int) -> st.SearchStrategy[SetPlaylist]:
    return st.builds(
        SetPlaylist,
        st.just(provider),
        st.sampled_from(VENUES),
        planned=st.sampled_from([False, False, False, True]),
        items=st.builds(
            _with_unusual_items,
            st.lists(st.sampled_from([*tracks_from(provider), *LOCAL_FILES]), min_size=fewest, max_size=5, unique=True),
            st.lists(
                st.tuples(st.sampled_from([None, *EPISODES, UNAVAILABLE]), st.integers(0, 5)),
                max_size=2,
            ),
        ),
        with_isrcs=st.lists(st.sampled_from(tracks_from(provider)), max_size=3, unique=True),
    )


def as_item(name: str, isrc: str | None) -> Item:
    if name in EPISODES:
        return Episode(name)
    if name == UNAVAILABLE:
        return UnavailableItem()
    if name in LOCAL_FILES:
        file = dataclasses.replace(local_file(name), duration_ms=LENGTHS[name])
        return dataclasses.replace(file, artists=(Artist(LOCAL_FILES[name], None),))
    track = (STREAMED | DEMOS)[name]
    return Track(
        title=track.title,
        artists=tuple(Artist(artist, ARTIST_IDS[artist]) for artist in track.artists),
        id=track.id,
        isrc=isrc,
        duration_ms=LENGTHS[name],
        release_date="2001",
        local=False,
    )


def track_name(recording: Recording) -> str:
    """The name of the track a recording was first archived from."""
    assert recording.duration_ms is not None
    return NAMES[recording.duration_ms]
