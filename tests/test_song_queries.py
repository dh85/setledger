"""Asking about songs, their plays and rediscoveries, through the operations, with a real archive."""

import dataclasses
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Literal

import pytest
from support import DJ, FakeMusicLibrary, made_up_track, set_playlist

from setledger.domain import Recording
from setledger.music_library import Artist, Episode, Item, Track, UnavailableItem
from setledger.operations import (
    ArtistNotFound,
    DateRangeReversed,
    FoundSongs,
    ImpossibleFilter,
    PlayCounts,
    VenueNotFound,
    find_songs,
    import_from_history,
    link_local_file,
    play_counts,
    rediscoveries,
    sets,
)
from setledger.settings import Settings
from setledger.storage import Archive, open_archive

TODAY = date(2026, 12, 28)

ANTHEM = made_up_track("Anthem", "Artist A")
ANTHEM_EDIT = made_up_track("Anthem - Radio Edit", "Artist A")
ZOMBIE = made_up_track("Zombie", "Artist B")
DUET = made_up_track("Duet", "Artist B", "Artist A")
GHOST = made_up_track("Ghost", "Artist C")
PLANNED = made_up_track("Planned Song", "Artist C")


@pytest.fixture
def empty(new_archive: Path) -> Iterator[Archive]:
    with open_archive(new_archive) as opened:
        yield opened


def _import(archive: Archive, sets: dict[str, list[Item]], dj: DJ | None = None) -> None:
    library = FakeMusicLibrary()
    for name, items in sets.items():
        library.add(set_playlist(name), items)
    import_from_history(archive, library, dj or DJ(), TODAY)


@pytest.fixture
def archive(empty: Archive) -> Archive:
    """Four performed sets and a planned one. Anthem is played in three, once as its radio edit."""
    _import(
        empty,
        {
            "DD Rock 2025.01.07": [ANTHEM, ZOMBIE, Episode("Talk"), UnavailableItem()],
            "DD Rock 2026.03.03": [ANTHEM_EDIT, DUET],
            "Pepsi Blues 2026.06.02": [ANTHEM, GHOST],
            "Pepsi Blues 2026.09.01": [ZOMBIE],
            "DD Rock 2026.12.29": [PLANNED, GHOST],
        },
    )
    return empty


def _plays(found: FoundSongs) -> list[tuple[str, int]]:
    return [(one.song.title, one.plays) for one in found.songs]


def _titles(found: FoundSongs) -> list[str]:
    return [one.song.title for one in found.songs]


def test_finds_every_song_once_the_most_played_first_whichever_recording_was_played(archive: Archive) -> None:
    found = find_songs(archive, TODAY)

    assert _plays(found) == [("Anthem", 3), ("Zombie", 2), ("Duet", 1), ("Ghost", 1), ("Planned Song", 0)]
    assert found.total == 5


def test_a_song_is_shown_as_its_most_recently_played_recording(empty: Archive) -> None:
    _import(
        empty,
        {
            "DD Rock 2025.01.07": [ANTHEM],
            "DD Rock 2025.01.14": [ANTHEM_EDIT],
            "DD Rock 2026.12.29": [ANTHEM],
        },
    )

    assert _titles(find_songs(empty, TODAY)) == ["Anthem - Radio Edit"]


def test_a_song_played_at_two_venues_on_one_set_date_is_shown_alike_whichever_was_imported_first(
    empty: Archive,
) -> None:
    _import(empty, {"Pepsi Blues 2025.01.07": [ANTHEM_EDIT, ZOMBIE], "DD Rock 2025.01.07": [ZOMBIE, ANTHEM]})

    assert _titles(find_songs(empty, TODAY)) == ["Anthem - Radio Edit", "Zombie"]


def test_plays_count_at_the_venue_and_in_the_dates_asked_for_but_last_played_is_anywhere(archive: Archive) -> None:
    found = find_songs(archive, TODAY, venue="dd rock", since=date(2025, 1, 7), until=date(2026, 3, 3))

    assert [(one.song.title, one.plays, one.last_played) for one in found.songs] == [
        ("Anthem", 2, date(2026, 6, 2)),
        ("Duet", 1, date(2026, 3, 3)),
        ("Zombie", 1, date(2026, 9, 1)),
    ]


