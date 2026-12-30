"""Recordings the DJ has kept apart are never in one song, even once some turn out to be the same recording."""

import dataclasses
import itertools
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from support import DJ, TODAY, FakeMusicLibrary, every_set, made_up_track, set_playlist, song_recordings
from support import library as _library
from support import local_file as _local_file
from support import songs as _songs

from setledger.domain import Recording
from setledger.music_library import Item, Track
from setledger.operations import (
    ImportSummary,
    NearMisses,
    Separated,
    import_from_history,
    link_local_file,
    ungroup,
)
from setledger.storage import Archive, SongNotFound, open_archive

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
    found = {track for each in every_set(archive, TODAY) for track in each.tracks if isinstance(track, Recording)}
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


@pytest.mark.generates_sequences
# The fixture is only copied from, so every example can share it. Each opens its own archive, which takes a while.
@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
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


def test_a_recording_kept_apart_from_one_it_turns_out_to_be_is_merged_into_it(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [album]))
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.with_recording.id)
    library.add(set_playlist("DD Rock 2025.01.21"), [dataclasses.replace(single, isrc="GBAAA2500001")])

    import_from_history(archive, library, DJ(), TODAY)

    [anthem] = song_recordings(archive)
    assert anthem.isrc == "GBAAA2500001"


def test_a_recording_merged_into_another_keeps_what_it_was_kept_apart_from(archive: Archive) -> None:
    radio_edit = made_up_track("Anthem - Radio Edit", "Artist A")
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [radio_edit, made_up_track("Ballad", "Artist B")]),
        ("DD Rock 2025.01.14", [single, made_up_track("Ballad - Radio Edit", "Artist B")]),
        ("DD Rock 2025.01.21", [album]),
    )
    import_from_history(archive, library, DJ(), TODAY)
    kept_apart, ballad_edit = (song_recordings(archive)[at] for at in (0, 3))
    # The radio edit is kept apart from the single and the album, and the ballad's radio edit from the ballad.
    ungroup(archive, kept_apart.id)
    ungroup(archive, ballad_edit.id)
    library.add(set_playlist("DD Rock 2025.01.28"), [dataclasses.replace(single, isrc="GBAAA2500001")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    radio, ballad, anthem, edit = song_recordings(archive)
    assert (radio.title, anthem.isrc, edit.title) == ("Anthem - Radio Edit", "GBAAA2500001", "Ballad - Radio Edit")
    assert len({radio.song, ballad.song, anthem.song, edit.song}) == 4
    assert summary.grouped == ()


def _import_next(archive: Archive, library: FakeMusicLibrary, *tracks: Item) -> ImportSummary:
    """Import a new set holding the tracks, dated after the library's others."""
    library.add(set_playlist(f"DD Rock 2025.03.{len(library.listed) + 1:02}"), list(tracks))
    return import_from_history(archive, library, DJ(), TODAY)


_RADIO_EDIT = made_up_track("Anthem - Radio Edit", "Artist A")
_SINGLE = made_up_track("Anthem", "Artist A")
# The album's recording, which the single turns out to be once it's given the ISRC.
_ALBUM = dataclasses.replace(_SINGLE, id="album-anthem", title="Anthem (Album Version)", isrc="GBAAA2500001")
_SINGLE_WITH_ITS_ISRC = dataclasses.replace(_SINGLE, isrc="GBAAA2500001")


def _single_kept_apart_from_the_radio_edit_and_its_song(archive: Archive) -> FakeMusicLibrary:
    """The single is kept apart from the radio edit, which the album's recording has been grouped with since."""
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT)
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    _import_next(archive, library, _ALBUM)
    assert _songs(archive) == {frozenset({"Anthem - Radio Edit", "Anthem (Album Version)"}), frozenset({"Anthem"})}
    return library


def test_a_recording_merged_into_one_grouped_with_what_it_was_kept_apart_from_takes_it_out_of_that_song(
    archive: Archive,
) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)

    _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})}


