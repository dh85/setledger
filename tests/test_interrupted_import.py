"""An import stopped part way and run again gives the same archive as one that was never stopped, wherever it stops.

It's apart from the state machine as it compares two archives. An import whose process is killed is in
tests/storage/test_one_change_at_a_time.py.
"""

import dataclasses
import shutil
import tempfile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

import pytest
from generated import (
    DEMOS,
    EPISODES,
    ISRCS,
    LENGTHS,
    STREAMED,
    UNAVAILABLE,
    SetPlaylist,
    as_item,
    set_playlists,
    track_name,
    tracks_from,
)
from hypothesis import event, given, settings
from hypothesis import strategies as st
from support import DJ, TODAY, FakeMusicLibrary, every_set, set_playlist, song_recordings

from setledger import domain
from setledger.domain import Recording, SetName
from setledger.music_library import Item
from setledger.operations import (
    ConfirmVenueNames,
    ImportSummary,
    KeepEpisode,
    NearMisses,
    ReplaceUnavailable,
    SongTwice,
    import_from_history,
    link_local_file,
    ungroup,
)
from setledger.storage import Archive, open_archive

pytestmark = pytest.mark.generates_sequences

# With it, an import often finds more near-misses than it puts to the DJ at once, so it can stop between two batches.
_DEMO_NIGHT = SetPlaylist("fake", "DD Rock", planned=False, items=[*DEMOS], with_isrcs=[])


@dataclass(frozen=True)
class _SetAnswers:
    """What the DJ says about one set playlist, however often they're asked."""

    can_replace: bool
    """Whether they'll replace its unavailable items, so it waits."""
    mistakes: frozenset[str]
    """The episodes that are mistakes."""
    song_twice: Literal["each", "first", "last", "later"]
    """Whether a song twice was played each time, only its first or last position is right, or it's left for later."""


_NOTHING_ASKED = _SetAnswers(can_replace=False, mistakes=frozenset(), song_twice="each")
"""For a planned set of tracks, which nothing is asked about."""


@dataclass(frozen=True)
class _Songs:
    """Which song the DJ takes each streamed track for, and between which songs they can't say.

    So their answers about near-misses agree with each other. If they didn't, which one counts would depend on which
    were asked about together, and an import run again asks about them in other batches.
    """

    of: dict[str, int]
    unsure: frozenset[tuple[int, int]]
    """Each two songs whose recordings they leave for later. A song with itself is any two recordings of it."""

    def same(self, first: str, second: str) -> bool | None:
        one, other = sorted((self.of[first], self.of[second]))
        return None if (one, other) in self.unsure else one == other


_SONGS = range(3)
_songs = st.builds(
    _Songs,
    st.fixed_dictionaries({name: st.sampled_from(_SONGS) for name in STREAMED | DEMOS}),
    st.frozensets(st.sampled_from([(one, other) for one in _SONGS for other in _SONGS if one <= other]), max_size=2),
)


def _set_answers(playlist: SetPlaylist) -> st.SearchStrategy[_SetAnswers]:
    # A song twice waits only where one track is there twice. Two recordings of one song can turn out not to be, once
    # another set is read, and then the set is imported unasked: by an import run again, or by the next one. That's
    # accepted (#192).
    surely_twice = any(playlist.items.count(name) > 1 for name in LENGTHS)
    return st.builds(
        _SetAnswers,
        can_replace=st.booleans(),
        mistakes=st.frozensets(st.sampled_from(EPISODES)),
        song_twice=st.sampled_from(["each", "first", "last", *(["later"] if surely_twice else [])]),
    )


def _where_isrc_appears(isrc: str, isrcs: dict[str, str], provider: str) -> SetPlaylist:
    """A set of all the provider's tracks with that ISRC, now given it, so they turn out to be the same recording."""
    names = [name for name in tracks_from(provider) if isrcs[name] == isrc]
    return SetPlaylist(provider, "Pepsi Blues", planned=True, items=names, with_isrcs=names)


def _sets(provider: str, fewest: int = 1) -> st.SearchStrategy[tuple[SetPlaylist, _SetAnswers]]:
    playlists = set_playlists(provider, fewest)
    # As many again with an unavailable item, or few imports would stop at the question about them.
    playlists |= playlists.map(lambda playlist: dataclasses.replace(playlist, items=[*playlist.items, UNAVAILABLE]))
    if provider == "fake":
        playlists |= st.just(_DEMO_NIGHT)
    return playlists.flatmap(lambda playlist: st.tuples(st.just(playlist), _set_answers(playlist)))


