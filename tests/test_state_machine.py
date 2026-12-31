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
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import ClassVar, Literal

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
from support import DJ, TODAY, FakeMusicLibrary, every_set, local_file, set_playlist

from setledger import domain
from setledger.domain import Recording, SetName, Status, UnknownTrack
from setledger.music_library import Artist, Episode, Item, Playlist, Track, UnavailableItem
from setledger.operations import (
    ConfirmThemes,
    ConfirmVenueNames,
    DuplicateSet,
    ImportSummary,
    KeepEpisode,
    NearMisses,
    OddName,
    ReplaceUnavailable,
    SongTwice,
    backups,
    import_from_history,
    link_local_file,
    play_counts,
    restore,
    ungroup,
)
from setledger.storage import Archive, Backup, open_archive

pytestmark = pytest.mark.generates_sequences


@dataclass(frozen=True)
class _Streamed:
    provider: str
    id: str
    title: str
    artists: tuple[str, ...]


# Each streamed track, by a name of its own. Some of a provider's are one song automatically, others are near-misses. The
# second provider gives its tracks and artists IDs the first gives to others, so mistaking one for the other shows.
_STREAMED = {
    "single": _Streamed("fake", "1", "Anthem", ("Artist A",)),
    "album": _Streamed("fake", "2", "Anthem", ("Artist A",)),
    "radio edit": _Streamed("fake", "3", "Anthem - Radio Edit", ("Artist A",)),
    "extended mix": _Streamed("fake", "4", "Anthem (Extended Mix)", ("Artist A",)),
    "remaster": _Streamed("fake", "5", "Anthem - 2011 Remaster", ("Artist A",)),
    "demo": _Streamed("fake", "6", "Anthem - Demo", ("Artist A", "Artist B")),
    "old demo": _Streamed("fake", "7", "Anthem - 1999 Demo", ("Artist A",)),
    "other single": _Streamed("other", "1", "Ballad", ("Artist C",)),
    "other radio edit": _Streamed("other", "3", "Ballad - Radio Edit", ("Artist C",)),
    "other demo": _Streamed("other", "6", "Ballad - Demo", ("Artist C", "Artist D")),
}
_ARTIST_IDS = {"Artist A": "1", "Artist B": "2", "Artist C": "1", "Artist D": "2"}
_PROVIDERS = ["fake", "other"]
# The artist each local file credits, if any. One is named like a streamed artist, so in a song with them it's them.
_LOCAL_FILES = {"my edit": None, "my other edit": "Artist A"}
_EPISODES = ["an interview", "a podcast"]
_UNAVAILABLE = "unavailable"
# Fewer than the streamed tracks, so some always turn out to be the same recording once their ISRCs appear.
_ISRCS = ["GBAAA2500001", "GBAAA2500002", "GBAAA2500003"]
# Each track has a length of its own, so what the archive or a question holds shows which track it came from.
_LENGTHS = {name: 200_000 + at for at, name in enumerate([*_STREAMED, *_LOCAL_FILES])}
_NAMES = {length: name for name, length in _LENGTHS.items()}
_VENUES = ["DD Rock", "Pepsi Blues", "Peaches & Cream"]


@dataclass(frozen=True)
class _SetPlaylist:
    provider: str
    venue: str
    planned: bool
    items: list[str]
    with_isrcs: list[str]
    """The tracks the provider gives an ISRC for this time. Any not in the playlist make no difference."""

    def has_isrc(self, name: str) -> bool:
        return name in _STREAMED and name in self.with_isrcs


# Why the DJ has left a set for later.
type _WhyLeft = Literal["unavailable items", "a song twice"]


@dataclass(frozen=True)
class _AsItWas:
    """The archive's contents at some point, and all the test's record said of them. A restore goes back to both.

    The set playlists aren't in it, as a restore changes nothing in the provider.
    """

    contents: list[str]
    sets: dict[SetName, list[str]]
    change_markers: dict[SetName, str]
    isrc_given: set[str]
    kept_apart: set[frozenset[str]]
    confirmed_venues: set[str]
    left_for_later: dict[SetName, _WhyLeft]
    next_import_can_change: set[str]


@dataclass(frozen=True)
class _BackedUp:
    backup: Backup
    of: _AsItWas
    by_a_restore: bool


# How the DJ answers about a song twice: played each time, only its first or last position is right, or later.
type _SongTwiceAnswer = Literal["each", "first", "last", "later"]


@dataclass(frozen=True)
class _Answers:
    """How the DJ answers each kind of question in turn, from the first answer again when they run out."""

    near_misses: list[bool | None]
    can_replace: list[bool]
    """Whether they'll replace a set's unavailable items, so it waits."""
    keep_episodes: list[bool]
    songs_twice: list[_SongTwiceAnswer]


_LATER = _Answers(near_misses=[None], can_replace=[True], keep_episodes=[True], songs_twice=["later"])