def _anthem_and_anthem_a(archive: Archive, *apart: tuple[str, str]) -> FakeMusicLibrary:
    """Anthem and Anthem C are one song, and Anthem A and Anthem B another. The DJ has kept the given titles apart.

    Anthem has no ISRC yet, and turns out to be Anthem A's recording once it's given the ISRC.
    """
    library = FakeMusicLibrary()
    titles = ["Anthem", "Anthem A", "Anthem B", "Anthem C"]
    for number, title in enumerate(titles, 1):
        isrc = "GBAAA2500001" if title == "Anthem A" else None
        library.add(
            set_playlist(f"DD Rock 2025.01.{number:02}"),
            [dataclasses.replace(made_up_track(title, "Artist A"), isrc=isrc)],
        )
    one_song = [("Anthem", "Anthem C"), ("Anthem A", "Anthem B")]
    answers = {frozenset(pair): True for pair in one_song} | {frozenset(pair): False for pair in apart}
    import_from_history(archive, library, DJ(near_misses=answers), TODAY)
    assert _songs(archive) == {frozenset(pair) for pair in one_song}
    return library


@pytest.mark.parametrize(
    ("apart", "songs", "taken_out_of"),
    [
        pytest.param([], [("Anthem A", "Anthem B", "Anthem C")], [], id="nothing kept apart"),
        pytest.param(
            [("Anthem", "Anthem B")],
            [("Anthem B",), ("Anthem A", "Anthem C")],
            ["Anthem B"],
            id="kept apart in its song",
        ),
        pytest.param(
            [("Anthem A", "Anthem C")],
            [("Anthem A", "Anthem B"), ("Anthem C",)],
            ["Anthem C"],
            id="kept apart in the other's song",
        ),
        pytest.param(
            [("Anthem B", "Anthem C")],
            [("Anthem A", "Anthem B"), ("Anthem C",)],
            ["Anthem C"],
            id="the others kept apart",
        ),
        pytest.param(
            [("Anthem", "Anthem B"), ("Anthem A", "Anthem C")],
            [("Anthem A",), ("Anthem B",), ("Anthem C",)],
            ["Anthem B", "Anthem C"],
            id="kept apart in both songs",
        ),
    ],
)
def test_a_merged_recording_goes_in_the_first_song_holding_nothing_it_is_kept_apart_from(
    archive: Archive, apart: list[tuple[str, str]], songs: list[tuple[str, ...]], taken_out_of: list[str]
) -> None:
    library = _anthem_and_anthem_a(archive, *apart)

    summary = _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {frozenset(titles) for titles in songs}
    # Each song it was in and isn't now is reported, by a recording left there.
    by_title = {recording.title: recording for recording in song_recordings(archive)}
    assert summary.separated == tuple(Separated(by_title["Anthem A"], by_title[title]) for title in taken_out_of)


def test_a_recording_kept_apart_from_one_it_turns_out_to_be_stays_apart_from_the_rest_of_that_song(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, _ALBUM)
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)

    _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})}


def test_a_recording_taken_out_of_a_song_is_reported_with_the_one_there_it_was_kept_apart_from(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, made_up_track("Anthem - Demo", "Artist A"))
    _import_next(archive, library, _RADIO_EDIT)
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    _import_next(archive, library, _ALBUM)
    # Now the demo, archived first, is in the radio edit's song, but the DJ was never asked about it and the single.
    demo_and_edit = frozenset({"Anthem - Demo", "Anthem - Radio Edit"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={demo_and_edit: True}), TODAY)

    summary = _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {demo_and_edit, frozenset({"Anthem (Album Version)"})}
    assert [found.from_recording.title for found in summary.separated] == ["Anthem - Radio Edit"]


@pytest.mark.parametrize("one_set", [True, False], ids=["in one set", "in two sets"])
def test_a_grouping_a_later_merge_undoes_in_the_same_import_is_not_listed_to_undo(
    archive: Archive, one_set: bool
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, made_up_track("Ballad", "Artist B"))
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    # The album's recording is grouped with the radio edit, until the single turns out to be it.
    album: list[Item] = [_ALBUM, made_up_track("Ballad - Radio Edit", "Artist B")]
    if one_set:
        library.add(set_playlist("DD Rock 2025.04.01"), [*album, _SINGLE_WITH_ITS_ISRC])
    else:
        library.add(set_playlist("DD Rock 2025.04.01"), album)
        library.add(set_playlist("DD Rock 2025.04.02"), [_SINGLE_WITH_ITS_ISRC])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [(found.recording.title, found.from_recording.title) for found in summary.separated] == [
        ("Anthem (Album Version)", "Anthem - Radio Edit")
    ]
    assert [found.recording.title for found in summary.grouped] == ["Ballad - Radio Edit"]


