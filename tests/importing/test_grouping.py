"""Grouping recordings into songs: automatically, by near-misses, by linking local files, and undoing it."""

import contextlib
import dataclasses
import itertools
import shutil
import sqlite3
from pathlib import Path

import pytest
from support import (
    DJ,
    TODAY,
    FakeMusicLibrary,
    anthem_and_its_radio_edit,
    archive_from_before_songs,
    backups,
    every_set,
    local_file,
    made_up_track,
    set_playlist,
    song_recordings,
)
from support import library as _library
from support import songs as _songs

from setledger.domain import Recording
from setledger.music_library import Artist, SourceError
from setledger.operations import (
    AskingNearMisses,
    Grouped,
    NearMisses,
    Reading,
    import_from_history,
    link_local_file,
    recordings_of_its_song,
    ungroup,
)
from setledger.storage import Archive, RecordingNotFound, SongNotFound, open_archive


def test_a_recording_with_no_similar_recording_is_its_own_song(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), made_up_track("Ballad", "Artist A")])
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    anthem, ballad = song_recordings(archive)
    assert anthem.song != ballad.song
    assert summary.grouped == ()


def test_recordings_differing_only_in_a_version_suffix_are_grouped_into_one_song_and_listed(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Radio Edit", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem (Extended Mix)", "Artist A")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    original, radio_edit, extended_mix = song_recordings(archive)
    assert original.song == radio_edit.song == extended_mix.song
    assert summary.grouped == (Grouped(radio_edit, original), Grouped(extended_mix, original))


def _anthem_and_its_demo() -> FakeMusicLibrary:
    return _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")]),
    )


def test_a_near_miss_is_put_to_the_dj_and_one_they_say_is_one_song_is_grouped(archive: Archive) -> None:
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True})

    summary = import_from_history(archive, _anthem_and_its_demo(), dj, TODAY)

    original, demo = song_recordings(archive)
    assert [[(pair.first.id, pair.second.id) for pair in question.pairs] for question in dj.asked_near_misses] == [
        [(original.id, demo.id)]
    ]
    assert original.song == demo.song
    assert (summary.grouped, summary.near_misses_for_later) == ((), 0)


def test_a_near_miss_the_dj_says_is_two_songs_stays_apart_and_is_not_asked_again(archive: Archive) -> None:
    import_from_history(
        archive, _anthem_and_its_demo(), DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): False}), TODAY
    )
    again = DJ()
    import_from_history(archive, _anthem_and_its_demo(), again, TODAY)

    original, demo = song_recordings(archive)
    assert original.song != demo.song
    assert again.asked_near_misses == []


def test_a_near_miss_grouped_by_the_dj_is_not_asked_again(archive: Archive) -> None:
    import_from_history(
        archive, _anthem_and_its_demo(), DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True}), TODAY
    )
    again = DJ()
    import_from_history(archive, _anthem_and_its_demo(), again, TODAY)

    assert again.asked_near_misses == []


def test_a_near_miss_left_for_later_is_counted_and_asked_again_at_the_next_import(archive: Archive) -> None:
    summary = import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    again = DJ()
    import_from_history(archive, _anthem_and_its_demo(), again, TODAY)

    original, demo = song_recordings(archive)
    assert original.song != demo.song
    assert summary.near_misses_for_later == 1
    assert again.asked_pairs() == [frozenset({"Anthem", "Anthem - Demo"})]


def test_near_misses_are_put_to_the_dj_in_batches_of_ten_and_each_only_once(archive: Archive) -> None:
    # Twelve titles, each a near-miss with every other: 66 near-misses.
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 12))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): False for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    assert [len(question.pairs) for question in dj.asked_near_misses] == [10, 10, 10, 10, 10, 10, 6]
    assert set(dj.asked_pairs()) == {frozenset(pair) for pair in itertools.combinations(titles, 2)}


def test_two_songs_the_dj_keeps_apart_are_not_grouped_by_way_of_a_third(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem 1", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem 2", "Artist A")]),
    )
    dj = DJ(
        near_misses={
            frozenset({"Anthem", "Anthem 1"}): True,
            frozenset({"Anthem 1", "Anthem 2"}): True,
            frozenset({"Anthem", "Anthem 2"}): False,
        }
    )

    import_from_history(archive, library, dj, TODAY)

    anthem, first, second = song_recordings(archive)
    assert anthem.song == first.song != second.song
    assert len(dj.asked_near_misses) == 1


