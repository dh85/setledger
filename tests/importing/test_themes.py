"""The import's questions about new themes and spellings of the ones there are."""

from datetime import date

import pytest
from support import DJ, TODAY, FakeMusicLibrary, every_set, made_up_track, set_playlist
from support import library as _library

from setledger.operations import ConfirmThemes, CorrectedName, ThemeSpelling, import_from_history
from setledger.storage import Archive


def test_a_new_theme_is_asked_about_once_and_a_confirmed_theme_is_not_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2024.12.24 (Xmas)", [made_up_track("Anthem")]),
        ("DD Rock 2024.10.31 (Halloween)", [made_up_track("Anthem")]),
        ("DD Rock 2025.10.31 (Halloween)", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
    )
    dj = DJ()
    import_from_history(archive, library, dj, TODAY)
    library.add(set_playlist("DD Rock 2025.12.23 (Xmas)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2025.04.20 (Easter)"), [made_up_track("Anthem")])
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert dj.asked_themes == [ConfirmThemes(("Halloween", "Xmas"))]
    # Confirming a new theme doesn't make the DJ's earlier themes count as unconfirmed.
    assert again.asked_themes == [ConfirmThemes(("Easter",))]
    assert (summary.performed, summary.unconfirmed_theme) == (2, ())


def test_a_set_with_a_theme_the_dj_does_not_confirm_is_left_out_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2024.12.24 (Xmass)", [made_up_track("Anthem")]), ("DD Rock 2025.01.07", [made_up_track("Anthem")])
    )

    summary = import_from_history(archive, library, DJ(rejects=frozenset({"Xmass"})), TODAY)
    again = DJ(rejects=frozenset({"Xmass"}))
    import_from_history(archive, library, again, TODAY)

    assert [found.theme for found in every_set(archive, TODAY)] == [None]
    assert summary.unconfirmed_theme == ("DD Rock 2024.12.24 (Xmass)",)
    assert again.asked_themes == [ConfirmThemes(("Xmass",))]


def _with_themes(archive: Archive, *themes: str) -> FakeMusicLibrary:
    """A library whose sets, once imported, have given the archive these confirmed themes."""
    library = FakeMusicLibrary()
    for day, theme in enumerate(themes, start=1):
        library.add(set_playlist(f"DD Rock 2023.12.{day:02} ({theme})"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    return library


def test_a_theme_spelling_the_dj_does_not_confirm_is_put_to_them_with_the_most_likely_theme_first(
    archive: Archive,
) -> None:
    library = _with_themes(archive, "Halloween", "Valentines", "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (xmass)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2024.10.31 (Haloween)"), [made_up_track("Anthem")])
    dj = DJ(rejects=frozenset({"xmass", "Haloween"}))

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_theme_spellings == [
        ThemeSpelling("Haloween", ("Halloween", "Valentines", "Xmas")),
        ThemeSpelling("xmass", ("Xmas", "Valentines", "Halloween")),
    ]


def test_a_theme_spelling_the_dj_says_is_a_theme_files_its_set_under_that_theme_and_is_remembered(
    archive: Archive,
) -> None:
    library = _with_themes(archive, "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (Xmass)"), [made_up_track("Anthem")])
    listed = list(library.listed)
    dj = DJ(rejects=frozenset({"Xmass"}), spellings={"Xmass": "Xmas"})

    summary = import_from_history(archive, library, dj, TODAY)
    library.add(set_playlist("DD Rock 2025.12.24 (Xmass)"), [made_up_track("Anthem")])
    again = DJ()
    later = import_from_history(archive, library, again, TODAY)

    assert [found.theme for found in every_set(archive, TODAY)] == ["Xmas"] * 3
    # Waiting to be renamed in the provider, and nothing is written there.
    assert summary.corrected == (CorrectedName("DD Rock 2024.12.24 (Xmass)", "DD Rock 2024.12.24 (Xmas)"),)
    assert library.listed[: len(listed)] == listed
    assert (again.asked_themes, again.asked_theme_spellings) == ([], [])
    assert later.corrected == (CorrectedName("DD Rock 2025.12.24 (Xmass)", "DD Rock 2025.12.24 (Xmas)"),)


def test_a_theme_spelling_after_one_left_for_later_is_still_resolved(archive: Archive) -> None:
    library = _with_themes(archive, "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (Xmass)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2024.12.25 (Chrismas)"), [made_up_track("Anthem")])
    dj = DJ(rejects=frozenset({"Chrismas", "Xmass"}), spellings={"Xmass": "Xmas"})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [question.theme for question in dj.asked_theme_spellings] == ["Chrismas", "Xmass"]
    assert summary.unconfirmed_theme == ("DD Rock 2024.12.25 (Chrismas)",)
    assert summary.performed == 1


def test_a_theme_spelling_is_not_asked_about_when_there_is_no_confirmed_theme(archive: Archive) -> None:
    library = _library(("DD Rock 2024.12.24 (Xmass)", [made_up_track("Anthem")]))
    dj = DJ(rejects=frozenset({"Xmass"}))

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_theme_spellings == []


def test_a_theme_spelling_answered_with_a_theme_that_is_not_confirmed_is_refused_and_nothing_stored(
    archive: Archive,
) -> None:
    library = _with_themes(archive, "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (Xmass)"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 2025.01.08"), [made_up_track("Anthem")])
    dj = DJ(rejects=frozenset({"Xmass"}), spellings={"Xmass": "Made Up Theme"})

    with pytest.raises(ValueError, match="Made Up Theme"):
        import_from_history(archive, library, dj, TODAY)

    assert (len(every_set(archive, TODAY)), archive.venue_names()) == (1, {"DD Rock"})


def test_the_theme_of_a_set_left_out_as_a_duplicate_is_not_asked_about(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2024.12.24", [made_up_track("Anthem")]), ("DD Rock 2024.12.24 (Xmas)", [made_up_track("Anthem")])
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_themes == []


def test_the_theme_of_a_playlist_not_chosen_for_a_duplicate_set_is_not_asked_about(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(chooses={("DD Rock", date(2025, 1, 7)): 0})

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_themes == []
