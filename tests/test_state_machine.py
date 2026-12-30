"""The archive's core rules hold whatever the DJ does to it, in whatever order: a Hypothesis state machine that runs
random sequences of operations and checks the rules after every step.

When one breaks, it prints a shortened sequence that shows how.
"""

import contextlib
import dataclasses
import itertools
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import ClassVar

import pytest
from hypothesis import event, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
)
from support import DJ, TODAY, FakeMusicLibrary, every_set, local_file, made_up_track, set_playlist

from setledger import domain
from setledger.domain import Recording
from setledger.music_library import Track
from setledger.operations import ImportSummary, NearMisses, import_from_history, link_local_file, ungroup
from setledger.storage import open_archive

pytestmark = pytest.mark.generates_sequences

# Each streamed track's title, by a name for its provider ID. Some are one song automatically, others are near-misses.
_STREAMED = {
    "single": "Anthem",
    "album": "Anthem",
    "radio edit": "Anthem - Radio Edit",
    "extended mix": "Anthem (Extended Mix)",
    "remaster": "Anthem - 2011 Remaster",
    "demo": "Anthem - Demo",
    "old demo": "Anthem - 1999 Demo",
}
_LOCAL_FILES = ["my edit", "my other edit"]
# Fewer than the streamed tracks, so some always turn out to be the same recording once their ISRCs appear.
_ISRCS = ["GBAAA2500001", "GBAAA2500002", "GBAAA2500003"]
# Each track has a length of its own, so what the archive or a question holds shows which track it came from.
_LENGTHS = {name: 200_000 + at for at, name in enumerate([*_STREAMED, *_LOCAL_FILES])}
_NAMES = {length: name for name, length in _LENGTHS.items()}


@dataclass(frozen=True)
class _SetPlaylist:
    tracks: list[str]
    with_isrcs: list[str]
    """The tracks the provider gives an ISRC for this time. Any not in the playlist make no difference."""


def _set_playlists(fewest: int) -> st.SearchStrategy[_SetPlaylist]:
    return st.builds(
        _SetPlaylist,
        st.lists(st.sampled_from([*_STREAMED, *_LOCAL_FILES]), min_size=fewest, max_size=5, unique=True),
        st.lists(st.sampled_from(list(_STREAMED)), max_size=3, unique=True),
    )


_new_sets = st.lists(_set_playlists(1), min_size=1, max_size=2)
_near_miss_answers = st.lists(st.sampled_from([True, False, None]), min_size=1, max_size=5)
# Drawn from the record as it is when the step runs, so a step names the tracks it's about.
_archived_tracks = st.runner().flatmap(lambda machine: st.sampled_from(machine.tracks()))
_archived_streamed = st.runner().flatmap(lambda machine: st.sampled_from(machine.streamed_tracks()))
_archived_local_files = st.runner().flatmap(lambda machine: st.sampled_from(machine.local_files()))