def test_a_grouping_is_still_listed_to_undo_when_the_recording_it_was_grouped_with_is_taken_out_of_the_song(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _ALBUM)
    _import_next(archive, library, _RADIO_EDIT, made_up_track("Anthem - Remastered", "Artist A"))
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.04.01"), [made_up_track("Anthem (Extended Mix)", "Artist A")])
    library.add(set_playlist("DD Rock 2025.04.02"), [_SINGLE_WITH_ITS_ISRC])

    summary = import_from_history(archive, library, DJ(), TODAY)

    still_one_song = frozenset({"Anthem - Radio Edit", "Anthem - Remastered", "Anthem (Extended Mix)"})
    assert _songs(archive) == {still_one_song, frozenset({"Anthem (Album Version)"})}
    # It was grouped with the album's recording, and is listed with one that's still in its song.
    assert [(found.recording.title, found.with_recording.title) for found in summary.grouped] == [
        ("Anthem (Extended Mix)", "Anthem - Radio Edit")
    ]


def test_only_the_groupings_a_merge_undid_are_left_out_of_those_listed(archive: Archive) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, made_up_track("Ballad - Demo", "Artist B"))
    [grouped] = _import_next(archive, library, _SINGLE, made_up_track("Ballad", "Artist B")).grouped
    ungroup(archive, grouped.recording.id)
    ballads = frozenset({"Ballad", "Ballad - Demo"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={ballads: True}), TODAY)
    extended_mix = made_up_track("Anthem (Extended Mix)", "Artist A")

    # The album's recording and the extended mix are grouped with the radio edit, until all but that are one recording.
    summary = _import_next(
        archive,
        library,
        _ALBUM,
        extended_mix,
        made_up_track("Ballad - Radio Edit", "Artist B"),
        made_up_track("Ballad (Extended Mix)", "Artist B"),
        _SINGLE_WITH_ITS_ISRC,
        dataclasses.replace(extended_mix, isrc="GBAAA2500001"),
    )

    assert {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})} < _songs(archive)
    # Each is still listed with the recording it was grouped with, though the demo is the first of the song.
    assert [(found.recording.title, found.with_recording.title) for found in summary.grouped] == [
        ("Ballad - Radio Edit", "Ballad"),
        ("Ballad (Extended Mix)", "Ballad"),
    ]


