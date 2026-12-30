"""Asking about the archive, through the operations, with a real archive."""

from collections.abc import Iterable
from datetime import date

import pytest
from support import DJ, TODAY, FakeMusicLibrary, made_up_track, set_playlist
from support import library as _library

from setledger import domain
from setledger.domain import Recording, Status, UnknownTrack
from setledger.music_library import Episode, Item, UnavailableItem
from setledger.operations import (
    DateRangeReversed,
    ImpossibleFilter,
    SetNotFound,
    ThemeNotFound,
    VenueNotFound,
    import_from_history,
    sets,
    show_set,
)
from setledger.storage import Archive


def _import(archive: Archive, *names: str, dj: DJ | None = None) -> None:
    """Import a set playlist of one track for each name."""
    library = FakeMusicLibrary()
    for name in names:
        library.add(set_playlist(name), [made_up_track("Anthem", "Artist A")])
    import_from_history(archive, library, dj or DJ(), TODAY)


def _names(found: Iterable[domain.Set | domain.SetSummary]) -> list[str]:
    return [domain.SetName(one.venue, one.set_date, one.theme).playlist_name() for one in found]


def test_lists_only_the_sets_at_a_venue(archive: Archive) -> None:
    _import(archive, "DD Rock 2025.10.31", "Pepsi Blues 2025.11.04", "DD Rock 2025.11.07")

    assert _names(sets(archive, TODAY, venue="DD Rock").sets) == ["DD Rock 2025.11.07", "DD Rock 2025.10.31"]


@pytest.mark.parametrize(
    ("since", "until", "listed"),
    [
        (date(2025, 10, 31), None, ["DD Rock 2025.11.07", "DD Rock 2025.10.31"]),
        (None, date(2025, 10, 31), ["DD Rock 2025.10.31", "DD Rock 2025.10.24"]),
        (date(2025, 10, 25), date(2025, 11, 6), ["DD Rock 2025.10.31"]),
        (date(2025, 11, 8), None, []),
    ],
    ids=["since a day", "until a day", "between two days", "after every set"],
)
def test_lists_only_the_sets_in_a_date_range_its_first_and_last_days_included(
    archive: Archive, since: date | None, until: date | None, listed: list[str]
) -> None:
    _import(archive, "DD Rock 2025.10.24", "DD Rock 2025.10.31", "DD Rock 2025.11.07")

    assert _names(sets(archive, TODAY, since=since, until=until).sets) == listed


def test_a_date_range_that_ends_before_it_starts_is_refused(archive: Archive) -> None:
    _import(archive, "DD Rock 2025.10.31")

    with pytest.raises(DateRangeReversed):
        sets(archive, TODAY, since=date(2025, 11, 1), until=date(2025, 10, 31))
    # One day is a range.
    assert _names(sets(archive, TODAY, since=date(2025, 10, 31), until=date(2025, 10, 31)).sets) == [
        "DD Rock 2025.10.31"
    ]


def test_lists_only_the_sets_with_a_theme(archive: Archive) -> None:
    _import(archive, "DD Rock 2024.12.17 (Xmas)", "DD Rock 2025.10.31 (Halloween)", "DD Rock 2025.11.07")

    assert _names(sets(archive, TODAY, theme="Xmas").sets) == ["DD Rock 2024.12.17 (Xmas)"]


def test_lists_only_the_sets_meeting_every_filter(archive: Archive) -> None:
    _import(
        archive,
        "DD Rock 2023.12.19 (Xmas)",
        "DD Rock 2024.12.17 (Xmas)",
        "DD Rock 2024.12.24",
        "Pepsi Blues 2024.12.20 (Xmas)",
    )

    found = sets(archive, TODAY, venue="DD Rock", since=date(2024, 1, 1), theme="Xmas")

    assert _names(found.sets) == ["DD Rock 2024.12.17 (Xmas)"]


@pytest.mark.parametrize("written", ["dd rock", "Double D Rock", "double d rock"])
def test_finds_a_venue_whatever_its_case_or_by_another_spelling_of_it(archive: Archive, written: str) -> None:
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})
    _import(archive, "Double D Rock 2019.01.15", "DD Rock 2025.10.31", "Pepsi Blues 2025.11.04", dj=dj)

    assert _names(sets(archive, TODAY, venue=written).sets) == ["DD Rock 2025.10.31", "DD Rock 2019.01.15"]


@pytest.mark.parametrize("written", ["xmas", "Xmass", "XMASS"])
def test_finds_a_theme_whatever_its_case_or_by_another_spelling_of_it(archive: Archive, written: str) -> None:
    dj = DJ(rejects=frozenset({"Xmass"}), spellings={"Xmass": "Xmas"})
    _import(archive, "DD Rock 2023.12.19 (Xmass)", "DD Rock 2024.12.17 (Xmas)", "DD Rock 2025.10.31", dj=dj)

    assert _names(sets(archive, TODAY, theme=written).sets) == [
        "DD Rock 2024.12.17 (Xmas)",
        "DD Rock 2023.12.19 (Xmas)",
    ]


def test_a_venue_the_archive_does_not_know_is_refused_with_those_it_does(archive: Archive) -> None:
    _import(archive, "Pepsi Blues 2025.11.04", "DD Rock 2025.10.31")

    with pytest.raises(VenueNotFound) as refused:
        sets(archive, TODAY, venue="Made Up Venue")

    assert refused.value.name == "Made Up Venue"
    assert refused.value.known == ("DD Rock", "Pepsi Blues")


