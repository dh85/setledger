"""Recordings the DJ has kept apart are never in one song, whatever happens in whatever order."""

import dataclasses
import itertools
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from support import DJ, FakeMusicLibrary, made_up_track, set_playlist

from setledger.domain import Recording
from setledger.music_library import Artist, Item, Track
from setledger.operations import NearMisses, import_from_history, link_local_file, sets, ungroup
from setledger.storage import Archive, open_archive

TODAY = date(2026, 12, 28)

# Provider IDs' titles. Some are one song automatically, and the others are near-misses.
_TITLES = ["Anthem", "Anthem - Radio Edit", "Anthem - Demo", "Anthem (Extended Mix)", "Anthem - 1999 Demo", "Anthem"]
_LOCAL_FILES = ["my edit", "my other edit"]


@dataclass(frozen=True)
class _Import:
    """An import of a new set, and whether the DJ says each near-miss it asks about is one song, in turn."""

    streamed: list[int]
    """Its streamed tracks, each by where its title is in _TITLES, with no ISRC."""
    local_files: list[str]
    near_misses: list[bool | None]


@dataclass(frozen=True)
class _SameRecordings:
    """An import where tracks come with others' ISRCs, so they turn out to be the same recordings, a set for each."""

    pairs: list[tuple[int, int]]
    """Each track with the one it's the same as."""
    near_misses: list[bool | None]


@dataclass(frozen=True)
class _Ungroup:
    recording: int
    """Which of the archive's recordings, counted round them."""


@dataclass(frozen=True)
class _Link:
    local_file: int
    """Which of the archive's local files, counted round them."""
    recording: int
    """The recording whose song it's linked to, counted round the archive's recordings."""


type _Change = _Import | _SameRecordings | _Ungroup | _Link

_tracks = st.integers(0, len(_TITLES) - 1)
_answers = st.lists(st.sampled_from([True, False, None]), min_size=1, max_size=5)
_imports = st.builds(
    _Import,
    st.lists(_tracks, min_size=1, max_size=6, unique=True),
    st.lists(st.sampled_from(_LOCAL_FILES), max_size=2, unique=True),
    _answers,
)
_changes = st.lists(
    st.one_of(
        _imports,
        st.builds(_SameRecordings, st.lists(st.tuples(_tracks, _tracks), min_size=1, max_size=3), _answers),
        st.builds(_Ungroup, st.integers(0, 7)),
        st.builds(_Link, st.integers(0, 1), st.integers(0, 7)),
    ),
    min_size=2,
    max_size=10,
)


class _AnsweringInTurn(DJ):
    """Answers near-misses with the given answers in turn, from the first again when they run out."""

    def __init__(self, answers: list[bool | None]) -> None:
        super().__init__()
        self._answers = itertools.cycle(answers)

    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        return tuple(next(self._answers) for _ in question.pairs)


def _streamed(track: int, isrc: str | None = None) -> Track:
    return dataclasses.replace(made_up_track(_TITLES[track], "Artist A"), id=f"recording-{track}", isrc=isrc)


def _local_file(title: str) -> Track:
    return dataclasses.replace(made_up_track(title), id=None, artists=(Artist(None, None),), local=True)


def _import(archive: Archive, library: FakeMusicLibrary, dj: DJ, *new_sets: list[Item]) -> None:
    for tracks in new_sets:
        set_date = date(2025, 1, 1) + timedelta(days=len(library.listed))
        library.add(set_playlist(f"DD Rock {set_date:%Y.%m.%d}"), tracks)

    summary = import_from_history(archive, library, dj, TODAY)

    # What the summary says is so once the import is done, however its merges changed what it did before them.
    now = {recording.id: recording for recording in _recordings(archive)}
    grouped = [(found.recording, found.with_recording) for found in summary.grouped]
    separated = [(found.recording, found.from_recording) for found in summary.separated]
    for reported in itertools.chain(*grouped, *separated):
        assert reported.title == now[reported.id].title
    assert all(first.id != second.id and now[first.id].song == now[second.id].song for first, second in grouped)
    assert all(now[first.id].song != now[second.id].song for first, second in separated)
    for pairs in (grouped, separated):
        assert len({(first.id, second.id) for first, second in pairs}) == len(pairs)


def _recordings(archive: Archive) -> list[Recording]:
    found = {track for each in sets(archive, TODAY) for track in each.tracks if isinstance(track, Recording)}
    return sorted(found, key=lambda recording: recording.id)


def _change(archive: Archive, library: FakeMusicLibrary, change: _Change) -> None:
    recordings = _recordings(archive)
    match change:
        case _Import(streamed, local_files, near_misses):
            tracks: list[Item] = [*map(_streamed, streamed), *map(_local_file, local_files)]
            _import(archive, library, _AnsweringInTurn(near_misses), tracks)
        case _SameRecordings(pairs, near_misses):
            new_sets: list[list[Item]] = [
                [_streamed(track, f"GBAAA250000{same_as}") for track in (same_as, track)] for track, same_as in pairs
            ]
            _import(archive, library, _AnsweringInTurn(near_misses), *new_sets)
        case _Ungroup(recording):
            ungroup(archive, recordings[recording % len(recordings)].id)
        case _Link(local_file, recording):
            local_files = [recording for recording in recordings if recording.local]
            if local_files:
                song = recordings[recording % len(recordings)].song
                link_local_file(archive, local_files[local_file % len(local_files)].id, song)


# The fixture is only copied from, so every example can share it. Each opens its own archive, which takes a while.
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(first=_imports, changes=_changes)
# The two ways a kept-apart pair once ended up in one song (#150), as random changes don't always find them.
# A track turns out to be one grouped with what it was ungrouped from.
@example(
    first=_Import([1], [], [None]),
    changes=[_Import([0], [], [None]), _Ungroup(1), _Import([3], [], [None]), _SameRecordings([(0, 3)], [None])],
)
# A local file is linked again to the song it was ungrouped from.
@example(first=_Import([0], ["my edit"], [None]), changes=[_Link(0, 0), _Ungroup(1), _Link(0, 0)])
def test_recordings_kept_apart_are_never_in_one_song(
    migrated_archive: Path, first: _Import, changes: list[_Change]
) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "archive.db"
        shutil.copyfile(migrated_archive, path)
        with open_archive(path) as archive:
            library = FakeMusicLibrary()
            for change in [first, *changes]:
                _change(archive, library, change)

                # Two songs for each pair kept apart, not one.
                _, apart = archive.songs([])
                assert {len(songs) for songs in apart} <= {2}