def test_recordings_taken_apart_whose_songs_then_turn_out_to_be_one_are_not_reported(archive: Archive) -> None:
    library = _anthem_and_anthem_a(archive, ("Anthem B", "Anthem C"))
    # Anthem A leaves Anthem C behind, as Anthem B is kept apart from it, until those two are one recording.
    library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE_WITH_ITS_ISRC])
    library.add(
        set_playlist("DD Rock 2025.04.02"),
        [
            dataclasses.replace(made_up_track(title, "Artist A"), isrc="GBAAA2500002")
            for title in ("Anthem C", "Anthem B")
        ],
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert _songs(archive) == {frozenset({"Anthem A", "Anthem C"})}
    assert summary.separated == ()


def test_recordings_taken_apart_that_the_dj_then_says_are_one_song_are_not_reported(archive: Archive) -> None:
    isrcs = {"Anthem A": "GBAAA2500001", "Anthem D": "GBAAA2500002"}

    def recording(title: str, isrc: str | None = None) -> Item:
        return dataclasses.replace(made_up_track(title, "Artist A"), isrc=isrc or isrcs.get(title))

    library = FakeMusicLibrary()
    for title in ("Anthem", "Anthem A", "Anthem B", "Anthem C", "Anthem D", "Anthem E"):
        library.add(set_playlist(f"DD Rock 2025.01.{len(library.listed) + 1:02}"), [recording(title)])
    one_song = [("Anthem", "Anthem C"), ("Anthem A", "Anthem B"), ("Anthem D", "Anthem E")]
    apart = [("Anthem B", "Anthem C"), ("Anthem A", "Anthem E")]
    answers = {frozenset(pair): True for pair in one_song} | {frozenset(pair): False for pair in apart}
    import_from_history(archive, library, DJ(near_misses=answers), TODAY)
    assert _songs(archive) == {frozenset(pair) for pair in one_song}
    # Anthem is Anthem A, which stays with Anthem B, so apart from Anthem C. Then Anthem B is Anthem D, so nothing keeps
    # those two apart any more, and the DJ is asked about them.
    library.add(set_playlist("DD Rock 2025.04.01"), [recording("Anthem", isrcs["Anthem A"])])
    library.add(set_playlist("DD Rock 2025.04.02"), [recording("Anthem B", isrcs["Anthem D"])])

    dj = DJ(near_misses={frozenset({"Anthem A", "Anthem C"}): True})
    summary = import_from_history(archive, library, dj, TODAY)

    assert _songs(archive) == {frozenset({"Anthem A", "Anthem C"}), frozenset({"Anthem D", "Anthem E"})}
    assert [(found.recording.title, found.from_recording.title) for found in summary.separated] == [
        ("Anthem D", "Anthem A")
    ]


def test_a_recording_taken_out_of_a_song_is_still_reported_when_the_one_left_there_turns_out_to_be_a_third(
    archive: Archive,
) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)
    other_edit = dataclasses.replace(_RADIO_EDIT, id="other-edit", title="Anthem (Radio Edit)", isrc="GBAAA2500002")
    _import_next(archive, library, other_edit)

    summary = _import_next(
        archive, library, _SINGLE_WITH_ITS_ISRC, dataclasses.replace(_RADIO_EDIT, isrc="GBAAA2500002")
    )

    assert _songs(archive) == {frozenset({"Anthem (Radio Edit)"}), frozenset({"Anthem (Album Version)"})}
    by_title = {recording.title: recording for recording in song_recordings(archive)}
    assert summary.separated == (Separated(by_title["Anthem (Album Version)"], by_title["Anthem (Radio Edit)"]),)


def test_a_recording_taken_into_a_song_the_dj_made_is_not_listed_as_grouped_automatically(archive: Archive) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT)
    [grouped] = _import_next(archive, library, _SINGLE, made_up_track("Anthem - Demo", "Artist A")).grouped
    ungroup(archive, grouped.recording.id)
    single_and_demo = frozenset({"Anthem", "Anthem - Demo"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={single_and_demo: True}), TODAY)

    summary = _import_next(archive, library, _ALBUM, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {
        frozenset({"Anthem - Radio Edit"}),
        frozenset({"Anthem (Album Version)", "Anthem - Demo"}),
    }
    assert summary.grouped == ()


@pytest.mark.parametrize("one_set", [True, False], ids=["in one set", "in two sets"])
def test_a_grouping_of_a_recording_that_turns_out_to_be_another_is_not_listed_even_when_its_number_is_reused(
    archive: Archive, one_set: bool
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, _ALBUM)
    # The single is the last recording added, so the ballad takes its number once it's gone.
    then: list[Item] = [_SINGLE_WITH_ITS_ISRC, made_up_track("Ballad", "Artist B")]
    if one_set:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE, *then])
    else:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE])
        library.add(set_playlist("DD Rock 2025.04.02"), then)

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit", "Anthem (Album Version)"}), frozenset({"Ballad"})}
    assert summary.grouped == ()


def test_a_grouping_with_a_recording_that_turns_out_to_be_another_is_listed_with_that_one(archive: Archive) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _SINGLE)
    extended_mix = made_up_track("Anthem (Extended Mix)", "Artist A")

    # The extended mix is grouped with the single, and then the album's recording, which the single turns out to be.
    summary = _import_next(archive, library, extended_mix, _ALBUM, _SINGLE_WITH_ITS_ISRC)

    assert [(found.recording.title, found.with_recording.title) for found in summary.grouped] == [
        ("Anthem (Extended Mix)", "Anthem (Album Version)"),
        ("Anthem (Album Version)", "Anthem (Extended Mix)"),
    ]