def test_a_theme_the_archive_does_not_know_is_refused_with_those_it_does(archive: Archive) -> None:
    _import(archive, "DD Rock 2024.12.17 (Xmas)", "DD Rock 2025.10.31 (Halloween)")

    with pytest.raises(ThemeNotFound) as refused:
        sets(archive, TODAY, theme="Easter")

    assert refused.value.name == "Easter"
    assert refused.value.known == ("Halloween", "Xmas")


def test_two_venues_told_apart_only_by_case_are_never_guessed_between(archive: Archive) -> None:
    _import(archive, "DD Rock 2025.10.31", "DD ROCK 2025.11.07")

    assert _names(sets(archive, TODAY, venue="DD ROCK").sets) == ["DD ROCK 2025.11.07"]
    with pytest.raises(VenueNotFound):
        sets(archive, TODAY, venue="dd rock")


def test_shows_a_set_with_what_was_at_each_position(archive: Archive) -> None:
    library = FakeMusicLibrary()
    items: list[Item] = [
        made_up_track("Zombie", "Artist B"),
        Episode("Talk"),
        UnavailableItem(),
        made_up_track("Anthem"),
    ]
    library.add(set_playlist("DD Rock 2025.10.31 (Halloween)"), items)
    library.add(set_playlist("DD Rock 2025.11.07"), [made_up_track("Other")])
    library.add(set_playlist("Pepsi Blues 2025.10.31"), [made_up_track("Another")])
    import_from_history(archive, library, DJ(), TODAY)

    found = show_set(archive, "DD Rock", date(2025, 10, 31), TODAY)

    assert _names([found]) == ["DD Rock 2025.10.31 (Halloween)"]
    assert found.status == Status.PERFORMED
    assert [track.title if isinstance(track, Recording) else track for track in found.tracks] == [
        "Zombie",
        domain.Episode("Talk"),
        UnknownTrack(),
        "Anthem",
    ]


def test_shows_a_set_under_its_venues_standard_name_when_asked_by_another_spelling(archive: Archive) -> None:
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})
    _import(archive, "DD Rock 2025.10.31", "Double D Rock 2019.01.15", dj=dj)

    assert show_set(archive, "double d rock", date(2025, 10, 31), TODAY).venue == "DD Rock"


def test_a_set_the_archive_does_not_hold_is_refused(archive: Archive) -> None:
    _import(archive, "DD Rock 2025.10.31", "Pepsi Blues 2025.11.04")

    with pytest.raises(SetNotFound):
        show_set(archive, "DD Rock", date(2025, 11, 4), TODAY)
    with pytest.raises(VenueNotFound):
        show_set(archive, "Made Up Venue", date(2025, 10, 31), TODAY)


def test_the_newest_sets_come_first_planned_ones_included_and_those_on_one_set_date_by_venue(archive: Archive) -> None:
    # The venue confirmed first, and its sets stored first, sorts last by name.
    library = _library(
        ("Pepsi Blues 2025.01.07", [made_up_track("Anthem")]), ("Pepsi Blues 2025.01.01", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2027.01.05"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)

    assert [(found.set_date, found.venue, found.status) for found in sets(archive, TODAY).sets] == [
        (date(2027, 1, 5), "DD Rock", Status.PLANNED),
        (date(2025, 1, 7), "DD Rock", Status.PERFORMED),
        (date(2025, 1, 7), "Pepsi Blues", Status.PERFORMED),
        (date(2025, 1, 1), "Pepsi Blues", Status.PERFORMED),
    ]


def test_lists_the_newest_sets_up_to_a_limit_and_says_how_many_meet_the_filters(archive: Archive) -> None:
    _import(archive, "DD Rock 2025.10.24", "DD Rock 2025.10.31", "DD Rock 2025.11.07", "Pepsi Blues 2025.11.04")

    found = sets(archive, TODAY, venue="DD Rock", limit=2)

    assert _names(found.sets) == ["DD Rock 2025.11.07", "DD Rock 2025.10.31"]
    assert found.total == 3


def test_lists_50_sets_unless_more_are_asked_for(archive: Archive) -> None:
    _import(archive, *(f"DD Rock {year}.01.07" for year in range(1970, 2021)))

    found = sets(archive, TODAY)

    assert (len(found.sets), found.total) == (50, 51)
    assert len(sets(archive, TODAY, limit=51).sets) == 51


def test_a_limit_with_no_room_for_a_set_is_refused(archive: Archive) -> None:
    _import(archive, "DD Rock 2025.10.31")

    with pytest.raises(ImpossibleFilter):
        sets(archive, TODAY, limit=0)
    assert len(sets(archive, TODAY, limit=1).sets) == 1


def test_counts_everything_in_each_listed_set(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.10.31", [made_up_track("Zombie"), Episode("Talk"), UnavailableItem(), made_up_track("Anthem")]),
        ("DD Rock 2025.11.07", [made_up_track("Anthem")]),
    )
    import_from_history(archive, library, DJ(), TODAY)

    assert [found.positions for found in sets(archive, TODAY).sets] == [1, 4]