class _MiscountingDJ(DJ):
    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        return (True,) * (len(question.pairs) + 1)


def test_answers_that_are_not_one_for_each_near_miss_are_refused_and_none_stored(archive: Archive) -> None:
    with pytest.raises(ValueError, match="near-miss"):
        import_from_history(archive, _anthem_and_its_demo(), _MiscountingDJ(), TODAY)

    original, demo = song_recordings(archive)
    assert original.song != demo.song


def test_a_grouping_undone_makes_the_recording_its_own_song_and_it_is_not_grouped_again(archive: Archive) -> None:
    library = anthem_and_its_radio_edit()
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped

    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    again = DJ()
    summary = import_from_history(archive, library, again, TODAY)

    original, radio_edit = song_recordings(archive)
    assert original.song != radio_edit.song
    assert summary.grouped == ()
    assert again.asked_near_misses == []


def test_a_recording_grouped_after_one_was_taken_out_of_its_song_joins_the_song_it_was_taken_out_of(
    archive: Archive,
) -> None:
    library = anthem_and_its_radio_edit()
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem (Extended Mix)", "Artist A")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    original, radio_edit, extended_mix = song_recordings(archive)
    assert extended_mix.song == original.song != radio_edit.song
    assert summary.grouped == (Grouped(extended_mix, original),)