def _tracks_from(provider: str) -> list[str]:
    return [name for name, track in _STREAMED.items() if track.provider == provider]


def _with_unusual_items(tracks: list[str], unusual: list[tuple[str | None, int]]) -> list[str]:
    """The tracks with each unusual item put in at its position, or the first track again for None."""
    items = list(tracks)
    for item, position in unusual:
        items.insert(position, item or tracks[0])
    return items


def _set_playlists(provider: str, fewest: int) -> st.SearchStrategy[_SetPlaylist]:
    return st.builds(
        _SetPlaylist,
        st.just(provider),
        st.sampled_from(_VENUES),
        planned=st.sampled_from([False, False, False, True]),
        items=st.builds(
            _with_unusual_items,
            st.lists(
                st.sampled_from([*_tracks_from(provider), *_LOCAL_FILES]), min_size=fewest, max_size=5, unique=True
            ),
            st.lists(
                st.tuples(st.sampled_from([None, *_EPISODES, _UNAVAILABLE]), st.integers(0, 5)),
                max_size=2,
            ),
        ),
        with_isrcs=st.lists(st.sampled_from(_tracks_from(provider)), max_size=3, unique=True),
    )


def _answers(*, can_wait: bool) -> st.SearchStrategy[_Answers]:
    songs_twice: list[_SongTwiceAnswer] = ["each", "first", "last"]
    return st.builds(
        _Answers,
        near_misses=st.lists(st.sampled_from([True, False, None]), min_size=1, max_size=5),
        can_replace=st.lists(st.booleans(), min_size=1, max_size=2) if can_wait else st.just([False]),
        keep_episodes=st.lists(st.booleans(), min_size=1, max_size=2),
        songs_twice=st.lists(
            st.sampled_from([*songs_twice, "later"] if can_wait else songs_twice), min_size=1, max_size=3
        ),
    )


_any_answers = _answers(can_wait=True)
_answers_that_settle = _answers(can_wait=False)
# Most from the first, where most of the tracks are.
_providers = st.sampled_from(["fake", "fake", "other"])
_new_sets = _providers.flatmap(lambda provider: st.lists(_set_playlists(provider, 1), min_size=1, max_size=2))
_new_set_and_isrcs = _providers.flatmap(
    lambda provider: st.tuples(
        _set_playlists(provider, 1),
        st.lists(st.sampled_from(_tracks_from(provider)), min_size=2, max_size=5, unique=True),
    )
)
# Drawn from the record as it is when the step runs, so a step names the tracks and sets it's about.
_archived_tracks = st.runner().flatmap(lambda machine: st.sampled_from(machine.tracks()))
_archived_local_files = st.runner().flatmap(lambda machine: st.sampled_from(machine.local_files()))
_archived_streamed_and_new_set = (
    st.runner()
    .flatmap(lambda machine: st.sampled_from(machine.streamed_tracks()))
    .flatmap(lambda track: st.tuples(st.just(track), _set_playlists(_STREAMED[track].provider, 1)))
)
# With None for its items left as they are.
_archived_set_and_edited_items = (
    st.runner()
    .flatmap(lambda machine: st.sampled_from(list(machine.sets)))
    .flatmap(
        lambda name: st.tuples(
            st.just(name),
            st.none()
            | st.runner().flatmap(
                lambda machine: st.lists(
                    st.sampled_from(
                        [*_tracks_from(machine.playlists[name].provider), *_LOCAL_FILES, *_EPISODES, _UNAVAILABLE]
                    ),
                    max_size=4,
                    unique=True,
                )
            ),
        )
    )
)
# Counted back from the newest, which is 0.
_backups = st.runner().flatmap(lambda machine: st.integers(0, len(machine.backed_up) - 1))
_set_left_for_later_and_replacement = st.runner().flatmap(
    lambda machine: st.sampled_from(list(machine.left_for_later)).flatmap(
        lambda name: st.tuples(
            st.just(name),
            st.none() | st.sampled_from([*_tracks_from(machine.playlists[name].provider), *_LOCAL_FILES]),
        )
    )
)
# Another set, one at a new venue, an odd name and no set at all: each would be asked about or imported if it were new.
_new_names = st.sampled_from(["DD Rock 2024.06.01", "The Vault 2024.06.01", "DD Rock 1.6.2024", "Old favourites"])


