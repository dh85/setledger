"""Which playlists the import takes as sets, and what it does when one is renamed, changed or can't be read."""

import dataclasses
from datetime import date

import pytest
from support import DJ, TODAY, FakeMusicLibrary, every_set, made_up_track, set_playlist
from support import library as _library
from support import recordings as _recordings

from setledger.domain import Status
from setledger.music_library import UnreadableListing
from setledger.operations import ConfirmVenueNames, ImportSummary, import_from_history
from setledger.storage import Archive


def test_imports_each_set_playlist_with_its_tracks_in_playlist_order(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2025.10.31 (Halloween)"),
        [made_up_track("Thriller", "Artist A"), made_up_track("Zombie", "Artist B"), made_up_track("Ghost")],
    )
    library.add(set_playlist("Pepsi Blues 2025.11.04"), [made_up_track("Blue Song", "Artist C")])

    import_from_history(archive, library, DJ(), TODAY)

    assert [
        (found.venue, found.set_date, found.theme, [track.title for track in _recordings(found)])
        for found in every_set(archive, TODAY)
    ] == [
        ("DD Rock", date(2025, 10, 31), "Halloween", ["Thriller", "Zombie", "Ghost"]),
        ("Pepsi Blues", date(2025, 11, 4), None, ["Blue Song"]),
    ]


def test_a_set_dated_before_today_is_performed_and_one_dated_today_or_later_is_planned(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2026.12.27", [made_up_track("Yesterday")]),
        ("DD Rock 2026.12.28", [made_up_track("Today")]),
        ("DD Rock 2026.12.29", [made_up_track("Tomorrow")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.status for found in every_set(archive, TODAY)] == [Status.PERFORMED, Status.PLANNED, Status.PLANNED]
    assert (summary.performed, summary.planned) == (1, 2)


def test_an_entry_the_library_could_not_read_in_its_list_of_playlists_is_named_and_the_rest_imported(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    unreadable = UnreadableListing(position=2, name="Gym Mix", reason="id")
    library.unreadable_listings.append(unreadable)

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 1
    assert summary.unreadable_listings == (unreadable,)


def test_only_playlists_the_dj_owns_whose_names_strictly_name_a_set_are_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14 (Xmas)", [made_up_track("Anthem")]),
        ("Gym Mix", [made_up_track("Anthem")]),
        ("DD Rock 07.01.2025", [made_up_track("Anthem")]),
        ("DD Rock 2025.02.30", [made_up_track("Anthem")]),
        ("2025.01.21", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.28 extra", [made_up_track("Anthem")]),
        not_owned=("DD Rock 2025.02.04",),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert [(found.set_date, found.theme) for found in every_set(archive, TODAY)] == [
        (date(2025, 1, 7), None),
        (date(2025, 1, 14), "Xmas"),
    ]
    assert dj.asked == [ConfirmVenueNames(("DD Rock",))]


def test_playlists_with_no_date_and_playlists_the_dj_does_not_own_are_only_counted(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Gym Mix", [made_up_track("Anthem")]),
        ("Party 2024", [made_up_track("Anthem")]),
        ("Top 40 of May", [made_up_track("Anthem")]),
        ("Mayhem 2024", [made_up_track("Anthem")]),
        ("Jan Feb Mar 2024", [made_up_track("Anthem")]),
        # Words that only begin like a month's name.
        ("Decades 80 90", [made_up_track("Anthem")]),
        ("Mayhem 12 2025", [made_up_track("Anthem")]),
        ("Marvel 3 2019", [made_up_track("Anthem")]),
        not_owned=("DD Rock 2025.02.04", "Their Mix"),
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 7)]
    assert (summary.undated, summary.not_owned) == (8, 2)
    assert dj.asked == [ConfirmVenueNames(("DD Rock",))]
    assert dj.odd_names == []


def test_an_archived_set_playlist_renamed_to_a_name_with_no_date_is_not_counted_as_undated(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], name="Old Set")

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.already_archived, summary.undated) == (1, 0)


def test_a_playlist_listed_twice_is_imported_once_and_not_called_a_duplicate(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    # As when a playlist is added while the list is paged through, and so moves one along into the next page.
    listed = library.playlists()
    library.playlists = lambda: listed + listed

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.duplicates) == (1, ())


def test_a_set_at_another_venue_on_the_same_set_date_is_a_different_set(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("Pepsi Blues 2025.01.07"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 1
    assert [found.venue for found in every_set(archive, TODAY)] == ["DD Rock", "Pepsi Blues"]


def test_a_set_playlist_renamed_after_its_import_is_left_as_it_was_and_new_sets_still_import(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    renamed = dataclasses.replace(library.listed[0], name="DD Rock 2025.01.08")
    library.listed[0] = renamed
    library.add(set_playlist("DD Rock 2025.02.01"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 7), date(2025, 2, 1)]
    assert (summary.performed, summary.already_archived) == (1, 1)


def test_a_set_playlist_that_cannot_be_read_is_left_out_and_named_and_the_rest_are_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", []),
        ("DD Rock 2025.01.21", [made_up_track("Anthem")]),
    )
    # The middle playlist can no longer be read, as when it's deleted between listing and reading.
    del library.playlist_items["playlist-DD Rock 2025.01.14"]

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 7), date(2025, 1, 21)]
    assert summary.performed == 2
    [unreadable] = summary.unreadable
    assert unreadable.name == "DD Rock 2025.01.14"
    assert unreadable.reason


def test_a_set_playlist_that_could_not_be_read_is_imported_once_it_can_be(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    del library.playlist_items["playlist-DD Rock 2025.01.07"]
    import_from_history(archive, library, DJ(), TODAY)
    library.playlist_items["playlist-DD Rock 2025.01.07"] = [made_up_track("Anthem")]

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.unreadable) == (1, ())
    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 7)]


def test_a_set_playlist_renamed_to_a_new_venue_name_after_its_import_asks_nothing(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], name="DD Rocks 2025.01.07")
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert again.asked == []
    assert summary == ImportSummary(
        performed=0, planned=0, already_archived=1, unconfirmed_venue=(), duplicates=(), changed_since_import=0
    )


def test_the_summary_counts_archived_set_playlists_that_have_changed_since_their_import(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]), ("DD Rock 2025.01.14", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], change_marker="changed on the night")

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.already_archived, summary.changed_since_import) == (2, 1)


@pytest.mark.parametrize(
    ("when_imported", "now"),
    [(None, "marker"), ("marker", None), (None, None)],
    ids=["when it was imported", "now", "both times"],
)
def test_a_set_whose_change_marker_is_unknown_is_not_counted_as_changed(
    archive: Archive, when_imported: str | None, now: str | None
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    library.listed[0] = dataclasses.replace(library.listed[0], change_marker=when_imported)
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], change_marker=now)

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.already_archived, summary.changed_since_import) == (1, 0)