def _radio_edit_and_extended_mix_ungrouped_from_anthem(archive: Archive) -> FakeMusicLibrary:
    """Each was grouped with "Anthem" at a different import and ungrouped, so nothing keeps the two of them apart."""
    library = FakeMusicLibrary()
    for name, titles in (
        ("DD Rock 2025.01.07", ["Anthem", "Anthem (Extended Mix)"]),
        ("DD Rock 2025.01.14", ["Anthem - Radio Edit"]),
    ):
        library.add(set_playlist(name), [made_up_track(title, "Artist A") for title in titles])
        [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
        ungroup(archive, grouped.recording.id)
    return library


_UNGROUPED = frozenset({"Anthem (Extended Mix)", "Anthem - Radio Edit"})


def test_two_recordings_ungrouped_from_one_song_are_put_to_the_dj_and_grouped_if_they_say_so(archive: Archive) -> None:
    library = _radio_edit_and_extended_mix_ungrouped_from_anthem(archive)
    dj = DJ(near_misses={_UNGROUPED: True})

    summary = import_from_history(archive, library, dj, TODAY)

    original, extended_mix, radio_edit = song_recordings(archive)
    assert dj.asked_pairs() == [_UNGROUPED]
    assert extended_mix.song == radio_edit.song != original.song
    assert summary.grouped == ()


def test_two_recordings_ungrouped_from_one_song_stay_apart_if_the_dj_says_so_and_are_not_asked_about_again(
    archive: Archive,
) -> None:
    library = _radio_edit_and_extended_mix_ungrouped_from_anthem(archive)
    import_from_history(archive, library, DJ(near_misses={_UNGROUPED: False}), TODAY)
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert len({recording.song for recording in song_recordings(archive)}) == 3
    assert again.asked_near_misses == []


def test_two_recordings_ungrouped_from_one_song_and_left_for_later_are_counted_and_asked_about_again(
    archive: Archive,
) -> None:
    library = _radio_edit_and_extended_mix_ungrouped_from_anthem(archive)
    summary = import_from_history(archive, library, DJ(), TODAY)
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert summary.near_misses_for_later == 1
    assert again.asked_pairs() == [_UNGROUPED]


def test_two_recordings_ungrouped_from_one_song_are_asked_about_when_their_lead_artists_differ(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    # The artists are the same, so all three are grouped without asking, whoever is credited first.
    for name, tracks in (
        (
            "DD Rock 2025.01.07",
            [
                made_up_track("Anthem", "Artist A", "Artist B"),
                made_up_track("Anthem (Extended Mix)", "Artist A", "Artist B"),
            ],
        ),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Radio Edit", "Artist B", "Artist A")]),
    ):
        library.add(set_playlist(name), [*tracks])
        [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
        ungroup(archive, grouped.recording.id)
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs() == [_UNGROUPED]


def test_undoing_a_recording_that_is_its_own_song_changes_nothing(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    before = every_set(archive, TODAY)

    undone = ungroup(archive, song_recordings(archive)[0].id)

    assert not undone.was_grouped
    assert every_set(archive, TODAY) == before


def test_a_recordings_song_is_shown_with_the_other_recordings_of_it(archive: Archive) -> None:
    import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY)
    original, radio_edit = song_recordings(archive)

    assert recordings_of_its_song(archive, radio_edit.id) == (radio_edit, [original])
    assert every_set(archive, TODAY)[1].tracks[0] == radio_edit


def test_a_recording_that_is_its_own_song_is_shown_with_no_others(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    demo = song_recordings(archive)[1]

    assert recordings_of_its_song(archive, demo.id) == (demo, [])


def test_the_song_of_a_recording_the_archive_does_not_hold_is_refused(archive: Archive) -> None:
    with pytest.raises(RecordingNotFound, match="7"):
        recordings_of_its_song(archive, 7)


def test_undoing_a_grouping_of_a_recording_the_archive_does_not_hold_is_refused(archive: Archive) -> None:
    with pytest.raises(RecordingNotFound, match="7"):
        ungroup(archive, 7)


def _anthem_and_a_local_file() -> FakeMusicLibrary:
    local = dataclasses.replace(made_up_track("anthem (my edit)"), id=None, artists=(Artist(None, None),), local=True)
    return _library(("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]), ("DD Rock 2025.01.14", [local]))


def test_a_local_file_is_its_own_song_until_the_dj_links_it_to_one(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_a_local_file(), DJ(), TODAY)
    anthem, local = song_recordings(archive)
    assert local.local
    assert local.song != anthem.song

    link_local_file(archive, local.id, anthem.song)

    assert [recording.song for recording in song_recordings(archive)] == [anthem.song, anthem.song]


def test_a_local_file_can_be_linked_to_another_song_after_one(archive: Archive) -> None:
    library = _anthem_and_a_local_file()
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Ballad", "Artist B")])
    import_from_history(archive, library, DJ(), TODAY)
    anthem, local, ballad = song_recordings(archive)

    link_local_file(archive, local.id, anthem.song)
    link_local_file(archive, local.id, ballad.song)

    assert [recording.song for recording in song_recordings(archive)] == [anthem.song, ballad.song, ballad.song]


def _anthem_its_demo_and_a_local_file(archive: Archive) -> tuple[Recording, Recording, Recording]:
    library = _anthem_and_a_local_file()
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem - Demo", "Artist A")])
    import_from_history(archive, library, DJ(), TODAY)
    anthem, local, demo = song_recordings(archive)
    return anthem, local, demo


@pytest.mark.parametrize("song", ["Anthem", "Anthem - Demo"], ids=["archived before the file", "archived after it"])
def test_linking_a_local_file_to_a_song_it_was_kept_apart_from_replaces_that_answer(
    archive: Archive, song: str
) -> None:
    anthem, local, demo = _anthem_its_demo_and_a_local_file(archive)
    linked, other = (anthem, demo) if song == "Anthem" else (demo, anthem)
    link_local_file(archive, local.id, linked.song)
    ungroup(archive, local.id)

    link_local_file(archive, local.id, linked.song)

    assert _songs(archive) == {frozenset({linked.title, "anthem (my edit)"}), frozenset({other.title})}
    # Nothing keeps the file apart from that song now, so in the other's song it doesn't keep that apart either.
    link_local_file(archive, local.id, other.song)
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True})
    import_from_history(archive, FakeMusicLibrary(), dj, TODAY)
    assert _songs(archive) == {frozenset({"Anthem", "Anthem - Demo", "anthem (my edit)"})}


def test_linking_a_local_file_to_a_song_leaves_what_the_songs_other_recordings_are_kept_apart_from(
    archive: Archive,
) -> None:
    anthem, local, _ = _anthem_its_demo_and_a_local_file(archive)
    pair = frozenset({"Anthem", "Anthem - Demo"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={pair: False}), TODAY)

    link_local_file(archive, local.id, anthem.song)

    dj = DJ()
    import_from_history(archive, FakeMusicLibrary(), dj, TODAY)
    assert dj.asked_near_misses == []


@pytest.mark.parametrize("links", [1, 2], ids=["linked once", "linked to the same song twice"])
def test_linking_a_local_file_to_a_song_leaves_it_kept_apart_from_others(archive: Archive, links: int) -> None:
    anthem, local, demo = _anthem_its_demo_and_a_local_file(archive)
    link_local_file(archive, local.id, demo.song)
    ungroup(archive, local.id)

    for _ in range(links):
        link_local_file(archive, local.id, anthem.song)

    # The file's answer keeps the anthem, now its song, apart from the demo, so there's nothing to ask.
    dj = DJ()
    import_from_history(archive, FakeMusicLibrary(), dj, TODAY)
    assert dj.asked_near_misses == []


def test_only_a_local_file_can_be_linked_to_a_song(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    anthem, demo = song_recordings(archive)

    with pytest.raises(ValueError, match="local file"):
        link_local_file(archive, demo.id, anthem.song)

    assert song_recordings(archive)[1].song == demo.song
    # Only the import's.
    assert len(backups(archive)) == 1


def test_a_local_file_cannot_be_linked_to_a_song_the_archive_does_not_hold(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_a_local_file(), DJ(), TODAY)
    _, local = song_recordings(archive)

    with pytest.raises(SongNotFound, match="99"):
        link_local_file(archive, local.id, 99)
    with pytest.raises(RecordingNotFound, match="98"):
        link_local_file(archive, 98, local.song)
    # Only the import's.
    assert len(backups(archive)) == 1


def test_recordings_archived_before_songs_are_grouped_automatically_at_the_next_import(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)

    with open_archive(database) as archive:
        summary = import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY)
        anthem, radio_edit, local = song_recordings(archive)

    assert anthem.song == radio_edit.song != local.song
    assert summary.grouped == (Grouped(radio_edit, anthem),)


def test_a_recording_archived_before_songs_and_ungrouped_is_not_grouped_again(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)

    with open_archive(database) as archive:
        [grouped] = import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY).grouped
        ungroup(archive, grouped.recording.id)
        summary = import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY)

    assert summary.grouped == ()


def test_two_artists_with_one_name_and_different_provider_ids_stay_separate_artists_and_songs(archive: Archive) -> None:
    namesake = dataclasses.replace(
        made_up_track("Anthem", "Artist A"), id="recording-namesakes-anthem", artists=(Artist("Artist A", "namesake"),)
    )
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]), ("DD Rock 2025.01.14", [namesake])
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    first, second = song_recordings(archive)
    assert first.artists[0].name == second.artists[0].name
    assert first.artists[0] != second.artists[0]
    assert first.song != second.song
    assert (summary.grouped, dj.asked_near_misses) == ((), [])