class _SetLedger(RuleBasedStateMachine):
    """What the DJ does to an archive, and the test's own record of what it should hold.

    The record says what each set holds and which recordings the DJ kept apart. Neither is read from the archive, or a
    lost answer would go unnoticed. Which recordings are one song is read from it, as working that out would copy the
    code.
    """

    empty_archive: ClassVar[Path]
    """An empty archive, for each sequence to start with a copy of."""

    def __init__(self) -> None:
        super().__init__()
        self._folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        path = Path(self._folder.name) / "archive.db"
        shutil.copyfile(self.empty_archive, path)
        self.archive = open_archive(path)
        self.libraries = {provider: FakeMusicLibrary() for provider in _PROVIDERS}
        for provider, library in self.libraries.items():
            library.provider = provider
        self.isrcs: dict[str, str] = {}
        """The ISRC of each streamed track, whether or not the provider has given it yet."""
        self.playlists: dict[SetName, _SetPlaylist] = {}
        """Every set playlist, as it is in the provider, by the set it was first added for."""
        self.playlist_ids: dict[SetName, str] = {}
        """The provider's ID for each. The two providers use the same ones."""
        self.left_for_later: dict[SetName, _WhyLeft] = {}
        """Each set the DJ has left for later, and why."""
        self.sets: dict[SetName, list[str]] = {}
        """What each set should hold, in order."""
        self.change_markers: dict[SetName, str] = {}
        """The change marker each set's playlist had when it was imported."""
        self.isrc_given: set[str] = set()
        """The tracks the archive has been given an ISRC for."""
        self.kept_apart: set[frozenset[str]] = set()
        """Each two tracks whose recordings the DJ has kept apart."""
        self.confirmed_venues: set[str] = set()
        self.near_misses: set[frozenset[str]] = set()
        """Each two tracks whose recordings were ever asked about. A restore can undo the answer, but not that they're a
        near-miss."""
        self.next_import_can_change: set[str] = set()
        """The providers from which an import with nothing new can still change something (see import_again)."""
        self.happened: set[str] = set()
        """What the sequence reached, for --hypothesis-show-statistics."""
        self.stored: list[domain.Set] = []
        """Every set the archive holds, with its recordings and their songs."""
        self.songs_apart: set[frozenset[int]] = set()
        """Each two songs the archive keeps apart."""
        self.archived: dict[str, Recording] = {}
        """Each recording the archive's sets hold, by which one the record says it is."""
        self.contents: list[str] = []
        """All the archive holds, internal ID numbers included."""
        self.backed_up: list[_BackedUp] = []
        """Every backup, newest first."""
        self.undone_sets: set[SetName] = set()
        """The sets a restore undid that haven't been imported since."""
        self.undone_answers: set[frozenset[str]] = set()
        """Each two tracks a restore undid keeping apart."""
        self.look()

    def teardown(self) -> None:
        for what in self.happened:
            event(what)
        self.archive.close()
        self._folder.cleanup()

    # What the record says.

    def tracks(self) -> list[str]:
        """The tracks its sets hold, once each."""
        return sorted({name for names in self.sets.values() for name in names if name in _LENGTHS})

    def streamed_tracks(self) -> list[str]:
        return [name for name in self.tracks() if name in _STREAMED]

    def local_files(self) -> list[str]:
        return [name for name in self.tracks() if name in _LOCAL_FILES]

    def to_import(self, provider: str) -> dict[str, SetName]:
        """The provider's set playlists whose sets aren't archived, by the playlist's name."""
        return {
            name.playlist_name(): name
            for name, playlist in self.playlists.items()
            if name not in self.sets and playlist.provider == provider
        }

    def recording_of(self, name: str) -> str:
        """Which recording a track plays: two whose ISRCs have been given, and are the same, play one recording,
        whichever providers they're from. No others do, whatever their IDs."""
        return self.isrcs[name] if name in self.isrc_given else name

    def pairs_kept_apart(self) -> set[frozenset[str]]:
        """The recordings the DJ has kept apart, without any that turned out to be the same one."""
        pairs = {frozenset(map(self.recording_of, pair)) for pair in self.kept_apart}
        return {pair for pair in pairs if len(pair) == 2}

    def as_it_is(self) -> _AsItWas:
        return _AsItWas(
            contents=self.contents,
            sets=dict(self.sets),
            change_markers=dict(self.change_markers),
            isrc_given=set(self.isrc_given),
            kept_apart=set(self.kept_apart),
            confirmed_venues=set(self.confirmed_venues),
            left_for_later=dict(self.left_for_later),
            next_import_can_change=set(self.next_import_can_change),
        )

    # What the archive holds.

    def look(self) -> None:
        """Read the archive, as every step must once it's done. It's read once a step, as that's most of the time taken.

        Fails unless each set holds what the record says, in order.
        """
        self.stored = every_set(self.archive, TODAY)
        self.songs_apart = self.archive.songs([])[1]
        expected = sorted(self.sets, key=lambda name: (name.set_date, name.venue))
        assert [SetName(each.venue, each.set_date, each.theme) for each in self.stored] == expected
        found: dict[str, Recording] = {}
        for each, set_name in zip(self.stored, expected, strict=True):
            planned = self.playlists[set_name].planned
            assert each.status is (Status.PLANNED if planned else Status.PERFORMED)
            for track, name in zip(each.tracks, self.sets[set_name], strict=True):
                if name in _EPISODES:
                    assert track == domain.Episode(name)
                    continue
                if name == _UNAVAILABLE:
                    assert track == UnknownTrack()
                    continue
                assert isinstance(track, Recording)
                recording = self.recording_of(name)
                assert found.setdefault(recording, track) == track
                # A recording two tracks turned out to share keeps the details of either.
                assert self.recording_of(_name(track)) == recording
                assert track.title == _title(_name(track))
                assert {artist.name for artist in track.artists if artist.name} == _credited_on(_name(track))
                assert track.isrc == (self.isrcs[name] if name in self.isrc_given else None)
        assert len({track.id for track in found.values()}) == len(found)
        self.archived = found
        self.contents = _contents(self.archive)

    def it_was_backed_up(self, before: _AsItWas, *, by_a_restore: bool = False) -> None:
        """Fails unless there's one more backup, and all the earlier ones."""
        newest, *earlier = backups(self.archive)
        assert earlier == [backed_up.backup for backed_up in self.backed_up]
        self.backed_up.insert(0, _BackedUp(newest, before, by_a_restore))

    # What the DJ does.

    # The other steps need something archived, so every sequence starts with an import. With only one or two tracks, most
    # would have nothing to group.
    @initialize(
        isrcs=st.fixed_dictionaries({name: st.sampled_from(_ISRCS) for name in _STREAMED}),
        new_set=_providers.flatmap(lambda provider: _set_playlists(provider, 3)),
        answers=_answers_that_settle,
    )
    def first_import(self, isrcs: dict[str, str], new_set: _SetPlaylist, answers: _Answers) -> None:
        self.isrcs = isrcs
        self.import_new_set_playlists([new_set], answers)

    @rule(new_sets=_new_sets, answers=_any_answers)
    def import_new_set_playlists(self, new_sets: list[_SetPlaylist], answers: _Answers) -> None:
        """All from one provider, along with any left for later from it."""
        for new_set in new_sets:
            # Performed sets go back from yesterday and planned ones on from today, so two venues often share a date.
            same = [
                name
                for name, known in self.playlists.items()
                if (known.venue, known.planned) == (new_set.venue, new_set.planned)
            ]
            days = len(same) if new_set.planned else -1 - len(same)
            name = SetName(new_set.venue, TODAY + timedelta(days=days), None)
            library = self.libraries[new_set.provider]
            playlist = dataclasses.replace(set_playlist(name.playlist_name()), id=f"playlist-{len(library.listed)}")
            library.add(playlist, self.items(new_set))
            self.playlists[name] = new_set
            self.playlist_ids[name] = playlist.id
        self.import_from(new_sets[0].provider, answers)

    def items(self, playlist: _SetPlaylist) -> list[Item]:
        return [_item(name, self.isrcs[name] if playlist.has_isrc(name) else None) for name in playlist.items]

    def import_from(self, provider: str, answers: _Answers) -> None:
        before = {self.recording_of(name) for name in self.tracks()}
        left_before = set(self.left_for_later)
        as_it_was = self.as_it_is()
        dj = _RecordingAnswers(self, provider, answers)

        summary = import_from_history(self.archive, self.libraries[provider], dj, TODAY)

        dj.every_set_is_read()
        self.look()
        self.it_was_backed_up(as_it_was)
        self.check_summary(summary, dj)
        self.check_every_near_miss_was_asked_about(dj)
        self.next_import_can_change.discard(provider)
        if summary.separated:
            self.next_import_can_change |= {*_PROVIDERS}
        # A near-miss answered no can keep a later merge from joining two songs, so it counts too.
        if dj.imported or dj.answered_a_near_miss:
            self.songs_may_have_changed()
        self.note_what_happened(before, left_before, summary, dj)

    def songs_may_have_changed(self) -> None:
        """A set left for a song twice is imported unasked once its recordings are no longer one song."""
        self.next_import_can_change |= {
            self.playlists[name].provider for name, why in self.left_for_later.items() if why == "a song twice"
        }

    # So one import often groups a recording that then turns out to be another, which the summary has to follow.
    @rule(new_set_and_isrcs=_new_set_and_isrcs, answers=_any_answers)
    def import_a_set_and_then_one_where_isrcs_appear(
        self, new_set_and_isrcs: tuple[_SetPlaylist, list[str]], answers: _Answers
    ) -> None:
        new_set, isrcs_appear_for = new_set_and_isrcs
        self.import_new_set_playlists([new_set, self.where_isrcs_appear(new_set, isrcs_appear_for)], answers)

    def where_isrcs_appear(self, like: _SetPlaylist, names: list[str]) -> _SetPlaylist:
        """A set from the same provider and venue, of these tracks with their ISRCs. It's planned, as tracks that turn out
        to be the same one would be asked about in a performed set, and any left out would bring no ISRC."""
        return dataclasses.replace(like, planned=True, items=names, with_isrcs=names)

    @precondition(lambda self: self.left_for_later)
    @rule(name_and_replacement=_set_left_for_later_and_replacement, answers=_answers_that_settle)
    def settle_a_set_left_for_later(self, name_and_replacement: tuple[SetName, str | None], answers: _Answers) -> None:
        """Replace its unavailable items with a track, or say they can't be, and answer about any song twice."""
        name, replacement = name_and_replacement
        playlist = self.playlists[name]
        if replacement is not None:
            items = [replacement if item == _UNAVAILABLE else item for item in playlist.items]
            self.playlists[name] = dataclasses.replace(playlist, items=items)
            self.change_playlist(name, self.items(self.playlists[name]), None)

        self.import_from(playlist.provider, answers)

        assert name in self.sets

    @precondition(lambda self: self.sets)
    @rule(name_and_items=_archived_set_and_edited_items, new_name=st.none() | _new_names)
    def change_an_imported_playlist_and_import_again(
        self, name_and_items: tuple[SetName, list[str] | None], new_name: str | None
    ) -> None:
        """Edit it, rename it or both. Its set stays as it was imported, and nothing is asked about it."""
        name, items = name_and_items
        if items is not None or new_name is not None:
            if items is not None:
                self.playlists[name] = dataclasses.replace(self.playlists[name], items=items, with_isrcs=items)
            self.change_playlist(name, None if items is None else self.items(self.playlists[name]), new_name)
            self.happened.add("edited or renamed an imported playlist")
        self.import_again(self.playlists[name].provider)

    def change_playlist(self, name: SetName, items: list[Item] | None, new_name: str | None) -> None:
        """Give a set's playlist these items, this name or both in the provider. None leaves either as it is."""
        library = self.libraries[self.playlists[name].provider]
        playlist = self.listed(name)
        library.listed[library.listed.index(playlist)] = dataclasses.replace(
            playlist, name=new_name or playlist.name, change_marker=f"{playlist.change_marker} changed"
        )
        if items is not None:
            library.playlist_items[playlist.id] = items

    def listed(self, name: SetName) -> Playlist:
        """A set's playlist, as the provider lists it."""
        listed = self.libraries[self.playlists[name].provider].listed
        [playlist] = [playlist for playlist in listed if playlist.id == self.playlist_ids[name]]
        return playlist

    @rule(provider=_providers)
    def import_again(self, provider: str) -> None:
        # Once a recording is taken out of a song, by the DJ or a merge, the next import can group those left with others
        # (#195). And one left for a song twice can be imported once its recordings aren't one song. Until neither can
        # happen, the import after is checked. Nor is there nothing new until sets a restore undid are imported.
        while provider in self.next_import_can_change:
            self.import_from(provider, _LATER)
        sets, songs_apart, left_for_later = self.stored, self.songs_apart, set(self.left_for_later)
        as_it_was = self.as_it_is()
        dj = _RecordingAnswers(self, provider, _LATER)

        summary = import_from_history(self.archive, self.libraries[provider], dj, TODAY)

        dj.every_set_is_read()
        self.look()
        self.it_was_backed_up(as_it_was)
        assert self.stored == sets
        assert self.songs_apart == songs_apart
        assert self.left_for_later.keys() == left_for_later
        self.check_summary(summary, dj)
        self.check_every_near_miss_was_asked_about(dj)
        assert (summary.grouped, summary.separated, summary.overruled) == ((), (), ())
        # Nothing asked about is one song already, or two the DJ has kept apart, whichever recordings of them are asked.
        for first, second in dj.asked_about:
            assert first.song != second.song
            assert frozenset({first.song, second.song}) not in songs_apart

    @rule(number=_backups)
    def restore(self, number: int) -> None:
        chosen, before = self.backed_up[number], self.as_it_is()

        restore(self.archive, chosen.backup)

        self.sets = dict(chosen.of.sets)
        self.change_markers = dict(chosen.of.change_markers)
        self.isrc_given = set(chosen.of.isrc_given)
        self.kept_apart = set(chosen.of.kept_apart)
        self.confirmed_venues = set(chosen.of.confirmed_venues)
        self.left_for_later = dict(chosen.of.left_for_later)
        self.next_import_can_change = set(chosen.of.next_import_can_change)
        self.look()
        assert self.contents == chosen.of.contents
        self.it_was_backed_up(before, by_a_restore=True)
        for name in self.playlists.keys() - self.sets.keys():
            self.next_import_can_change.add(self.playlists[name].provider)
            # Its new name could be odd, or another set's. Example tests cover what's asked then, so the DJ puts the old
            # one back. Its items stay as they've been edited.
            if self.listed(name).name != name.playlist_name():
                self.change_playlist(name, None, name.playlist_name())
        self.undone_sets = (self.undone_sets | before.sets.keys()) - self.sets.keys()
        self.undone_answers = (self.undone_answers | before.kept_apart) - self.kept_apart
        self.happened.add("restored a backup")
        if chosen.by_a_restore:
            self.happened.add("restored a backup a restore made")
        if self.sets.keys() - before.sets.keys():
            self.happened.add("a restore brought back a set")
        if self.sets:
            self.happened.add("restored a backup that holds a set")

    # So the sets and answers a restore undoes often come back.
    @rule(number=_backups, answers=_any_answers)
    def restore_and_import_what_it_undid(self, number: int, answers: _Answers) -> None:
        self.restore(number)
        for provider in _PROVIDERS:
            if self.to_import(provider):
                self.import_from(provider, answers)

    @precondition(lambda self: self.tracks())
    @rule(track=_archived_tracks)
    def ungroup(self, track: str) -> None:
        recording = self.archived[self.recording_of(track)]
        others = [other for other in self.archived.values() if other.song == recording.song and other != recording]
        before = self.as_it_is()

        undone = ungroup(self.archive, recording.id)

        self.look()
        assert undone.was_grouped == bool(others)
        self.kept_apart |= {frozenset({_name(recording), _name(other)}) for other in others}
        if others:
            self.it_was_backed_up(before)
            self.next_import_can_change |= {*_PROVIDERS}
            self.happened.add("ungrouped a recording from others")

    # The next two do what once put a kept-apart pair in one song (#150), as random steps seldom come to it.

    @precondition(lambda self: self.streamed_tracks())
    @rule(track_and_new_set=_archived_streamed_and_new_set, answers=_any_answers)
    def ungroup_a_track_that_then_turns_out_to_be_others(
        self, track_and_new_set: tuple[str, _SetPlaylist], answers: _Answers
    ) -> None:
        track, new_set = track_and_new_set
        self.ungroup(track)
        same = [name for name in _tracks_from(new_set.provider) if self.isrcs[name] == self.isrcs[track]]
        self.import_new_set_playlists([new_set, self.where_isrcs_appear(new_set, same)], answers)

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
            self.songs_may_have_changed()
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
    def play_counts_match_the_performed_sets(self) -> None:
        # Only which recordings are one song comes from the archive.
        credited: dict[int, set[str]] = {}
        for recording in self.archived.values():
            credited.setdefault(recording.song, set()).update(_credited_on(_name(recording)))
        songs, artists, venues = Counter[object](), Counter[object](), Counter[object]()
        for set_name, names in self.sets.items():
            if self.playlists[set_name].planned:
                continue
            for name in names:
                if name in _LENGTHS:
                    song = self.archived[self.recording_of(name)].song
                    songs[song] += 1
                    artists.update(credited[song])
                    venues[set_name.venue] += 1

        by_song = play_counts(self.archive, TODAY, by="song")
        # By name, as a local file's artist is another of that name, until it's in a song with them.
        by_artist = Counter[object]()
        for count in play_counts(self.archive, TODAY, by="artist").counts:
            by_artist[count.name] += count.plays
        by_venue = play_counts(self.archive, TODAY, by="venue")

        assert {count.of.id: count.plays for count in by_song.counts if isinstance(count.of, domain.Song)} == songs
        assert by_artist == artists
        assert {count.name: count.plays for count in by_venue.counts} == venues

    @invariant()
    def the_database_is_sound(self) -> None:
        # Read directly, as no operation shows either.
        with contextlib.closing(sqlite3.connect(f"{self.archive.path.as_uri()}?mode=ro", uri=True)) as connection:
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            without_recordings = "SELECT id FROM songs WHERE id NOT IN (SELECT song_id FROM recordings)"
            assert connection.execute(without_recordings).fetchall() == []

    def check_summary(self, summary: ImportSummary, dj: _RecordingAnswers) -> None:
        """What the summary says is so once the import is done, however its merges changed what it did before them."""
        planned = sum(self.playlists[name].planned for name in dj.imported)
        assert (summary.performed, summary.planned) == (len(dj.imported) - planned, planned)
        archived_before = {name for name in self.sets if self.playlists[name].provider == dj.provider} - dj.imported
        assert summary.already_archived == len(archived_before)
        changed = [name for name in archived_before if self.listed(name).change_marker != self.change_markers[name]]
        assert summary.changed_since_import == len(changed)
        assert sorted(summary.to_replace) == self.left_from(dj.provider, "unavailable items")
        assert sorted(summary.songs_twice_for_later) == self.left_from(dj.provider, "a song twice")
        with_unknown_tracks = [name.playlist_name() for name in dj.imported if _UNAVAILABLE in self.sets[name]]
        assert sorted(summary.with_unknown_tracks) == sorted(with_unknown_tracks)
        with_mistakes = [name.playlist_name() for name in dj.imported if dj.left_out[name]]
        assert sorted(summary.left_out_as_mistakes) == sorted(with_mistakes)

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

    def check_every_near_miss_was_asked_about(self, dj: _RecordingAnswers) -> None:
        """Any two recordings asked about before were asked about again, unless they're one song or kept apart now.

        So each answer a restore undid is asked for again.
        """
        now = {recording.id: recording.song for recording in self.archived.values()}
        asked_about = {frozenset({now[first.id], now[second.id]}) for first, second in dj.asked_about}
        # By the name of each recording's details, as they're what makes two a near-miss.
        songs = {_name(recording): recording.song for recording in self.archived.values()}
        for names in self.near_misses:
            if names <= songs.keys():
                pair = frozenset(songs[name] for name in names)
                assert len(pair) == 1 or pair in self.songs_apart or pair in asked_about

    def left_from(self, provider: str, why: str) -> list[str]:
        """The names of the provider's set playlists left for later for that reason, in order."""
        return sorted(
            name.playlist_name()
            for name, reason in self.left_for_later.items()
            if reason == why and self.playlists[name].provider == provider
        )

    def note_what_happened(
        self, before: set[str], left_before: set[SetName], summary: ImportSummary, dj: _RecordingAnswers
    ) -> None:
        # A track archived without its ISRC, now the recording of another that was archived with it.
        if any(self.recording_of(name) in before - {name} for name in before & _STREAMED.keys()):
            self.happened.add("two archived recordings turned out to be the same one")
        for isrc in _ISRCS:
            same = [name for name in self.streamed_tracks() if self.recording_of(name) == isrc]
            if len({_STREAMED[name].provider for name in same}) == 2:
                self.happened.add("one recording came from both providers")
        held = {name for names in self.sets.values() for name in names}
        if held & {*_EPISODES}:
            self.happened.add("a set holds an episode")
        if _UNAVAILABLE in held:
            self.happened.add("a set holds an unknown track")
        for name in dj.imported:
            left_out = {self.playlists[name].items[at - 1] for at in dj.left_out[name]}
            if left_out & {*_EPISODES}:
                self.happened.add("left out an episode")
            if left_out - {*_EPISODES}:
                self.happened.add("left out a song's repeat")
        if any(self.playlists[name].planned for name in self.sets):
            self.happened.add("archived a planned set")
        for why in self.left_for_later.values():
            self.happened.add(f"left a set for later for {why}")
        if dj.imported & self.undone_sets:
            self.happened.add("imported a set a restore undid")
        self.undone_sets -= dj.imported
        if left_before - self.left_for_later.keys():
            self.happened.add("imported a set that was left for later")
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
    """Answers one import's questions as given, and keeps in the test's record what the answers mean for it.

    Fails if a question is about anything but a set still to be imported, or doesn't say what its playlist holds.
    """

    def __init__(self, record: _SetLedger, provider: str, answers: _Answers) -> None:
        super().__init__()
        self._record = record
        self.provider = provider
        self._to_import = record.to_import(provider)
        self._near_misses = itertools.cycle(answers.near_misses)
        self._can_replace = itertools.cycle(answers.can_replace)
        self._keep_episodes = itertools.cycle(answers.keep_episodes)
        self._songs_twice = itertools.cycle(answers.songs_twice)
        self._left: dict[SetName, _WhyLeft] = {}
        self.left_out: dict[SetName, set[int]] = {name: set() for name in self._to_import.values()}
        """The positions of each set playlist the DJ says are mistakes."""
        self.imported: set[SetName] = set()
        self.asked_about: list[tuple[Recording, Recording]] = []
        self.said_one_song: list[tuple[Recording, Recording]] = []
        self.answered_a_near_miss = False
        """Whether they said yes or no to any, rather than later."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        venues = {name.venue for name in self._to_import.values()}
        assert {*question.names} == venues - self._record.confirmed_venues
        self._record.confirmed_venues |= venues
        return super().confirm_venue_names(question)

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        name = self._to_import[question.name]
        assert list(question.positions) == self._positions(name, {_UNAVAILABLE})
        self.asked_to_replace.append(question)
        answer = next(self._can_replace)
        if answer:
            self._left[name] = "unavailable items"
        return answer

    def keep_episode(self, question: KeepEpisode) -> bool:
        name = self._to_import[question.name]
        assert self._record.playlists[name].items[question.position - 1] == question.title
        self.asked_episodes.append(question)
        answer = next(self._keep_episodes)
        if not answer:
            self.left_out[name].add(question.position)
        return answer

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        name = self._to_import[question.name]
        playlist = self._record.playlists[name]
        assert not playlist.planned
        assert {playlist.items[position - 1] for position in question.positions} <= _LENGTHS.keys()
        self.asked_songs_twice.append(question)
        match next(self._songs_twice):
            case "later":
                self._left[name] = "a song twice"
                return None
            case "each":
                mistakes = frozenset[int]()
            case "first":
                mistakes = frozenset(question.positions[1:])
            case "last":
                mistakes = frozenset(question.positions[:-1])
        self.left_out[name] |= mistakes
        return mistakes

    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        # Only now is it known which ISRCs the archive has been given.
        self.every_set_is_read()
        answers = tuple(next(self._near_misses) for _ in question.pairs)
        already_apart = self._record.pairs_kept_apart()
        for pair, answer in zip(question.pairs, answers, strict=True):
            names = frozenset({_name(pair.first), _name(pair.second)})
            assert frozenset(map(self._record.recording_of, names)) not in already_apart
            self.asked_about.append((pair.first, pair.second))
            self._record.near_misses.add(names)
            if names in self._record.undone_answers:
                self._record.happened.add("asked again for a near-miss answer a restore undid")
            self.answered_a_near_miss |= answer is not None
            if answer:
                self.said_one_song.append((pair.first, pair.second))
            elif answer is False:
                self._record.kept_apart.add(names)
                self._record.happened.add("kept a near-miss apart")
        return answers

    def resolve_odd_name(self, question: OddName) -> SetName | domain.NotASet | None:
        raise AssertionError(f"asked about {question}")

    def confirm_themes(self, question: ConfirmThemes) -> frozenset[str]:
        raise AssertionError(f"asked about {question}")

    def resolve_duplicate_set(self, question: DuplicateSet) -> int | None:
        raise AssertionError(f"asked about {question}")

    def every_set_is_read(self) -> None:
        """Keep in the record what the DJ's answers say each set holds, and which sets they leave for later."""
        for name in self._to_import.values():
            if name in self.imported:
                continue
            if name in self._left:
                self._record.left_for_later[name] = self._left[name]
                continue
            self._check_everything_was_asked_about(name)
            assert name.venue in self._record.confirmed_venues
            playlist = self._record.playlists[name]
            kept = [item for at, item in enumerate(playlist.items, start=1) if at not in self.left_out[name]]
            self._record.sets[name] = kept
            self._record.change_markers[name] = self._record.listed(name).change_marker
            self._record.isrc_given |= {item for item in kept if playlist.has_isrc(item)}
            self._record.left_for_later.pop(name, None)
            self.imported.add(name)

    def _check_everything_was_asked_about(self, name: SetName) -> None:
        playlist, playlist_name = self._record.playlists[name], name.playlist_name()
        assert (_UNAVAILABLE in playlist.items) == (playlist_name in [asked.name for asked in self.asked_to_replace])
        episodes = [asked.position for asked in self.asked_episodes if asked.name == playlist_name]
        assert episodes == self._positions(name, _EPISODES)
        if not playlist.planned:
            asked_twice = [{*asked.positions} for asked in self.asked_songs_twice if asked.name == playlist_name]
            for track in _LENGTHS:
                # Two recordings can be one song too, but only the archive knows which are.
                if len(positions := self._positions(name, [track])) > 1:
                    assert any(positions_asked.issuperset(positions) for positions_asked in asked_twice)

    def _positions(self, name: SetName, items: Iterable[str]) -> list[int]:
        """Where any of the items come in a set's playlist, counted from 1."""
        return [at for at, item in enumerate(self._record.playlists[name].items, start=1) if item in items]