class _SetLedger(RuleBasedStateMachine):
    """What the DJ does to an archive, and the test's own record of what it should hold.

    The record says which tracks each set holds and which the DJ kept apart. Neither is read from the archive, or a lost
    answer would go unnoticed. Which recordings are one song is read from it, as working that out would copy the code.
    """

    empty_archive: ClassVar[Path]
    """An empty archive, for each sequence to start with a copy of."""

    def __init__(self) -> None:
        super().__init__()
        self._folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        path = Path(self._folder.name) / "archive.db"
        shutil.copyfile(self.empty_archive, path)
        self.archive = open_archive(path)
        self.library = FakeMusicLibrary()
        self.isrcs: dict[str, str] = {}
        """The ISRC of each streamed track, whether or not the provider has given it yet."""
        self.sets: dict[date, list[str]] = {}
        """The tracks each set should hold, in order."""
        self.isrc_given: set[str] = set()
        """The tracks the provider has given an ISRC for."""
        self.kept_apart: set[frozenset[str]] = set()
        """Each two tracks whose recordings the DJ has kept apart."""
        self.next_import_can_group = False
        """Whether something since the last import, or a merge in it, took a recording out of a song (#195)."""
        self.happened: set[str] = set()
        """What the sequence reached, for --hypothesis-show-statistics."""
        self.stored: list[domain.Set] = []
        """Every set the archive holds, with its recordings and their songs."""
        self.songs_apart: set[frozenset[int]] = set()
        """Each two songs the archive keeps apart."""
        self.archived: dict[str, Recording] = {}
        """Each recording the archive's sets hold, by which one the record says it is."""

    def teardown(self) -> None:
        for what in self.happened:
            event(what)
        self.archive.close()
        self._folder.cleanup()

    # What the record says.

    def tracks(self) -> list[str]:
        """The tracks its sets hold, once each."""
        return sorted({name for names in self.sets.values() for name in names})

    def streamed_tracks(self) -> list[str]:
        """Never empty, as the first set has more tracks than there are local files."""
        return [name for name in self.tracks() if name in _STREAMED]

    def local_files(self) -> list[str]:
        return [name for name in self.tracks() if name in _LOCAL_FILES]

    def recording_of(self, name: str) -> str:
        """Which recording a track plays: two whose ISRCs have been given, and are the same, play one recording."""
        return self.isrcs[name] if name in self.isrc_given else name

    def pairs_kept_apart(self) -> set[frozenset[str]]:
        """The recordings the DJ has kept apart, without any that turned out to be the same one."""
        pairs = {frozenset(map(self.recording_of, pair)) for pair in self.kept_apart}
        return {pair for pair in pairs if len(pair) == 2}

    # What the archive holds.

    def look(self) -> None:
        """Read the archive, as every step must once it's done. It's read once a step, as that's most of the time taken.

        Fails unless each set holds what the record says, in order.
        """
        self.stored = every_set(self.archive, TODAY)
        self.songs_apart = self.archive.songs([])[1]
        assert [each.set_date for each in self.stored] == list(self.sets)
        found: dict[str, Recording] = {}
        for each, names in zip(self.stored, self.sets.values(), strict=True):
            for track, name in zip(each.tracks, names, strict=True):
                assert isinstance(track, Recording)
                recording = self.recording_of(name)
                assert found.setdefault(recording, track) == track
                # A recording two tracks turned out to share keeps the title of either.
                assert self.recording_of(_name(track)) == recording
                assert track.title == _track(_name(track)).title
                assert track.isrc == (self.isrcs[name] if name in self.isrc_given else None)
        assert len({track.id for track in found.values()}) == len(found)
        self.archived = found

    # What the DJ does.

    # The other steps need something archived, so every sequence starts with an import. With only one or two tracks, most
    # would have nothing to group.
    @initialize(
        isrcs=st.fixed_dictionaries({name: st.sampled_from(_ISRCS) for name in _STREAMED}),
        new_set=_set_playlists(3),
        near_misses=_near_miss_answers,
    )
    def first_import(self, isrcs: dict[str, str], new_set: _SetPlaylist, near_misses: list[bool | None]) -> None:
        self.isrcs = isrcs
        self.import_new_set_playlists([new_set], near_misses)

    @rule(new_sets=_new_sets, near_misses=_near_miss_answers)
    def import_new_set_playlists(self, new_sets: list[_SetPlaylist], near_misses: list[bool | None]) -> None:
        before = {self.recording_of(name) for name in self.tracks()}
        for new_set in new_sets:
            set_date = date(2025, 1, 1) + timedelta(days=len(self.sets))
            with_isrcs = set(new_set.tracks) & set(new_set.with_isrcs)
            tracks = [_track(name, self.isrcs[name] if name in with_isrcs else None) for name in new_set.tracks]
            self.library.add(set_playlist(f"DD Rock {set_date:%Y.%m.%d}"), [*tracks])
            self.sets[set_date] = new_set.tracks
            self.isrc_given |= with_isrcs
        dj = _RecordingAnswers(self, near_misses)

        summary = import_from_history(self.archive, self.library, dj, TODAY)

        self.look()
        assert summary.performed == len(new_sets)
        self.check_summary(summary, dj)
        self.next_import_can_group = bool(summary.separated)
        self.note_what_happened(before, summary, dj)

    # So one import often groups a recording that then turns out to be another, which the summary has to follow.
    @rule(
        new_set=_set_playlists(1),
        isrcs_appear_for=st.lists(st.sampled_from(list(_STREAMED)), min_size=2, max_size=5, unique=True),
        near_misses=_near_miss_answers,
    )
    def import_a_set_and_then_one_where_isrcs_appear(
        self, new_set: _SetPlaylist, isrcs_appear_for: list[str], near_misses: list[bool | None]
    ) -> None:
        self.import_new_set_playlists([new_set, _SetPlaylist(isrcs_appear_for, isrcs_appear_for)], near_misses)

    @rule()
    def import_again(self) -> None:
        # Once a recording is taken out of a song, by the DJ or a merge, the next import can group those left with others
        # (#195). Until that's fixed, the import after that one is checked.
        if self.next_import_can_group:
            self.import_new_set_playlists([], [None])
        sets, songs_apart = self.stored, self.songs_apart
        dj = _RecordingAnswers(self, [None])

        summary = import_from_history(self.archive, self.library, dj, TODAY)

        self.look()
        assert self.stored == sets
        assert self.songs_apart == songs_apart
        assert (summary.performed, summary.already_archived) == (0, len(self.sets))
        assert (summary.grouped, summary.separated, summary.overruled) == ((), (), ())
        # Nothing asked about is one song already, or two the DJ has kept apart, whichever recordings of them are asked.
        for first, second in dj.asked_about:
            assert first.song != second.song
            assert frozenset({first.song, second.song}) not in songs_apart

    @rule(track=_archived_tracks)
    def ungroup(self, track: str) -> None:
        recording = self.archived[self.recording_of(track)]
        others = [other for other in self.archived.values() if other.song == recording.song and other != recording]

        undone = ungroup(self.archive, recording.id)

        self.look()
        assert undone.was_grouped == bool(others)
        self.kept_apart |= {frozenset({_name(recording), _name(other)}) for other in others}
        if others:
            self.next_import_can_group = True
            self.happened.add("ungrouped a recording from others")

    # The next two do what once put a kept-apart pair in one song (#150), as random steps seldom come to it.

    @rule(track=_archived_streamed, new_set=_set_playlists(1), near_misses=_near_miss_answers)
    def ungroup_a_track_that_then_turns_out_to_be_others(
        self, track: str, new_set: _SetPlaylist, near_misses: list[bool | None]
    ) -> None:
        self.ungroup(track)
        same = [name for name in _STREAMED if self.isrcs[name] == self.isrcs[track]]
        self.import_new_set_playlists([new_set, _SetPlaylist(same, with_isrcs=same)], near_misses)

    @precondition(lambda self: self.local_files())
    @rule(file=_archived_local_files, to_the_song_of=_archived_tracks)
    def link_local_file(self, file: str, to_the_song_of: str) -> None:
        song, song_before = self.archived[self.recording_of(to_the_song_of)].song, self.archived[file].song
        of_the_song = {name for name, found in self.archived.items() if found.song == song and name != file}

        link_local_file(self.archive, self.archived[file].id, song)

        self.look()
        assert self.archived[file].song == song
        # The link is a newer answer about the file and that song.
        replaced = {
            pair
            for pair in self.kept_apart
            if file in pair and set(map(self.recording_of, pair - {file})) <= of_the_song
        }
        self.kept_apart -= replaced
        if song != song_before:
            self.happened.add("linked a local file to another song")
        if replaced:
            self.happened.add("linked a local file to a song it was kept apart from")

    @precondition(lambda self: self.local_files())
    @rule(file=_archived_local_files, to_the_song_of=_archived_tracks, then_to_the_song_of=_archived_tracks)
    def link_a_local_file_ungroup_it_and_link_it_again(
        self, file: str, to_the_song_of: str, then_to_the_song_of: str
    ) -> None:
        self.link_local_file(file, to_the_song_of)
        self.ungroup(file)
        self.link_local_file(file, then_to_the_song_of)

    # What must always hold.

    @invariant()
    def recordings_kept_apart_are_never_in_one_song(self) -> None:
        songs_apart = {
            frozenset(self.archived[recording].song for recording in pair) for pair in self.pairs_kept_apart()
        }
        assert all(len(songs) == 2 for songs in songs_apart)
        # The archive remembers every answer the DJ gave, and no other.
        assert self.songs_apart == songs_apart

    @invariant()
    def the_database_is_sound(self) -> None:
        # Read directly, as no operation shows either.
        with contextlib.closing(sqlite3.connect(f"{self.archive.path.as_uri()}?mode=ro", uri=True)) as connection:
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            without_recordings = "SELECT id FROM songs WHERE id NOT IN (SELECT song_id FROM recordings)"
            assert connection.execute(without_recordings).fetchall() == []

    def check_summary(self, summary: ImportSummary, dj: _RecordingAnswers) -> None:
        """What the summary says is so once the import is done, however its merges changed what it did before them."""
        now = {recording.id: recording for recording in self.archived.values()}
        grouped = [(found.recording, found.with_recording) for found in summary.grouped]
        separated = [(found.recording, found.from_recording) for found in summary.separated]
        for reported in itertools.chain(*grouped, *separated):
            assert reported.title == now[reported.id].title
        assert all(first.id != second.id and now[first.id].song == now[second.id].song for first, second in grouped)
        assert all(now[first.id].song != now[second.id].song for first, second in separated)
        for pairs in (grouped, separated):
            assert len({(first.id, second.id) for first, second in pairs}) == len(pairs)
        # Two the DJ said are one song are, unless the summary says other answers keep them apart.
        overruled = {(pair.first.id, pair.second.id) for pair in summary.overruled}
        for first, second in dj.said_one_song:
            assert (now[first.id].song != now[second.id].song) == ((first.id, second.id) in overruled)

    def note_what_happened(self, before: set[str], summary: ImportSummary, dj: _RecordingAnswers) -> None:
        # A track archived without its ISRC, now the recording of another that was archived with it.
        if any(self.recording_of(name) in before - {name} for name in before & _STREAMED.keys()):
            self.happened.add("two archived recordings turned out to be the same one")
        if summary.grouped:
            self.happened.add("grouped automatically")
        if summary.separated:
            self.happened.add("a merge took a recording out of a song")
        if summary.overruled:
            self.happened.add("a near-miss answer was overruled")
        if dj.asked_about:
            self.happened.add("asked about a near-miss")
        if dj.said_one_song:
            self.happened.add("said a near-miss is one song")