# Most from the first, where most of the tracks are.
_providers = st.sampled_from(["fake", "fake", "other"])


class _Stopped(Exception):
    """The import stopped, as at a lost connection or Ctrl-C."""


class _Places:
    """The places an import comes to where it can stop, and the one where it does, if any."""

    def __init__(self, stop_at: int | None = None) -> None:
        self._stop_at = stop_at
        self.passed: list[str] = []

    def reach(self, place: str) -> None:
        if len(self.passed) == self._stop_at:
            raise _Stopped
        self.passed.append(place)


class _Library(FakeMusicLibrary):
    def __init__(self, provider: str, places: _Places) -> None:
        super().__init__()
        self.provider = provider
        self._places = places

    def items(self, playlist: str) -> list[Item]:
        self._places.reach("reading a playlist")
        return super().items(playlist)


class _AnswersAlike(DJ):
    """Gives the same answer whenever something is asked, in either archive."""

    def __init__(self, sets: dict[str, _SetAnswers], songs: _Songs, places: _Places) -> None:
        super().__init__()
        self._sets = sets
        self._songs = songs
        self._places = places

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        self._places.reach("asking about venue names")
        return super().confirm_venue_names(question)

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        self._places.reach("asking about unavailable items")
        return self._sets[question.name].can_replace

    def keep_episode(self, question: KeepEpisode) -> bool:
        self._places.reach("asking about an episode")
        return question.title not in self._sets[question.name].mistakes

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        self._places.reach("asking about a song twice")
        match self._sets[question.name].song_twice:
            case "each":
                return frozenset()
            case "first":
                return frozenset(question.positions[1:])
            case "last":
                return frozenset(question.positions[:-1])
            case "later":
                return None

    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        self._places.reach("asking about more near-misses" if self.asked_near_misses else "asking about near-misses")
        self.asked_near_misses.append(question)
        return tuple(self._songs.same(track_name(pair.first), track_name(pair.second)) for pair in question.pairs)


@dataclass(frozen=True)
class _History:
    """The set playlists the DJ has so far, and what they say when an import asks."""

    sets: dict[SetName, tuple[SetPlaylist, _SetAnswers]]
    isrcs: dict[str, str]
    songs: _Songs

    def import_into(self, archive: Archive, provider: str, places: _Places) -> ImportSummary:
        library = _Library(provider, places)
        for name, (playlist, _) in self.sets.items():
            if playlist.provider == provider:
                library.add(
                    set_playlist(name.playlist_name()),
                    [as_item(item, self.isrcs[item] if playlist.has_isrc(item) else None) for item in playlist.items],
                )
        answers = {name.playlist_name(): answers for name, (_, answers) in self.sets.items()}
        return import_from_history(archive, library, _AnswersAlike(answers, self.songs, places), TODAY)


