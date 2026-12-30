"""Time the archive on made-up archives of increasing size, to see whether it's getting slow as it grows.

Run it by hand, on an idle Mac. A time over its limit at Large, the size that counts, is marked but fails nothing: the
README says when to run this, and what to do about one. --stress adds a far bigger archive, only to show how the times
grow.

Each archive is made up from a fixed seed, so it's the same at every run, and kept in a temporary folder. The real archive
is never opened, and nothing uses the network.
"""

import argparse
import itertools
import random
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from setledger import domain
from setledger.domain import SetName
from setledger.music_library import Artist, Item, Playlist, Track, UnreadableListing
from setledger.operations import (
    ConfirmThemes,
    ConfirmVenueNames,
    DuplicateSet,
    KeepEpisode,
    NearMisses,
    OddName,
    ReplaceUnavailable,
    SongTwice,
    ThemeSpelling,
    VenueSpelling,
    backups,
    find_songs,
    import_from_history,
    play_counts,
    rediscoveries,
    restore,
    sets,
)
from setledger.storage import Archive, open_archive

SEED = 175
# The day the operations run on, so every set is performed whenever this is run.
TODAY = date(2026, 12, 30)
TRACKS_PER_SET = 18
VENUES = 12


@dataclass(frozen=True)
class Size:
    name: str
    sets: int
    """About two a week, so 2,000 are about 20 years."""
    recordings: int
    """Different recordings, each in at least one set."""
    most_by_one_artist: int
    """How many of them the most-played artist leads. Near-misses are looked for between every two of these."""


SMALL = Size("Small", 100, 650, 65)
TYPICAL = Size("Typical", 500, 2_250, 195)
LARGE = Size("Large", 2_000, 5_750, 500)
STRESS = Size("Stress", 10_000, 19_750, 1_700)

# The rows timed, with the most seconds each may take at Large. The two steps of an import that are timed alone have the
# limit of importing again, which does both.
LIMITS = {
    "First import": 120.0,
    "Import again, no changes": 2.0,
    "Import one more set": 2.0,
    "Group songs, nothing left to group": 2.0,
    "Find near-misses": 2.0,
    "List every set": 1.0,
    "Slowest question about songs": 1.0,
    "Backup": 1.0,
    "Restore": 1.0,
}

# What made-up titles are made of.
WORDS = """
    after again alone angel autumn better black blood blue breath bridge broken burning candle chain city cold crown
    dance dark daylight devil distant dream drive echo electric empty fade falling fever fire forever garden ghost glass
    golden gravity heart heaven hollow home honey hunger island jungle kingdom ladder last letter light lonely lost
    machine memory midnight mirror moon morning mountain never night ocean paper parade people pretty queen rain red
    river road rose runaway saint season secret shadow shelter silver sister sky sleep smoke soldier stone storm stranger
    summer sunday sweet temple thunder tomorrow tonight velvet violet water whisper wild window winter wonder yellow
""".split()  # noqa: SIM905 - a list of a hundred quoted words is harder to read
# Suffixes of a song's other recordings: most are grouped with it automatically, a demo is a near-miss, and a live one is
# a separate song.
SUFFIXES = (" - Remastered 2011", " - Radio Edit", " (Extended Mix)", " - Single Version", " - Demo", " - Live")


class MadeUpMusic:
    """Songs by made-up artists, with several recordings of some."""

    def __init__(self, rng: random.Random, artists: int) -> None:
        self._rng = rng
        self.artists = [Artist(f"Artist {number}", f"artist-{number}") for number in range(artists)]
        self._titles: set[str] = set()
        self._numbers = itertools.count(1)

    def songs_led_by(self, lead: Artist, recordings: int) -> list[list[Track]]:
        """New songs led by an artist, with that many recordings in all, as a list of each song's recordings."""
        songs: list[list[Track]] = []
        while recordings:
            others = self._rng.choices((0, 1, 2), weights=(80, 15, 5))[0]
            song = self._song(lead, min(1 + others, recordings))
            songs.append(song)
            recordings -= len(song)
        return songs

    def _song(self, lead: Artist, recordings: int) -> list[Track]:
        rng = self._rng
        title = self._title()
        artists = (lead,)
        if rng.random() < 0.2 and (guest := rng.choice(self.artists)) != lead:
            artists = (lead, guest)
        length, year = rng.randrange(150_000, 420_000), rng.randrange(1965, 2026)
        return [
            Track(
                title=title + suffix,
                artists=artists,
                id=f"recording-{(number := next(self._numbers))}",
                isrc=f"XXMUP{number:07}",
                duration_ms=length + rng.randrange(20_000),
                release_date=f"{year}-{rng.randrange(1, 13):02}-{rng.randrange(1, 29):02}",
                local=False,
            )
            for suffix in ("", *rng.sample(SUFFIXES, recordings - 1))
        ]

    def _title(self) -> str:
        """A title no other song has."""
        while True:
            title = " ".join(self._rng.sample(WORDS, self._rng.choice((2, 3, 3, 4)))).title()
            if title not in self._titles:
                self._titles.add(title)
                return title