def test_the_song_a_local_file_was_linked_away_from_is_gone(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), local_file("anthem (my edit)")]),
        ("DD Rock 2025.01.14", [local_file("ballad (my edit)")]),
    )
    import_from_history(archive, library, DJ(), TODAY)
    anthem, linked, other = song_recordings(archive)

    link_local_file(archive, linked.id, anthem.song)

    with pytest.raises(SongNotFound):
        link_local_file(archive, other.id, linked.song)


def test_near_misses_are_asked_about_by_the_first_recordings_identity_and_then_the_seconds(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Ballad", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Ballad - Demo", "Artist A")]),
        ("DD Rock 2025.01.28", [made_up_track("Anthem - Demo", "Artist A")]),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs() == [frozenset({"Anthem", "Anthem - Demo"}), frozenset({"Ballad", "Ballad - Demo"})]


def test_near_misses_settled_by_an_earlier_batch_are_not_asked(archive: Archive) -> None:
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 12))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): True for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    assert [len(question.pairs) for question in dj.asked_near_misses] == [10, 1]
    assert len({recording.song for recording in song_recordings(archive)}) == 1
    # Each pair is shown with the songs as they are when it's asked.
    [last] = dj.asked_near_misses[-1].pairs
    assert last.first.song == song_recordings(archive)[0].song


