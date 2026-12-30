"""The import's questions about odd names, and the corrected names they give."""

import dataclasses
import re
from datetime import date

import pytest
from support import DJ, TODAY, FakeMusicLibrary, every_set, made_up_track, set_playlist
from support import library as _library
from support import recordings as _recordings

from setledger.domain import SetName
from setledger.operations import ConfirmVenueNames, CorrectedName, OddName, corrected_names, import_from_history
from setledger.storage import Archive


def test_an_odd_name_resolved_at_a_remembered_venue_spelling_is_filed_under_its_venue(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    import_from_history(
        archive, library, DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"}), TODAY
    )
    library.add(set_playlist("Double D Rock 15.1.2019"), [made_up_track("Anthem")])
    again = DJ(resolves={"Double D Rock 15.1.2019": SetName("Double D Rock", date(2019, 1, 15), None)})

    summary = import_from_history(archive, library, again, TODAY)

    assert again.asked == []
    assert summary.corrected == (CorrectedName("Double D Rock 15.1.2019", "DD Rock 2019.01.15"),)


def test_each_kind_of_odd_name_is_put_to_the_dj(archive: Archive) -> None:
    odd = [
        "DD Rock 07.01.2025",
        "DD Rock 2025.02.30",
        "2025.01.21",
        "DD Rock 2025.01.28 extra",
        "Pepsi Blues 2025-03-04",
        "Pepsi Blues 2025 03 11",
        "Pepsi Blues 2025_03_18",
        "DD Rock 22 Dec 2025",
        "DD Rock 30th September 2025",
        "DD Rock December 23, 2025",
        "DD Rock Sept 2nd 2025",
        "DD Rock 7-Jan-2025",
        "DD Rock 2025-Jan-07",
        "DD Rock 7.Jan.2025",
        "DD Rock 2025 Jan 07",
        "DD Rock 07 - 01 - 2025",
        "DD Rock 2025. 01. 07",
        "DD Rock2025.01.07",
        "DDRock20250107",
        "DD Rock 2025.01.07Xmas",
        "DD Rock 7th of January 2025",
        "DD Rock 1 Mar. 2025",
        "DD Rock Sep 9 2025",
        "DD Rock 4 June 2025",
    ]
    library = FakeMusicLibrary()
    for name in odd:
        library.add(set_playlist(name), [made_up_track("Anthem")])
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert sorted(question.name for question in dj.odd_names) == sorted(odd)


def test_an_odd_name_resolved_as_a_set_is_stored_with_its_corrected_venue_set_date_and_theme(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 31.10.2025 Halloween", [made_up_track("Thriller")]),
        ("2025.11.04", [made_up_track("Blue Song")]),
    )
    dj = DJ(
        resolves={
            "DD Rock 31.10.2025 Halloween": SetName("DD Rock", date(2025, 10, 31), "Halloween"),
            "2025.11.04": SetName("Pepsi Blues", date(2025, 11, 4), None),
        }
    )

    summary = import_from_history(archive, library, dj, TODAY)

    assert [
        (found.venue, found.set_date, found.theme, [track.title for track in _recordings(found)])
        for found in every_set(archive, TODAY)
    ] == [
        ("DD Rock", date(2025, 10, 31), "Halloween", ["Thriller"]),
        ("Pepsi Blues", date(2025, 11, 4), None, ["Blue Song"]),
    ]
    assert summary.performed == 2
    assert dj.asked == [ConfirmVenueNames(("DD Rock", "Pepsi Blues"))]


def test_a_playlist_marked_as_not_a_set_is_not_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("Best of 2025.01-2025.06", [made_up_track("Anthem")]), ("Best of 2025.07-2025.12", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert (again.odd_names, every_set(archive, TODAY)) == ([], [])
    assert summary.not_a_set == 2


def test_answers_about_odd_names_given_at_different_imports_are_all_remembered(archive: Archive) -> None:
    library = _library(("Best of 2025.01-2025.06", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("Best of 2025.07-2025.12"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.odd_names == []


def test_an_answer_about_an_odd_name_from_one_provider_is_not_taken_for_another(archive: Archive) -> None:
    library = _library(("Best of 2025.01-2025.06", [made_up_track("Anthem")]))
    elsewhere = _library(("Best of 2025.01-2025.06", [made_up_track("Anthem")]))
    elsewhere.provider = "another-provider"
    import_from_history(archive, library, DJ(), TODAY)
    asked_elsewhere = DJ()
    import_from_history(archive, elsewhere, asked_elsewhere, TODAY)
    again, again_elsewhere = DJ(), DJ()

    import_from_history(archive, library, again, TODAY)
    import_from_history(archive, elsewhere, again_elsewhere, TODAY)

    assert asked_elsewhere.odd_names == [OddName("Best of 2025.01-2025.06")]
    assert (again.odd_names, again_elsewhere.odd_names) == ([], [])


def test_an_odd_name_left_for_later_is_named_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 07.01.2025", [made_up_track("Anthem")]), ("DD Rock 14.01.2025", [made_up_track("Anthem")])
    )
    dj = DJ(resolves={"DD Rock 07.01.2025": None})

    summary = import_from_history(archive, library, dj, TODAY)
    again = DJ()
    import_from_history(archive, library, again, TODAY)

    # The odd names after one left for later are still asked about.
    assert dj.odd_names == [OddName("DD Rock 07.01.2025"), OddName("DD Rock 14.01.2025")]
    assert summary.odd_names_for_later == ("DD Rock 07.01.2025",)
    assert again.odd_names == [OddName("DD Rock 07.01.2025")]


def test_an_odd_name_resolved_as_a_set_left_out_for_its_venue_is_not_asked_about_again(archive: Archive) -> None:
    library = _library(("DD Rock 07.01.2025", [made_up_track("Anthem")]))
    resolved = SetName("DD Rock", date(2025, 1, 7), "Xmas")
    import_from_history(
        archive, library, DJ(rejects=frozenset({"DD Rock"}), resolves={"DD Rock 07.01.2025": resolved}), TODAY
    )
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.odd_names == []
    assert [(found.venue, found.set_date, found.theme) for found in every_set(archive, TODAY)] == [
        ("DD Rock", date(2025, 1, 7), "Xmas")
    ]


def test_a_playlist_renamed_since_its_odd_name_was_answered_is_asked_about_again(archive: Archive) -> None:
    library = _library(("DD Rock 07.01.2025", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], name="DD Rock 7.1.2025")
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.odd_names == [OddName("DD Rock 7.1.2025")]


def test_a_corrected_name_waits_to_be_pushed_to_spotify_and_nothing_is_written_there(archive: Archive) -> None:
    library = _library(
        ("DD Rock 07.01.2025 Xmas", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    listed = list(library.listed)
    resolved = SetName("DD Rock", date(2025, 1, 7), "Xmas")

    summary = import_from_history(archive, library, DJ(resolves={"DD Rock 07.01.2025 Xmas": resolved}), TODAY)

    assert corrected_names(archive) == [CorrectedName("DD Rock 07.01.2025 Xmas", "DD Rock 2025.01.07 (Xmas)")]
    assert summary.corrected == (CorrectedName("DD Rock 07.01.2025 Xmas", "DD Rock 2025.01.07 (Xmas)"),)
    assert library.listed == listed


def test_corrected_names_are_listed_by_the_playlists_names(archive: Archive) -> None:
    library = _library(("Pepsi Blues 1.2.2025", [made_up_track("Anthem")]))
    resolves = {
        "Pepsi Blues 1.2.2025": SetName("Pepsi Blues", date(2025, 2, 1), None),
        "DD Rock 7.1.2025": SetName("DD Rock", date(2025, 1, 7), None),
    }
    import_from_history(archive, library, DJ(resolves=resolves), TODAY)
    library.add(set_playlist("DD Rock 7.1.2025"), [made_up_track("Anthem")])

    import_from_history(archive, library, DJ(resolves=resolves), TODAY)

    assert [found.name for found in corrected_names(archive)] == ["DD Rock 7.1.2025", "Pepsi Blues 1.2.2025"]


@pytest.mark.parametrize(
    "answer",
    [
        SetName("", date(2025, 1, 7), None),
        SetName(" DD Rock", date(2025, 1, 7), None),
        SetName("DD Rock", date(2025, 1, 7), "Xmas (late)"),
        SetName("DD Rock", date(2025, 1, 7), ""),
    ],
    ids=["no venue", "venue with a space at one end", "theme with brackets", "empty theme"],
)
def test_an_odd_name_resolved_as_a_set_no_set_playlist_could_be_named_for_is_refused_and_nothing_stored(
    archive: Archive, answer: SetName
) -> None:
    library = _library(("DD Rock 07.01.2025", [made_up_track("Anthem")]))

    with pytest.raises(ValueError, match=re.escape("DD Rock 07.01.2025")):
        import_from_history(archive, library, DJ(resolves={"DD Rock 07.01.2025": answer}), TODAY)

    again = DJ()
    import_from_history(archive, library, again, TODAY)
    assert again.odd_names == [OddName("DD Rock 07.01.2025")]


def test_an_odd_name_resolved_as_a_set_in_an_early_year_keeps_a_four_digit_year(archive: Archive) -> None:
    library = _library(("DD Rock 7.1.999", [made_up_track("Anthem")]))
    resolved = SetName("DD Rock", date(999, 1, 7), None)

    import_from_history(archive, library, DJ(resolves={"DD Rock 7.1.999": resolved}), TODAY)

    assert corrected_names(archive) == [CorrectedName("DD Rock 7.1.999", "DD Rock 0999.01.07")]