@pytest.mark.parametrize(
    ("since", "until", "titles"),
    [
        (date(2026, 9, 1), None, ["Zombie", "Ghost", "Planned Song"]),
        (date(2026, 9, 2), None, ["Ghost", "Planned Song"]),
        (None, date(2025, 1, 7), ["Anthem", "Zombie"]),
        (None, date(2025, 1, 6), []),
    ],
    ids=["since a set", "since the day after it", "until a set", "until the day before it"],
)
def test_finds_only_the_songs_of_sets_in_a_date_range(
    archive: Archive, since: date | None, until: date | None, titles: list[str]
) -> None:
    assert _titles(find_songs(archive, TODAY, since=since, until=until)) == titles


@pytest.mark.parametrize(
    ("fewest", "most", "titles"),
    [
        (2, None, ["Anthem", "Zombie"]),
        (None, 1, ["Duet", "Ghost", "Planned Song"]),
        (2, 2, ["Zombie"]),
        (0, 0, ["Planned Song"]),
    ],
)
def test_finds_only_the_songs_with_a_play_count_in_a_range(
    archive: Archive, fewest: int | None, most: int | None, titles: list[str]
) -> None:
    assert _titles(find_songs(archive, TODAY, min_plays=fewest, max_plays=most)) == titles


@pytest.mark.parametrize(
    ("since", "until", "titles"),
    [
        (None, date(2026, 6, 2), ["Anthem", "Duet", "Ghost"]),
        (None, date(2026, 6, 1), ["Duet"]),
        (date(2026, 6, 2), None, ["Anthem", "Zombie", "Ghost"]),
        (date(2026, 6, 3), date(2026, 12, 31), ["Zombie"]),
    ],
)
def test_finds_only_the_songs_last_played_in_a_date_range_and_never_an_unplayed_one(
    archive: Archive, since: date | None, until: date | None, titles: list[str]
) -> None:
    found = find_songs(archive, TODAY, last_played_since=since, last_played_until=until)

    assert _titles(found) == titles


@pytest.mark.parametrize(
    ("written", "titles"), [("artist a", ["Anthem", "Duet"]), ("Artist C", ["Ghost", "Planned Song"])]
)
def test_finds_only_the_songs_crediting_an_artist_wherever_they_are_credited(
    archive: Archive, written: str, titles: list[str]
) -> None:
    assert _titles(find_songs(archive, TODAY, artist=written)) == titles


def test_an_artist_credited_on_any_recording_of_a_song_is_one_of_the_songs_artists(empty: Archive) -> None:
    remix = made_up_track("Anthem - Artist R Remix", "Artist A", "Artist R")
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Artist R Remix"}): True})
    _import(empty, {"DD Rock 2025.01.07": [remix], "DD Rock 2025.01.14": [ANTHEM]}, dj)

    [found] = find_songs(empty, TODAY, artist="Artist R").songs

    assert (found.song.title, found.plays) == ("Anthem", 2)
    assert [artist.name for artist in found.song.artists] == ["Artist A", "Artist R"]


def _local_file(title: str, *artists: str) -> Track:
    return dataclasses.replace(
        made_up_track(title), id=None, artists=tuple(Artist(name, None) for name in artists), local=True
    )


def _link(archive: Archive, title: str, song: str) -> None:
    songs = {found.song.title: found.song.id for found in find_songs(archive, TODAY).songs}
    tracks = [track for each in sets(archive, TODAY) for track in each.tracks if isinstance(track, Recording)]
    [local] = [track for track in tracks if track.title == title]
    link_local_file(archive, local.id, songs[song])