def test_a_near_miss_between_songs_an_earlier_batch_kept_apart_is_not_asked(archive: Archive) -> None:
    # The first batch asks about Anthem with each of Anthem 1 to 10: all one song but the last, which is so kept apart
    # from the rest too.
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 11))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): "Anthem 10" not in pair for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs() == [frozenset({"Anthem", title}) for title in titles[1:]]


def test_a_near_miss_shows_each_recording_with_its_details(archive: Archive) -> None:
    single = dataclasses.replace(made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001", duration_ms=201000)
    demo = dataclasses.replace(made_up_track("Anthem - Demo", "Artist A"), release_date="1999-05")
    library = _library(("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [demo]))
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    [[pair]] = [question.pairs for question in dj.asked_near_misses]
    assert [pair.first, pair.second] == song_recordings(archive)


def test_a_near_miss_asked_after_an_earlier_batch_grouped_its_recordings_shows_their_songs_as_they_are_then(
    archive: Archive,
) -> None:
    # Anthem and Anthem 1 to 10 are near-misses with each other, and Anthem 10 (Demo) and Anthem 1 (Demo) only with
    # those they're demos of, and with each other. The first batch asks about Anthem with each of the ten.
    titles = ["Anthem", "Anthem 10 (Demo)", *(f"Anthem {number}" for number in range(1, 11)), "Anthem 1 (Demo)"]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): True for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    first, second = dj.asked_near_misses[:2]
    anthem_song = first.pairs[0].first.song
    shown = {recording.title: recording.song for pair in second.pairs for recording in (pair.first, pair.second)}
    assert (shown["Anthem 1"], shown["Anthem 10"]) == (anthem_song, anthem_song)


def test_a_near_miss_left_for_later_is_asked_once_however_its_songs_are_grouped_meanwhile(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem Q", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Q Anthem", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem", "Artist A")]),
    )
    dj = DJ(near_misses={frozenset({"Q Anthem", "Anthem"}): True})

    summary = import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs().count(frozenset({"Anthem Q", "Anthem"})) == 1
    assert summary.near_misses_for_later == 1


def test_a_recording_taken_out_of_its_song_was_grouped(archive: Archive) -> None:
    [grouped] = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY).grouped

    assert ungroup(archive, grouped.recording.id).was_grouped


@pytest.mark.parametrize(("b_and_c", "song_count"), [(True, 1), (False, 2)])
def test_a_near_miss_left_for_later_that_later_answers_settle_is_not_counted_as_left(
    archive: Archive, b_and_c: bool, song_count: int
) -> None:
    # A and B are left for later; A is the same song as C, and B the same as C or not: either way A and B are settled.
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem A", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem B", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem C", "Artist A")]),
    )
    dj = DJ(near_misses={frozenset({"Anthem A", "Anthem C"}): True, frozenset({"Anthem B", "Anthem C"}): b_and_c})

    summary = import_from_history(archive, library, dj, TODAY)

    assert len({recording.song for recording in song_recordings(archive)}) == song_count
    assert summary.near_misses_for_later == 0


def test_a_near_miss_said_to_be_one_song_that_other_answers_keep_apart_is_listed_as_overruled(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem (Instrumental)", "Artist A")]),
    )
    dj = DJ(
        near_misses={
            frozenset({"Anthem", "Anthem - Demo"}): True,
            frozenset({"Anthem - Demo", "Anthem (Instrumental)"}): False,
            frozenset({"Anthem", "Anthem (Instrumental)"}): True,
        }
    )

    summary = import_from_history(archive, library, dj, TODAY)

    anthem, demo, instrumental = song_recordings(archive)
    assert anthem.song == demo.song != instrumental.song
    assert [(pair.first.title, pair.second.title) for pair in summary.overruled] == [
        ("Anthem", "Anthem (Instrumental)")
    ]


