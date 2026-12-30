"""The import's questions about new venue names and spellings of the ones there are."""

from datetime import date

import pytest
from support import DJ, TODAY, every_set, made_up_track, set_playlist
from support import library as _library

from setledger.operations import (
    ConfirmVenueNames,
    CorrectedName,
    VenueSpelling,
    corrected_names,
    import_from_history,
)
from setledger.storage import Archive


def test_a_new_set_at_a_known_venue_is_imported_without_asking(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Next Week")])
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert again.asked == []
    assert summary.performed == 1
    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 7), date(2025, 1, 14)]


def test_the_dj_confirms_the_new_venue_names_before_any_set_is_stored(archive: Archive) -> None:
    library = _library(
        ("Pepsi Blues 2025.01.08", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    stored_when_asked: list[int] = []

    class Watching(DJ):
        def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
            stored_when_asked.append(len(every_set(archive, TODAY)))
            return super().confirm_venue_names(question)

    dj = Watching()
    import_from_history(archive, library, dj, TODAY)

    assert dj.asked == [ConfirmVenueNames(("DD Rock", "Pepsi Blues"))]
    assert stored_when_asked == [0]


def test_a_set_at_a_venue_the_dj_does_not_confirm_is_left_out_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )

    summary = import_from_history(archive, library, DJ(rejects=frozenset({"Double D Rock"})), TODAY)
    again = DJ(rejects=frozenset({"Double D Rock"}))
    import_from_history(archive, library, again, TODAY)

    assert [found.venue for found in every_set(archive, TODAY)] == ["DD Rock"]
    # Named, so the DJ can see which sets wait on the venue name.
    assert summary.unconfirmed_venue == ("Double D Rock 2019.01.08",)
    assert again.asked == [ConfirmVenueNames(("Double D Rock",))]


def test_a_venue_spelling_the_dj_does_not_confirm_is_put_to_them_with_the_most_likely_venue_first(
    archive: Archive,
) -> None:
    library = _library(
        ("Pepsi Blues 2025.01.08", [made_up_track("Anthem")]),
        ("Peaches & Cream 2025.01.09", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
        ("PEPSI BLUEZ 2019.01.09", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"Double D Rock", "PEPSI BLUEZ"}))

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_spellings == [
        VenueSpelling("Double D Rock", ("DD Rock", "Peaches & Cream", "Pepsi Blues")),
        VenueSpelling("PEPSI BLUEZ", ("Pepsi Blues", "Peaches & Cream", "DD Rock")),
    ]


def test_a_venue_spelling_the_dj_says_is_an_existing_venue_files_its_sets_under_that_venue(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08 (Xmas)", [made_up_track("Anthem")]),
    )
    listed = list(library.listed)
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [(found.venue, found.set_date) for found in every_set(archive, TODAY)] == [
        ("DD Rock", date(2019, 1, 8)),
        ("DD Rock", date(2025, 1, 7)),
    ]
    assert summary.unconfirmed_venue == ()
    # Waiting to be renamed in the provider, and nothing is written there.
    assert summary.corrected == (CorrectedName("Double D Rock 2019.01.08 (Xmas)", "DD Rock 2019.01.08 (Xmas)"),)
    assert corrected_names(archive) == [CorrectedName("Double D Rock 2019.01.08 (Xmas)", "DD Rock 2019.01.08 (Xmas)")]
    assert library.listed == listed


def test_a_venue_spelling_after_one_left_for_later_is_still_resolved(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rok 2019.01.15", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"DD Rok", "Double D Rock"}), spellings={"Double D Rock": "DD Rock"})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [question.name for question in dj.asked_spellings] == ["DD Rok", "Double D Rock"]
    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2019, 1, 8), date(2025, 1, 7)]
    assert summary.unconfirmed_venue == ("DD Rok 2019.01.15",)


def test_a_remembered_venue_spelling_is_recognised_at_a_later_import_without_asking(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    import_from_history(
        archive, library, DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"}), TODAY
    )
    library.add(set_playlist("Double D Rock 2019.01.15"), [made_up_track("Anthem")])
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert (again.asked, again.asked_spellings) == ([], [])
    assert summary.corrected == (CorrectedName("Double D Rock 2019.01.15", "DD Rock 2019.01.15"),)
    assert [found.venue for found in every_set(archive, TODAY)] == ["DD Rock"] * 3


def test_a_venue_spelling_left_for_later_is_left_out_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )

    summary = import_from_history(archive, library, DJ(rejects=frozenset({"Double D Rock"})), TODAY)
    again = DJ(rejects=frozenset({"Double D Rock"}))
    import_from_history(archive, library, again, TODAY)

    assert summary.unconfirmed_venue == ("Double D Rock 2019.01.08",)
    assert [question.name for question in again.asked_spellings] == ["Double D Rock"]


def test_a_venue_spelling_is_not_asked_about_when_there_is_no_standard_venue_name(archive: Archive) -> None:
    library = _library(("Double D Rock 2019.01.08", [made_up_track("Anthem")]))
    dj = DJ(rejects=frozenset({"Double D Rock"}))

    summary = import_from_history(archive, library, dj, TODAY)

    assert dj.asked_spellings == []
    assert summary.unconfirmed_venue == ("Double D Rock 2019.01.08",)


def test_a_venue_spelling_answered_with_a_name_that_is_not_a_standard_venue_is_refused_and_nothing_stored(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "Made Up Venue"})

    with pytest.raises(ValueError, match="Made Up Venue"):
        import_from_history(archive, library, dj, TODAY)

    assert (every_set(archive, TODAY), archive.venue_names()) == ([], set())


def test_an_answer_naming_a_venue_that_was_not_proposed_adds_nothing(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))

    class Inventing(DJ):
        def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
            return super().confirm_venue_names(question) | {"Made Up Venue"}

    import_from_history(archive, library, Inventing(), TODAY)
    again = DJ()
    library.add(set_playlist("Made Up Venue 2025.02.01"), [made_up_track("Anthem")])
    import_from_history(archive, library, again, TODAY)

    assert again.asked == [ConfirmVenueNames(("Made Up Venue",))]


def test_venues_confirmed_earlier_still_count_when_a_new_one_is_confirmed(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 2025.01.08"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.already_archived, summary.unconfirmed_venue) == (2, 1, ())