@pytest.mark.parametrize(
    ("streamed", "local"),
    [("DD Rock 2025.01.07", "DD Rock 2025.01.14"), ("DD Rock 2025.01.14", "DD Rock 2025.01.07")],
    ids=["shown as the local file", "shown as the streamed recording"],
)
def test_an_artist_of_a_song_and_of_a_local_file_linked_to_it_is_one_artist(
    empty: Archive, streamed: str, local: str
) -> None:
    _import(empty, {streamed: [DUET], local: [_local_file("My Edit", "artist a", "Guest")]})
    _link(empty, "My Edit", "Duet")

    [found] = find_songs(empty, TODAY).songs

    assert {artist.name for artist in found.song.artists} == {"Artist A", "Artist B", "Guest"}
    assert len(found.song.artists) == 3
    assert _counted(play_counts(empty, TODAY, by="artist")) == [("Artist A", 2), ("Artist B", 2), ("Guest", 2)]
    assert _plays(find_songs(empty, TODAY, artist="Artist A")) == [(found.song.title, 2)]


def test_an_artists_name_matches_however_its_accents_are_stored(empty: Archive) -> None:
    # One character for an accented letter, or the letter and then its accent: they look the same.
    composed, decomposed = "Beyonc\N{LATIN SMALL LETTER E WITH ACUTE}", "Beyonce\N{COMBINING ACUTE ACCENT}"
    _import(
        empty,
        {
            "DD Rock 2025.01.07": [made_up_track("Duet", composed)],
            "DD Rock 2025.01.14": [_local_file("My Edit", decomposed)],
        },
    )
    _link(empty, "My Edit", "Duet")

    assert _counted(play_counts(empty, TODAY, by="artist")) == [(composed, 2)]
    assert find_songs(empty, TODAY, artist=decomposed).total == 1
    assert find_songs(empty, TODAY, artist=composed.upper()).total == 1


def test_an_artist_of_two_local_files_of_one_song_is_one_artist(empty: Archive) -> None:
    _import(
        empty,
        {
            "DD Rock 2025.01.07": [_local_file("My Edit", "Artist A")],
            "DD Rock 2025.01.14": [_local_file("B", "Artist A")],
        },
    )
    _link(empty, "B", "My Edit")

    assert _counted(play_counts(empty, TODAY, by="artist")) == [("Artist A", 2)]


def test_an_artist_of_a_local_file_that_is_its_own_song_is_counted_apart(empty: Archive) -> None:
    _import(empty, {"DD Rock 2025.01.07": [ANTHEM], "DD Rock 2025.01.14": [_local_file("Demo Take 3", "Artist A")]})

    assert _counted(play_counts(empty, TODAY, by="artist")) == [("Artist A", 1), ("Artist A", 1)]


def test_two_artists_with_one_name_credited_on_one_song_are_counted_apart(empty: Archive) -> None:
    namesakes = dataclasses.replace(
        made_up_track("Duet"), artists=(Artist("Artist A", "artist-1"), Artist("Artist A", "artist-2"))
    )
    _import(empty, {"DD Rock 2025.01.07": [namesakes]})

    assert _counted(play_counts(empty, TODAY, by="artist")) == [("Artist A", 1), ("Artist A", 1)]


def test_an_artist_the_archive_does_not_know_is_refused_with_those_most_like_the_name(empty: Archive) -> None:
    names = ["Metallica", "Megadeth", "Muse", "Mogwai", "Madness", "ABBA"]
    _import(empty, {"DD Rock 2025.01.07": [made_up_track(f"Song by {name}", name) for name in names]})

    with pytest.raises(ArtistNotFound) as refused:
        find_songs(empty, TODAY, artist="Metalica")

    assert refused.value.name == "Metalica"
    assert refused.value.closest[0] == "Metallica"
    assert len(refused.value.closest) == 5


def test_an_artist_with_no_name_is_never_found_or_suggested(empty: Archive) -> None:
    nameless = dataclasses.replace(ANTHEM, artists=(Artist(None, None), *ANTHEM.artists))
    _import(empty, {"DD Rock 2025.01.07": [nameless]})

    with pytest.raises(ArtistNotFound) as refused:
        find_songs(empty, TODAY, artist="None")

    assert refused.value.closest == ("Artist A",)