def test_a_near_miss_overruled_in_an_earlier_batch_is_in_what_is_told_before_the_next(archive: Archive) -> None:
    # Ctrl-C at a later batch prints what was told last, so the DJ still hears about the near-miss overruled before it.
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem (Instrumental)", "Artist A")]),
    )
    for number in range(1, 13):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(f"Ballad {number}", "Artist B")])
    dj = DJ(
        near_misses={
            frozenset({"Anthem", "Anthem - Demo"}): True,
            frozenset({"Anthem - Demo", "Anthem (Instrumental)"}): False,
            frozenset({"Anthem", "Anthem (Instrumental)"}): True,
        }
    )
    reported: list[Reading | AskingNearMisses] = []

    import_from_history(archive, library, dj, TODAY, progress=reported.append)

    asking = [now for now in reported if isinstance(now, AskingNearMisses)]
    assert len(asking) == len(dj.asked_near_misses) > 1
    assert [(pair.first.title, pair.second.title) for pair in asking[-1].so_far.overruled] == [
        ("Anthem", "Anthem (Instrumental)")
    ]


def test_no_near_miss_is_overruled_when_the_answers_agree(archive: Archive) -> None:
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True})

    summary = import_from_history(archive, _anthem_and_its_demo(), dj, TODAY)

    assert summary.overruled == ()


def test_undoing_a_grouping_backs_up_the_archive_first(archive: Archive) -> None:
    [grouped] = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY).grouped

    ungroup(archive, grouped.recording.id)

    *_, before_ungrouping = backups(archive)
    with contextlib.closing(sqlite3.connect(before_ungrouping)) as backup:
        [[songs]] = backup.execute("SELECT count(DISTINCT song_id) FROM recordings").fetchall()
    assert songs == 1
    assert len(backups(archive)) == 2


def test_undoing_a_recording_that_is_its_own_song_makes_no_backup(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)

    ungroup(archive, song_recordings(archive)[0].id)

    assert len(backups(archive)) == 1


def test_linking_a_local_file_backs_up_the_archive_first(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_a_local_file(), DJ(), TODAY)
    before = every_set(archive, TODAY)
    anthem, local = song_recordings(archive)

    link_local_file(archive, local.id, anthem.song)

    _, newest = backups(archive)
    with open_archive(newest) as backup:
        assert every_set(backup, TODAY) == before


def test_linking_a_local_file_to_the_song_it_is_in_makes_no_backup(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_a_local_file(), DJ(), TODAY)
    anthem, local = song_recordings(archive)
    link_local_file(archive, local.id, anthem.song)
    made, before = backups(archive), every_set(archive, TODAY)

    link_local_file(archive, local.id, anthem.song)

    assert backups(archive) == made
    assert every_set(archive, TODAY) == before


def test_near_misses_all_said_to_be_one_song_are_none_of_them_overruled(archive: Archive) -> None:
    titles = ["Anthem", "Anthem - Demo", "Anthem (Instrumental)"]
    library = FakeMusicLibrary()
    for day, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.01.0{day}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): True for pair in itertools.combinations(titles, 2)})

    summary = import_from_history(archive, library, dj, TODAY)

    assert len({recording.song for recording in song_recordings(archive)}) == 1
    assert summary.overruled == ()


def test_importing_again_leaves_two_recordings_ungrouped_from_one_song_as_they_are(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2025.01.07"),
        [made_up_track("Anthem", "Artist A"), made_up_track("Anthem (Extended Mix)", "Artist A")],
    )
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    # Grouped with Anthem, and never with the extended mix, so ungrouping it keeps it apart only from Anthem.
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    before = every_set(archive, TODAY)

    import_from_history(archive, library, DJ(), TODAY)

    assert every_set(archive, TODAY) == before


def test_importing_again_leaves_recordings_as_they_are_when_a_merge_took_the_one_between_them_out(
    archive: Archive,
) -> None:
    single, album, radio_edit, remaster = (
        made_up_track(title, "Artist A")
        for title in ("Anthem", "Anthem (Album Version)", "Anthem - Radio Edit", "Anthem - Remastered")
    )
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [single, remaster])
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    # Both join the single's song, which the remaster is kept apart from only by the single.
    library.add(set_playlist("DD Rock 2025.01.14"), [album, radio_edit])
    _, grouped = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    # The single turns out to be the radio edit, kept apart from the album, so it leaves the album's song.
    library.add(
        set_playlist("DD Rock 2025.01.21"),
        [dataclasses.replace(track, isrc="GBAAA2500001") for track in (single, radio_edit)],
    )
    dj = DJ()
    import_from_history(archive, library, dj, TODAY)
    # Nothing keeps those two apart any more, so the DJ is asked about them in the import that merged the single.
    assert dj.asked_pairs() == [frozenset({"Anthem (Album Version)", "Anthem - Remastered"})]
    before = every_set(archive, TODAY)

    import_from_history(archive, library, DJ(), TODAY)

    assert every_set(archive, TODAY) == before


