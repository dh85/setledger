"""Several set playlists for one set, and one for a set already archived."""

import dataclasses
import re
from datetime import date

import pytest
from support import DJ, TODAY, FakeMusicLibrary, every_set, made_up_track, set_playlist
from support import library as _library
from support import recordings as _recordings

from setledger.music_library import UnavailableItem
from setledger.operations import DuplicateSet, import_from_history
from setledger.storage import Archive


def test_two_spellings_of_a_venue_for_one_set_date_are_a_duplicate_set(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2019.01.08", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})

    import_from_history(archive, library, dj, TODAY)

    assert dj.duplicate_sets == [
        DuplicateSet(
            "DD Rock",
            date(2019, 1, 8),
            ("DD Rock 2019.01.08", "Double D Rock 2019.01.08"),
            ("playlist-DD Rock 2019.01.08", "playlist-Double D Rock 2019.01.08"),
        )
    ]


def test_two_playlists_for_one_set_are_a_duplicate_set_question_and_neither_is_stored_until_it_is_answered(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)
    again = DJ()
    import_from_history(archive, library, again, TODAY)

    assert dj.duplicate_sets == [
        DuplicateSet(
            "DD Rock",
            date(2025, 1, 7),
            ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)"),
            ("playlist-DD Rock 2025.01.07", "playlist-DD Rock 2025.01.07 (Xmas)"),
        )
    ]
    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 14)]
    # Named, so the DJ can see which playlists wait on the answer.
    assert summary.duplicates == ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)")
    assert again.duplicate_sets == dj.duplicate_sets


def test_the_playlist_the_dj_chooses_for_a_duplicate_set_is_stored_and_the_others_are_left_out(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(chooses={("DD Rock", date(2025, 1, 7)): 1})

    summary = import_from_history(archive, library, dj, TODAY)
    again = DJ()
    later = import_from_history(archive, library, again, TODAY)

    [found] = every_set(archive, TODAY)
    assert (found.theme, [track.title for track in _recordings(found)]) == ("Xmas", ["Other"])
    assert (summary.performed, summary.duplicates, summary.not_chosen) == (1, (), ("DD Rock 2025.01.07",))
    # Once the set is archived, the other playlist names an archived set: it's reported, not asked about again.
    assert again.duplicate_sets == []
    assert later.set_already_archived == ("DD Rock 2025.01.07",)


def test_a_duplicate_set_after_one_left_for_later_is_still_resolved(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(chooses={("DD Rock", date(2025, 1, 14)): 0})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [question.set_date for question in dj.duplicate_sets] == [date(2025, 1, 7), date(2025, 1, 14)]
    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 14)]
    assert (summary.duplicates, summary.not_chosen) == (
        ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)"),
        ("DD Rock 2025.01.14 (Xmas)",),
    )


def test_the_others_for_a_duplicate_set_wait_with_it_when_the_chosen_playlist_is_not_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas Eve)", [made_up_track("Other")]),
        ("Pepsi Blues 2025.01.08", [UnavailableItem()]),
        ("Pepsi Blues 2025.01.08 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(
        rejects=frozenset({"Xmas Eve"}),
        replaces=frozenset({"Pepsi Blues 2025.01.08"}),
        chooses={("DD Rock", date(2025, 1, 7)): 1, ("Pepsi Blues", date(2025, 1, 8)): 0},
    )

    summary = import_from_history(archive, library, dj, TODAY)

    assert every_set(archive, TODAY) == []
    # Neither chosen playlist was imported, so the DJ is asked to choose again, not told to delete the others.
    assert summary.not_chosen == ()
    assert summary.duplicates == ("DD Rock 2025.01.07", "Pepsi Blues 2025.01.08 (Xmas)")


def test_two_playlists_with_one_name_for_a_duplicate_set_are_chosen_between_by_position(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(dataclasses.replace(set_playlist("DD Rock 2025.01.07"), id="the-copy"), [made_up_track("Other")])
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    dj = DJ(chooses={("DD Rock", date(2025, 1, 7)): 1})

    summary = import_from_history(archive, library, dj, TODAY)

    [found] = every_set(archive, TODAY)
    assert [track.title for track in _recordings(found)] == ["Other"]
    assert summary.not_chosen == ("DD Rock 2025.01.07",)
    # Told apart by their IDs, in the same order at every import.
    assert dj.duplicate_sets == [
        DuplicateSet(
            "DD Rock",
            date(2025, 1, 7),
            ("DD Rock 2025.01.07", "DD Rock 2025.01.07"),
            ("playlist-DD Rock 2025.01.07", "the-copy"),
        )
    ]


@pytest.mark.parametrize("answer", [-1, 2])
def test_choosing_a_position_with_no_playlist_in_the_duplicate_set_question_is_refused_and_nothing_stored(
    archive: Archive, answer: int
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )

    with pytest.raises(ValueError, match=re.escape("DD Rock 2025.01.07, DD Rock 2025.01.07 (Xmas)")):
        import_from_history(archive, library, DJ(chooses={("DD Rock", date(2025, 1, 7)): answer}), TODAY)

    assert every_set(archive, TODAY) == []


def test_a_new_playlist_naming_an_archived_set_is_left_out_as_a_duplicate(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    library.add(
        dataclasses.replace(set_playlist("DD Rock 2025.01.07"), id="another-playlist"), [made_up_track("Other Song")]
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = every_set(archive, TODAY)
    assert [track.title for track in _recordings(found)] == ["Anthem"]
    assert (summary.already_archived, summary.duplicates, summary.set_already_archived) == (
        1,
        (),
        ("DD Rock 2025.01.07",),
    )