def test_unplayed_songs_are_those_planned_but_never_played_at_any_venue(archive: Archive) -> None:
    # Ghost is planned at DD Rock too, but it's been played at Pepsi Blues.
    assert _plays(find_songs(archive, TODAY, venue="DD Rock", unplayed=True)) == [("Planned Song", 0)]
    assert _titles(find_songs(archive, TODAY, venue="Pepsi Blues", unplayed=True)) == []


def test_a_planned_set_counts_as_played_once_its_set_date_has_passed(archive: Archive) -> None:
    assert _titles(find_songs(archive, date(2026, 12, 29), unplayed=True)) == ["Planned Song"]
    assert _titles(find_songs(archive, date(2026, 12, 30), unplayed=True)) == []


def test_a_song_played_twice_in_one_set_is_two_plays(empty: Archive) -> None:
    _import(empty, {"DD Rock 2025.01.07": [ANTHEM, ZOMBIE, ANTHEM_EDIT]})

    assert _plays(find_songs(empty, TODAY)) == [("Anthem - Radio Edit", 2), ("Zombie", 1)]


def _released(track: Track, release_date: str | None) -> Track:
    return dataclasses.replace(track, release_date=release_date)


@pytest.mark.parametrize(
    ("release_date", "new"),
    [
        ("2025-12-28", True),
        ("2025-12-27", False),
        ("2026", True),
        ("2025", False),
        ("2026-01", True),
        ("2025-12", False),
        ("2027-02-01", True),
        ("0000", False),
        (None, False),
    ],
)
def test_a_new_release_is_a_song_first_released_in_the_last_12_months(
    empty: Archive, release_date: str | None, new: bool
) -> None:
    _import(empty, {"DD Rock 2026.12.01": [_released(ANTHEM, release_date)]})

    assert _titles(find_songs(empty, TODAY, new_release=True)) == (["Anthem"] if new else [])


def test_an_old_song_released_again_on_a_compilation_is_not_a_new_release(empty: Archive) -> None:
    edit = _released(ANTHEM_EDIT, "2026-11-01")
    _import(
        empty,
        {"DD Rock 2025.01.07": [_released(ANTHEM, "1991")], "DD Rock 2026.12.01": [edit, _released(ZOMBIE, "2026-10")]},
    )

    # The old recording counts even when it's outside the dates asked for.
    assert _titles(find_songs(empty, TODAY, since=date(2026, 1, 1), new_release=True)) == ["Zombie"]


@pytest.mark.parametrize(
    ("today", "months", "first_day", "day_before"),
    [
        (date(2026, 12, 28), 1, "2026-11-28", "2026-11-27"),
        (date(2026, 1, 15), 1, "2025-12-15", "2025-12-14"),
        (date(2026, 3, 31), 1, "2026-02-28", "2026-02-27"),
        (date(2028, 2, 29), 12, "2027-02-28", "2027-02-27"),
        (date(2026, 12, 28), 2025 * 12, "0001-12-28", "0001-12-27"),
        (date(2026, 12, 28), 1_000_000, "0001-01-01", None),
    ],
)
def test_the_new_release_window_is_a_setting_in_calendar_months(
    empty: Archive, today: date, months: int, first_day: str, day_before: str | None
) -> None:
    _import(
        empty,
        {
            "DD Rock 2025.12.01": [
                _released(ANTHEM, first_day),
                _released(ZOMBIE, day_before),
            ]
        },
    )

    found = find_songs(empty, today, new_release=True, settings=Settings(new_release_months=months))

    assert _titles(found) == ["Anthem"]