def _link_file_to(archive: Archive, title: str) -> int:
    """Link the local file "my edit" to that recording's song. Returns the file's recording."""
    by_title = {recording.title: recording for recording in song_recordings(archive)}
    link_local_file(archive, by_title["my edit"].id, by_title[title].song)
    return by_title["my edit"].id


def test_importing_again_leaves_recordings_as_they_are_when_the_local_file_between_them_is_linked_elsewhere(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    single, album = (made_up_track(title, "Artist A") for title in ("Anthem", "Anthem (Album Version)"))
    library.add(set_playlist("DD Rock 2025.01.07"), [single, album, local_file("my edit")])
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    # So the file is kept apart from the album version.
    ungroup(archive, _link_file_to(archive, "Anthem (Album Version)"))
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    # Only the file, now in the radio edit's song, keeps that song apart from the album version. Then it leaves.
    _link_file_to(archive, "Anthem - Radio Edit")
    _link_file_to(archive, "Anthem")
    before = every_set(archive, TODAY)

    import_from_history(archive, library, DJ(), TODAY)

    assert every_set(archive, TODAY) == before


def test_two_recordings_only_a_local_file_kept_apart_are_asked_about_once_a_link_replaces_the_djs_last_answer(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    radio_edit = dataclasses.replace(made_up_track("Anthem - Radio Edit", "Artist A"), isrc="GBAAA2500001")
    ballad = made_up_track("Ballad", "Artist A")
    library.add(
        set_playlist("DD Rock 2025.01.07"),
        [made_up_track("Anthem", "Artist A"), radio_edit, ballad, local_file("my edit")],
    )
    import_from_history(archive, library, DJ(), TODAY)
    # The DJ's only answer keeps the file apart from Ballad.
    ungroup(archive, _link_file_to(archive, "Ballad"))
    _link_file_to(archive, "Anthem")
    # Ballad turns out to be the radio edit, which leaves Anthem's song, as the file is in it.
    library.add(set_playlist("DD Rock 2025.01.14"), [dataclasses.replace(ballad, isrc="GBAAA2500001")])
    import_from_history(archive, library, DJ(), TODAY)
    # This replaces that answer, so nothing at all is kept apart.
    _link_file_to(archive, "Anthem - Radio Edit")
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs() == [frozenset({"Anthem", "Anthem - Radio Edit"})]
    assert summary.grouped == ()


def test_an_import_stopped_after_a_merge_and_run_again_gives_the_same_songs(archive: Archive, tmp_path: Path) -> None:
    single, album, radio_edit, remaster = (
        made_up_track(title, "Artist A")
        for title in ("Anthem", "Anthem (Album Version)", "Anthem - Radio Edit", "Anthem - Remastered")
    )
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [single, remaster])
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.14"), [album, radio_edit])
    _, grouped = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    shutil.copyfile(archive.path, tmp_path / "stopped.db")
    # As in the test above, the single leaves the album's song, and nothing keeps the album and the remaster apart.
    library.add(
        set_playlist("DD Rock 2025.01.21"),
        [dataclasses.replace(track, isrc="GBAAA2500001") for track in (single, radio_edit)],
    )
    last = set_playlist("DD Rock 2025.01.28")
    library.add(last, [made_up_track("Ballad", "Artist A")])
    import_from_history(archive, library, DJ(), TODAY)

    with open_archive(tmp_path / "stopped.db") as stopped:
        library.reading_errors[last.id] = SourceError("could not reach the provider")
        with pytest.raises(SourceError):
            import_from_history(stopped, library, DJ(), TODAY)
        library.reading_errors.clear()
        import_from_history(stopped, library, DJ(), TODAY)

        assert _songs(stopped) == _songs(archive)