@pytest.fixture(autouse=True)
def _empty_archive(migrated_archive: Path) -> None:
    # Hypothesis makes each state machine itself, so it can't be given the archive.
    _SetLedger.empty_archive = migrated_archive


def _contents(archive: Archive) -> list[str]:
    """Every row of every table. Read directly, as no operation shows them all."""
    with contextlib.closing(sqlite3.connect(f"{archive.path.as_uri()}?mode=ro", uri=True)) as connection:
        return list(connection.iterdump())


def _item(name: str, isrc: str | None) -> Item:
    if name in _EPISODES:
        return Episode(name)
    if name == _UNAVAILABLE:
        return UnavailableItem()
    if name in _LOCAL_FILES:
        file = dataclasses.replace(local_file(name), duration_ms=_LENGTHS[name])
        return dataclasses.replace(file, artists=(Artist(_LOCAL_FILES[name], None),))
    track = _STREAMED[name]
    return Track(
        title=track.title,
        artists=tuple(Artist(artist, _ARTIST_IDS[artist]) for artist in track.artists),
        id=track.id,
        isrc=isrc,
        duration_ms=_LENGTHS[name],
        release_date="2001",
        local=False,
    )


def _title(name: str) -> str:
    return _STREAMED[name].title if name in _STREAMED else name


def _credited_on(name: str) -> set[str]:
    """The named artists credited on a track."""
    if name in _STREAMED:
        return {*_STREAMED[name].artists}
    artist = _LOCAL_FILES[name]
    return set() if artist is None else {artist}


def _name(recording: Recording) -> str:
    """The name of the track a recording was first archived from."""
    assert recording.duration_ms is not None
    return _NAMES[recording.duration_ms]


TestCoreRules = _SetLedger.TestCase
# Each sequence opens an archive of its own, and each import backs it up, so there are fewer than usual.
TestCoreRules.settings = settings(max_examples=32, stateful_step_count=14, deadline=None)