def test_finds_only_the_songs_meeting_every_filter(empty: Archive) -> None:
    def new(title: str, artist: str = "Artist A") -> Track:
        return _released(made_up_track(title, artist), "2026-02-01")

    wanted, once, recent = new("Wanted"), new("Played Once"), new("Played Since")
    other_artist, old = new("By Another", "Artist B"), _released(made_up_track("Old", "Artist A"), "1991")
    elsewhere, earlier = new("Played Elsewhere"), new("Played Earlier")
    _import(
        empty,
        {
            "Pepsi Blues 2026.02.03": [earlier],
            "Pepsi Blues 2026.02.10": [earlier],
            "Pepsi Blues 2026.03.03": [wanted, once, recent, other_artist, old],
            "Pepsi Blues 2026.03.10": [wanted, recent, other_artist, old],
            "DD Rock 2026.03.17": [elsewhere, once],
            "DD Rock 2026.03.24": [elsewhere],
            "DD Rock 2026.11.03": [recent],
        },
    )

    found = find_songs(
        empty,
        TODAY,
        venue="Pepsi Blues",
        since=date(2026, 3, 1),
        artist="Artist A",
        min_plays=2,
        last_played_until=date(2026, 6, 1),
        new_release=True,
    )

    assert _plays(found) == [("Wanted", 2)]


def test_a_limited_answer_still_gives_the_total(archive: Archive) -> None:
    found = find_songs(archive, TODAY, limit=2)

    assert _titles(found) == ["Anthem", "Zombie"]
    assert found.total == 5


def test_an_answer_holds_50_at_most_unless_asked_for_more(empty: Archive) -> None:
    _import(empty, {"DD Rock 2025.01.07": [made_up_track(f"Song {number}") for number in range(51)]})

    assert (len(find_songs(empty, TODAY).songs), len(find_songs(empty, TODAY, limit=51).songs)) == (50, 51)


def test_songs_played_as_often_come_by_title_whatever_its_case(empty: Archive) -> None:
    titles = ["beta", "Gamma", "Alpha"]
    _import(empty, {"DD Rock 2025.01.07": [made_up_track(title) for title in titles]})

    assert _titles(find_songs(empty, TODAY)) == ["Alpha", "beta", "Gamma"]


def test_filters_that_could_hold_nothing_whatever_the_archive_holds_are_refused(archive: Archive) -> None:
    with pytest.raises(DateRangeReversed):
        find_songs(archive, TODAY, since=date(2026, 1, 2), until=date(2026, 1, 1))
    with pytest.raises(DateRangeReversed):
        find_songs(archive, TODAY, last_played_since=date(2026, 1, 2), last_played_until=date(2026, 1, 1))
    with pytest.raises(ImpossibleFilter):
        find_songs(archive, TODAY, min_plays=3, max_plays=2)
    with pytest.raises(ImpossibleFilter):
        find_songs(archive, TODAY, limit=0)
    with pytest.raises(VenueNotFound):
        find_songs(archive, TODAY, venue="Made Up Venue")
    assert len(find_songs(archive, TODAY, limit=1).songs) == 1


def _counted(found: PlayCounts) -> list[tuple[str, int]]:
    return [(count.name, count.plays) for count in found.counts]


def test_plays_of_a_radio_edit_and_an_album_version_of_one_song_add_up(archive: Archive) -> None:
    found = play_counts(archive, TODAY, by="song")

    # A planned song hasn't been played, so it has no play count.
    assert _counted(found) == [("Anthem", 3), ("Zombie", 2), ("Duet", 1), ("Ghost", 1)]
    assert found.total == 4


def test_every_artist_credited_on_a_song_has_its_plays(archive: Archive) -> None:
    assert _counted(play_counts(archive, TODAY, by="artist")) == [("Artist A", 4), ("Artist B", 3), ("Artist C", 1)]


def test_plays_of_any_recording_of_a_song_count_for_an_artist_credited_on_only_one(empty: Archive) -> None:
    remix = made_up_track("Anthem - Artist R Remix", "Artist A", "Artist R")
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Artist R Remix"}): True})
    _import(empty, {"DD Rock 2025.01.07": [remix], "DD Rock 2025.01.14": [ANTHEM], "DD Rock 2025.01.21": [ANTHEM]}, dj)

    assert _counted(play_counts(empty, TODAY, by="artist")) == [("Artist A", 3), ("Artist R", 3)]