# Each case stops an import at up to seven places, each in an archive of its own, so there are fewer than usual.
@settings(max_examples=12, deadline=None)
@given(
    data=st.data(),
    isrcs=st.fixed_dictionaries({name: st.sampled_from(ISRCS) for name in STREAMED}),
    songs=_songs,
    earlier=st.lists(_providers.flatmap(lambda provider: _sets(provider, 3)), max_size=3),
    isrc_appears=st.sampled_from([None, *ISRCS]),
    provider_and_new=_providers.flatmap(
        lambda provider: st.tuples(st.just(provider), st.lists(_sets(provider), min_size=1, max_size=4))
    ),
)
def test_an_import_stopped_part_way_and_run_again_gives_the_same_archive(
    migrated_archive: Path,
    data: st.DataObject,
    isrcs: dict[str, str],
    songs: _Songs,
    earlier: list[tuple[SetPlaylist, _SetAnswers]],
    isrc_appears: str | None,
    provider_and_new: tuple[str, list[tuple[SetPlaylist, _SetAnswers]]],
) -> None:
    provider, new = provider_and_new
    if isrc_appears is not None:
        # First, so the import can stop once it's merged them.
        new = [(_where_isrc_appears(isrc_appears, isrcs, provider), _NOTHING_ASKED), *new]
    named = [
        (
            SetName(playlist.venue, TODAY + timedelta(days=at if playlist.planned else -1 - at), None),
            (playlist, answers),
        )
        for at, (playlist, answers) in enumerate([*earlier, *new])
    ]
    now = _History(dict(named), isrcs, songs)

    # Hypothesis runs every case in one test, so each needs a folder of its own.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path, before = Path(folder) / "archive.db", Path(folder) / "before.db"
        shutil.copyfile(migrated_archive, path)
        with open_archive(path) as archive:
            for at, (playlist, _) in enumerate(earlier, start=1):
                _History(dict(named[:at]), isrcs, songs).import_into(archive, playlist.provider, _Places())
                if data.draw(st.sampled_from([True, True, False]), label="ungroups or links"):
                    _ungroup_or_link(archive, data)
            start = _held(archive)
        shutil.copyfile(path, before)

        with open_archive(path) as never_stopped:
            places = _Places()
            summary = now.import_into(never_stopped, provider, places)
            expected = _held(never_stopped)
        _note_what_happened(start, summary)

        # Once at each kind of place it came to, as some are rare.
        for number, place in enumerate(sorted(set(places.passed))):
            positions = [at for at, passed in enumerate(places.passed) if passed == place]
            stop_at = data.draw(st.sampled_from(positions), label=f"stopped {place}, at")
            stopped_path = Path(folder) / f"stopped-{number}.db"
            shutil.copyfile(before, stopped_path)
            with open_archive(stopped_path) as stopped:
                with pytest.raises(_Stopped):
                    now.import_into(stopped, provider, _Places(stop_at))
                if summary.separated and import_from_history(stopped, FakeMusicLibrary(), DJ(), TODAY).grouped:
                    # A merge can leave two recordings not kept apart, which any import then groups before it does
                    # anything else (#195). The other archive's next import would, but by then it's asked about
                    # near-misses, so they can differ for good. Remove this with the fix.
                    event("left out for #195")
                    continue
                now.import_into(stopped, provider, _Places())
                event(f"stopped {place}")
                assert _held(stopped) == expected


def _note_what_happened(start: _Held, summary: ImportSummary) -> None:
    """What the case reached, for --hypothesis-show-statistics."""
    reached = {
        "started with sets": start.sets,
        "started with groupings": any(len(song) > 1 for song in start.songs),
        "started with recordings kept apart": start.kept_apart,
        "a merge took a recording out of a song": summary.separated,
        "a near-miss answer was overruled": summary.overruled,
    }
    for what, happened in reached.items():
        if happened:
            event(what)


def _ungroup_or_link(archive: Archive, data: st.DataObject) -> None:
    if archived := song_recordings(archive):
        recording = data.draw(st.sampled_from(archived), label="recording")
        if recording.local:
            link_local_file(archive, recording.id, data.draw(st.sampled_from(archived), label="linked to").song)
        else:
            ungroup(archive, recording.id)


# A track as an archive holds it, without internal ID numbers: its recording's details and its artists' names.
type _Track = tuple[Recording, tuple[str | None, ...]] | domain.Episode | domain.UnknownTrack


@dataclass(frozen=True)
class _Held:
    """What an archive holds, but for its internal ID numbers."""

    sets: list[tuple[SetName, list[_Track]]]
    songs: set[frozenset[_Track]]
    """Each song, as its recordings."""
    kept_apart: set[frozenset[frozenset[_Track]]]
    """Each two songs kept apart. Which of their recordings the DJ's answers were about isn't seen, as no operation shows
    it."""


def _held(archive: Archive) -> _Held:
    songs: dict[int, set[_Track]] = {}
    for recording in song_recordings(archive):
        songs.setdefault(recording.song, set()).add(_without_ids(recording))
    by_number = {number: frozenset(recordings) for number, recordings in songs.items()}
    _, kept_apart = archive.songs([])
    return _Held(
        sets=[
            (SetName(each.venue, each.set_date, each.theme), [_without_ids(track) for track in each.tracks])
            for each in every_set(archive, TODAY)
        ],
        songs=set(by_number.values()),
        kept_apart={frozenset(by_number[song] for song in pair) for pair in kept_apart},
    )


def _without_ids(track: Recording | domain.Episode | domain.UnknownTrack) -> _Track:
    if not isinstance(track, Recording):
        return track
    return dataclasses.replace(track, id=0, song=0, artists=()), tuple(artist.name for artist in track.artists)