class MadeUpLibrary:
    """A DJ's set playlists, as a MusicLibrary that answers at once."""

    provider = "made-up"

    def __init__(self, size: Size) -> None:
        rng = random.Random(SEED)
        # A few recordings to an artist, on average.
        music = MadeUpMusic(rng, artists=size.recordings // 8)
        most_played, *others = music.artists
        led = Counter(
            rng.choices(others, weights=_popularity(len(others)), k=size.recordings - size.most_by_one_artist)
        )
        led[most_played] = size.most_by_one_artist
        songs = [song for artist in music.artists for song in music.songs_led_by(artist, led[artist])]

        # Every recording is played once, and the popular ones again and again.
        recordings = [recording for song in songs for recording in song]
        popularity = _popularity(len(recordings))
        rng.shuffle(popularity)
        again = rng.choices(range(len(recordings)), weights=popularity, k=size.sets * TRACKS_PER_SET - len(recordings))
        times = Counter(again)
        plays = [recording for at, recording in enumerate(recordings) for _ in range(1 + times[at])]
        # Dealt out like cards, one to each set in turn. A song's plays are next to each other, and fewer than the sets,
        # so no set holds a song twice.
        hands = [plays[start :: size.sets] for start in range(size.sets)]
        rng.shuffle(hands)

        self._items: dict[str, list[Item]] = {}
        self._playlists: list[Playlist] = []
        for number, hand in enumerate(hands):
            rng.shuffle(hand)
            # The last is a week before today, and the others go back from it, two a week.
            self._add(rng, TODAY - timedelta(days=(size.sets - number + 1) * 7 // 2), hand)
        self._rng = rng
        self._music = music

    def add_one_more_set(self) -> None:
        """Add a set after all the others: mostly songs played before, with two new ones by the most-played artist."""
        known = self._rng.choice(list(self._items.values()))[: TRACKS_PER_SET - 2]
        new = [song[0] for _ in range(2) for song in self._music.songs_led_by(self._music.artists[0], 1)]
        self._add(self._rng, TODAY - timedelta(days=3), [*known, *new])

    def _add(self, rng: random.Random, set_date: date, items: list[Track] | list[Item]) -> None:
        theme = rng.choice(("Xmas", "Halloween", "Summer")) if rng.random() < 0.1 else None
        name = SetName(f"Venue {rng.randrange(VENUES) + 1}", set_date, theme).playlist_name()
        playlist = Playlist(id=f"playlist-{name}", name=name, owner="dj", owned=True, change_marker="1")
        self._playlists.append(playlist)
        self._items[playlist.id] = list(items)

    def playlists(self) -> list[Playlist | UnreadableListing]:
        return list(self._playlists)

    def items(self, playlist: str) -> list[Item]:
        return self._items[playlist]


def _popularity(count: int) -> list[float]:
    """How often each of a number of things is chosen, compared with the others: a few often, and most rarely."""
    return [rank**-0.7 for rank in range(1, count + 1)]


class MadeUpDJ:
    """Answers an import's questions at once. The made-up playlists raise only three of them."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        return frozenset(question.names)

    def confirm_themes(self, question: ConfirmThemes) -> frozenset[str]:
        return frozenset(question.themes)

    def resolve_near_misses(self, question: NearMisses) -> list[bool | None]:
        """One song when only the suffixes differ, and otherwise two with titles that happen to be alike."""
        return [_without_suffix(pair.first.title) == _without_suffix(pair.second.title) for pair in question.pairs]

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        raise _unexpected(question)

    def keep_episode(self, question: KeepEpisode) -> bool:
        raise _unexpected(question)

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        raise _unexpected(question)

    def resolve_odd_name(self, question: OddName) -> SetName | None:
        raise _unexpected(question)

    def resolve_venue_spelling(self, question: VenueSpelling) -> str | None:
        raise _unexpected(question)

    def resolve_theme_spelling(self, question: ThemeSpelling) -> str | None:
        raise _unexpected(question)

    def resolve_duplicate_set(self, question: DuplicateSet) -> int | None:
        raise _unexpected(question)


def _without_suffix(title: str) -> str:
    return title.partition(" - ")[0].partition(" (")[0]


def _unexpected(question: object) -> AssertionError:
    return AssertionError(f"the made-up playlists shouldn't raise {question}")


@dataclass(frozen=True)
class Results:
    size: Size
    counts: dict[str, int]
    """What the archive holds after the first import."""
    seconds: dict[str, float]
    """How long each row of LIMITS took."""


def benchmark(size: Size, folder: Path) -> Results:
    """Build an archive of the size in the folder, and time what SetLedger does with it."""
    library = MadeUpLibrary(size)
    with open_archive(folder / "archive.db") as archive:

        def run_import() -> None:
            import_from_history(archive, library, MadeUpDJ(), TODAY)

        seconds = {"First import": _timed(run_import)}
        counts = _counts(archive)
        seconds["Import again, no changes"] = _timed(run_import)
        library.add_one_more_set()
        seconds["Import one more set"] = _timed(run_import)
        seconds["Group songs, nothing left to group"] = _timed(archive.group_songs)
        seconds["Find near-misses"] = _timed(archive.near_misses)
        seconds["List every set"] = _timed(lambda: sets(archive, TODAY, limit=size.sets + 1))
        questions: list[Callable[[], object]] = [
            lambda: find_songs(archive, TODAY),
            lambda: play_counts(archive, TODAY, by="song"),
            lambda: play_counts(archive, TODAY, by="artist"),
            lambda: play_counts(archive, TODAY, by="venue"),
            lambda: rediscoveries(archive, TODAY),
        ]
        seconds["Slowest question about songs"] = max(_timed(question) for question in questions)
        seconds["Backup"] = _timed(archive.backup)
        newest = backups(archive)[0]
        seconds["Restore"] = _timed(lambda: restore(archive, newest))
    return Results(size, counts, seconds)


def _timed(run: Callable[[], object]) -> float:
    """How many seconds it takes, with no title read yet, as when a command starts: SetLedger remembers those it has
    read until it ends, so one import here would make the next look quicker than it is.
    """
    domain._song_title.cache_clear()
    start = time.perf_counter()
    run()
    return time.perf_counter() - start


def _counts(archive: Archive) -> dict[str, int]:
    recordings, placed = archive.placed_recordings()
    return {
        "Sets": sets(archive, TODAY).total,
        "Track occurrences": len(placed),
        "Different recordings": len(recordings),
        "Most recordings with one lead artist": max(Counter(found.artists[0] for found in recordings).values()),
    }


def table(results: list[Results]) -> str:
    """The results as a table, with a column for each size and each time over its limit at Large marked."""
    rows = [["", *(result.size.name for result in results), "Limit at Large"]]
    rows += [[row, *(f"{result.counts[row]:,}" for result in results), ""] for row in results[0].counts]
    for row, limit in LIMITS.items():
        times = [
            f"{'OVER ' if result.size is LARGE and result.seconds[row] > limit else ''}{_written(result.seconds[row])}"
            for result in results
        ]
        rows.append([row, *times, f"{limit:.0f} s"])
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return "\n".join(
        "  ".join(
            [row[0].ljust(widths[0]), *(cell.rjust(width) for cell, width in zip(row[1:], widths[1:], strict=True))]
        )
        for row in rows
    )


def _written(seconds: float) -> str:
    return f"{seconds * 1000:.0f} ms" if seconds < 0.1 else f"{seconds:.2f} s" if seconds < 10 else f"{seconds:.0f} s"


def main() -> None:
    parser = argparse.ArgumentParser(description="Time the archive on made-up archives of increasing size.")
    parser.add_argument("--stress", action="store_true", help="add an archive of 10,000 sets, which takes minutes more")
    options = parser.parse_args()
    results: list[Results] = []
    for size in [SMALL, TYPICAL, LARGE, *([STRESS] if options.stress else [])]:
        print(f"Timing {size.name}: {size.sets:,} sets...", file=sys.stderr, flush=True)
        with tempfile.TemporaryDirectory(prefix="setledger-benchmark-") as folder:
            results.append(benchmark(size, Path(folder)))
    print(table(results))
    if any(result.seconds[row] > limit for result in results if result.size is LARGE for row, limit in LIMITS.items()):
        print("\nOVER: over its limit. Run this again with the Mac idle. The README says what to do if it still is.")


if __name__ == "__main__":
    main()