def test_two_artists_with_one_name_are_counted_apart_and_one_with_no_name_not_at_all(empty: Archive) -> None:
    other = dataclasses.replace(ZOMBIE, artists=(Artist("Artist A", "another-artist-a"), Artist(None, None)))
    _import(empty, {"DD Rock 2025.01.07": [ANTHEM, other], "DD Rock 2025.01.14": [other]})

    assert _counted(play_counts(empty, TODAY, by="artist")) == [("Artist A", 2), ("Artist A", 1)]
    assert _counted(play_counts(empty, TODAY, by="song")) == [("Zombie", 2), ("Anthem", 1)]
    # Asking for the name finds the songs of both.
    assert _titles(find_songs(empty, TODAY, artist="Artist A")) == ["Zombie", "Anthem"]


def test_counts_plays_by_venue_under_its_standard_name(empty: Archive) -> None:
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})
    _import(
        empty,
        {
            "Pepsi Blues 2025.01.07": [ANTHEM],
            "DD Rock 2025.01.07": [ANTHEM, Episode("Talk"), UnavailableItem()],
            "Double D Rock 2019.01.15": [ZOMBIE],
        },
        dj,
    )

    assert _counted(play_counts(empty, TODAY, by="venue")) == [("DD Rock", 2), ("Pepsi Blues", 1)]


def test_counts_only_the_plays_at_a_venue_in_a_date_range(archive: Archive) -> None:
    found = play_counts(
        archive, TODAY, by="artist", venue="PEPSI BLUES", since=date(2026, 6, 2), until=date(2026, 8, 31)
    )

    assert _counted(found) == [("Artist A", 1), ("Artist C", 1)]
    assert _counted(play_counts(archive, TODAY, by="venue", until=date(2026, 3, 3))) == [("DD Rock", 4)]


@pytest.mark.parametrize("by", ["song", "artist", "venue"])
def test_what_was_played_as_often_comes_by_name_whatever_its_case(
    empty: Archive, by: Literal["song", "artist", "venue"]
) -> None:
    names = ["beta", "Gamma", "Alpha"]
    _import(empty, {f"{name} 2025.01.07": [made_up_track(name, name)] for name in names})

    assert _counted(play_counts(empty, TODAY, by=by)) == [("Alpha", 1), ("beta", 1), ("Gamma", 1)]


def test_limited_play_counts_still_give_the_total(empty: Archive) -> None:
    _import(empty, {"DD Rock 2025.01.07": [made_up_track(f"Song {number}") for number in range(51)]})

    found = play_counts(empty, TODAY, by="song")

    assert (len(found.counts), found.total) == (50, 51)
    assert len(play_counts(empty, TODAY, by="song", limit=1).counts) == 1


def test_play_counts_no_set_could_hold_are_refused(archive: Archive) -> None:
    with pytest.raises(DateRangeReversed):
        play_counts(archive, TODAY, by="song", since=date(2026, 1, 2), until=date(2026, 1, 1))
    with pytest.raises(ImpossibleFilter):
        play_counts(archive, TODAY, by="song", limit=0)
    with pytest.raises(VenueNotFound):
        play_counts(archive, TODAY, by="song", venue="Made Up Venue")


def test_rediscoveries_are_the_songs_played_before_the_longest_since_last_played_anywhere_first(
    archive: Archive,
) -> None:
    found = rediscoveries(archive, TODAY)

    # Anthem was played first, but again since, at another venue. Planned Song has never been played.
    assert [(one.song.title, one.last_played, one.plays) for one in found.songs] == [
        ("Duet", date(2026, 3, 3), 1),
        ("Anthem", date(2026, 6, 2), 3),
        ("Ghost", date(2026, 6, 2), 1),
        ("Zombie", date(2026, 9, 1), 2),
    ]
    assert found.total == 4


def test_limited_rediscoveries_still_give_the_total(empty: Archive) -> None:
    _import(empty, {"DD Rock 2025.01.07": [made_up_track(f"Song {number}") for number in range(51)]})

    found = rediscoveries(empty, TODAY)

    assert (len(found.songs), found.total) == (50, 51)
    assert len(rediscoveries(empty, TODAY, limit=1).songs) == 1
    with pytest.raises(ImpossibleFilter):
        rediscoveries(empty, TODAY, limit=0)