def test_a_recording_two_others_turn_out_to_be_is_reported_once_as_taken_out_of_a_song(archive: Archive) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)
    extended_mix = made_up_track("Anthem (Extended Mix)", "Artist A")
    _import_next(archive, library, extended_mix)

    summary = _import_next(
        archive, library, _SINGLE_WITH_ITS_ISRC, dataclasses.replace(extended_mix, isrc="GBAAA2500001")
    )

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})}
    assert [(found.recording.title, found.from_recording.title) for found in summary.separated] == [
        ("Anthem (Album Version)", "Anthem - Radio Edit")
    ]


@pytest.mark.parametrize("one_set", [True, False], ids=["in one set", "in two sets"])
def test_recordings_taken_apart_that_then_turn_out_to_be_the_same_are_not_reported(
    archive: Archive, one_set: bool
) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)
    radio_edit = dataclasses.replace(_RADIO_EDIT, isrc="GBAAA2500001")
    if one_set:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE_WITH_ITS_ISRC, radio_edit])
    else:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE_WITH_ITS_ISRC])
        library.add(set_playlist("DD Rock 2025.04.02"), [radio_edit])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert _songs(archive) == {frozenset({"Anthem (Album Version)"})}
    assert summary.separated == ()


def test_a_near_miss_answered_for_a_recording_merged_into_another_is_not_asked_again(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    library = _library(
        ("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")])
    )
    import_from_history(archive, library, DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): False}), TODAY)
    # The album's recording is first seen on its own, with its ISRC, and the single's then turns out to be it.
    library.add(
        set_playlist("DD Rock 2025.01.21"), [dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")]
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.28"), [dataclasses.replace(single, isrc="GBAAA2500001")])
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.asked_near_misses == []


def test_the_song_of_a_recording_merged_into_another_is_gone(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [single, _local_file("anthem (my edit)")]), ("DD Rock 2025.01.14", [album])
    )
    import_from_history(archive, library, DJ(), TODAY)
    merged, local, _ = song_recordings(archive)
    ungroup(archive, merged.id)
    [merged_song] = {recording.song for recording in song_recordings(archive) if recording.id == merged.id}
    library.add(set_playlist("DD Rock 2025.01.21"), [dataclasses.replace(single, isrc="GBAAA2500001")])

    import_from_history(archive, library, DJ(), TODAY)

    with pytest.raises(SongNotFound):
        link_local_file(archive, local.id, merged_song)


def test_a_near_miss_the_dj_grouped_stays_grouped_when_its_recording_turns_out_to_be_another(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    library = _library(
        ("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")])
    )
    import_from_history(archive, library, DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True}), TODAY)
    # The album's recording is first seen with its ISRC under another title, and the single's then turns out to be it.
    album = dataclasses.replace(single, id="album-anthem", title="Anthem (Album)", isrc="GBAAA2500001")
    library.add(set_playlist("DD Rock 2025.01.21"), [album])
    library.add(set_playlist("DD Rock 2025.01.28"), [dataclasses.replace(single, isrc="GBAAA2500001")])
    again = DJ(near_misses={frozenset({"Anthem (Album)", "Anthem"}): None})

    import_from_history(archive, library, again, TODAY)

    anthem, demo = song_recordings(archive)
    assert (anthem.title, demo.title) == ("Anthem (Album)", "Anthem - Demo")
    assert anthem.song == demo.song
    assert frozenset({"Anthem - Demo", "Anthem (Album)"}) not in again.asked_pairs()


def test_a_recording_grouped_after_an_isrc_merge_in_the_same_set_joins_the_merged_recordings_song(
    archive: Archive,
) -> None:
    # Anthem is first seen without its ISRC, and again with one that a duet of it already has, so the two are merged.
    anthem = made_up_track("Anthem", "Artist A")
    duet = dataclasses.replace(
        made_up_track("Anthem", "Artist A", "Artist B"), id="recording-duet", isrc="GBAAA2500001"
    )
    library = _library(
        ("DD Rock 2025.01.07", [anthem, duet]),
        (
            "DD Rock 2025.01.14",
            [
                made_up_track("Anthem - Radio Edit", "Artist A"),
                dataclasses.replace(anthem, isrc="GBAAA2500001"),
                made_up_track("Anthem (Extended Mix)", "Artist A"),
            ],
        ),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 2
    _, merged, extended_mix = every_set(archive, TODAY)[1].tracks
    assert isinstance(merged, Recording)
    assert isinstance(extended_mix, Recording)
    assert extended_mix.song == merged.song