class _RecordingAnswers(DJ):
    """Answers near-misses with the given answers in turn, from the first again when they run out, and keeps those it
    says aren't one song in the test's record."""

    def __init__(self, record: _SetLedger, answers: list[bool | None]) -> None:
        super().__init__()
        self._record = record
        self._answers = itertools.cycle(answers)
        self.asked_about: list[tuple[Recording, Recording]] = []
        self.said_one_song: list[tuple[Recording, Recording]] = []

    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        answers = tuple(next(self._answers) for _ in question.pairs)
        already_apart = self._record.pairs_kept_apart()
        for pair, answer in zip(question.pairs, answers, strict=True):
            names = frozenset({_name(pair.first), _name(pair.second)})
            assert frozenset(map(self._record.recording_of, names)) not in already_apart
            self.asked_about.append((pair.first, pair.second))
            if answer:
                self.said_one_song.append((pair.first, pair.second))
            elif answer is False:
                self._record.kept_apart.add(names)
                self._record.happened.add("kept a near-miss apart")
        return answers


@pytest.fixture(autouse=True)
def _empty_archive(migrated_archive: Path) -> None:
    # Hypothesis makes each state machine itself, so it can't be given the archive.
    _SetLedger.empty_archive = migrated_archive


def _track(name: str, isrc: str | None = None) -> Track:
    if name in _LOCAL_FILES:
        return dataclasses.replace(local_file(name), duration_ms=_LENGTHS[name])
    return dataclasses.replace(
        made_up_track(_STREAMED[name], "Artist A"), id=f"recording-{name}", isrc=isrc, duration_ms=_LENGTHS[name]
    )


def _name(recording: Recording) -> str:
    """The name of the track a recording was first archived from."""
    assert recording.duration_ms is not None
    return _NAMES[recording.duration_ms]


TestCoreRules = _SetLedger.TestCase
# Each sequence opens an archive of its own, and each import backs it up, so there are fewer than usual.
TestCoreRules.settings = settings(max_examples=30, stateful_step_count=14, deadline=None)
