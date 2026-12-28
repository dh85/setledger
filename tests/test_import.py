"""The first import from history, through the operations, with a fake music library and a real archive."""

import contextlib
import dataclasses
import re
import sqlite3
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from support import FakeMusicLibrary, made_up_track, set_playlist

from setledger import domain
from setledger.domain import Recording, Status, Unavailable
from setledger.music_library import Artist, Episode, Item, SourceError, UnavailableItem, UnreadableListing
from setledger.operations import (
    ConfirmVenueNames,
    ImportSummary,
    Reading,
    ReplaceUnavailable,
    import_from_history,
    sets,
)
from setledger.storage import Archive, StorageError, open_archive

TODAY = date(2026, 12, 28)


class DJ:
    """Answers the import's questions as a test says, and records each question asked."""

    def __init__(self, rejects: frozenset[str] = frozenset(), replaces: frozenset[str] = frozenset()) -> None:
        self.rejects = rejects
        self.replaces = replaces
        """The set playlists whose unavailable items the DJ can replace."""
        self.asked: list[ConfirmVenueNames] = []
        self.asked_to_replace: list[ReplaceUnavailable] = []

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        self.asked.append(question)
        return frozenset(question.names) - self.rejects

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        self.asked_to_replace.append(question)
        return question.name in self.replaces


@pytest.fixture
def archive(tmp_path: Path) -> Iterator[Archive]:
    with open_archive(tmp_path / "archive.db") as opened:
        yield opened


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
        for found in sets(archive, TODAY)
    ] == [
        ("DD Rock", date(2025, 10, 31), "Halloween", ["Thriller", "Zombie", "Ghost"]),
        ("Pepsi Blues", date(2025, 11, 4), None, ["Blue Song"]),
    ]


def _library(*playlists: tuple[str, list[Item]], not_owned: tuple[str, ...] = ()) -> FakeMusicLibrary:
    library = FakeMusicLibrary()
    for name, items in playlists:
        library.add(set_playlist(name), items)
    for name in not_owned:
        library.add(set_playlist(name, owner="another-dj"), [made_up_track("Their Song", "Their Artist")])
    return library


def test_a_set_dated_before_today_is_performed_and_one_dated_today_or_later_is_planned(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2026.12.27", [made_up_track("Yesterday")]),
        ("DD Rock 2026.12.28", [made_up_track("Today")]),
        ("DD Rock 2026.12.29", [made_up_track("Tomorrow")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.status for found in sets(archive, TODAY)] == [Status.PERFORMED, Status.PLANNED, Status.PLANNED]
    assert (summary.performed, summary.planned) == (1, 2)


def test_a_recording_on_two_releases_is_one_recording_matched_by_its_isrc(archive: Archive) -> None:
    single = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="single-anthem", isrc="GBAAA2500001")
    album = dataclasses.replace(single, id="album-anthem")
    library = _library(("DD Rock 2025.01.07", [single]), ("Pepsi Blues 2025.01.08", [album]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first == second
    assert first is not None
    assert first.isrc == "GBAAA2500001"


def test_a_recording_with_no_isrc_is_matched_by_its_provider_id(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem]), ("Pepsi Blues 2025.01.08", [anthem]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first == second


def test_different_recordings_stay_apart(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001")]),
        ("Pepsi Blues 2025.01.08", [dataclasses.replace(made_up_track("Anthem", "Artist A"), isrc="GBAAA2500002")]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id


def test_artists_are_matched_by_provider_id_and_kept_in_credited_order(archive: Archive) -> None:
    duet = made_up_track("Duet", "Artist A", "Artist B")
    solo = made_up_track("Solo", "Artist B")
    same_name = dataclasses.replace(made_up_track("Other"), artists=(Artist("Artist B", "another-artist-id"),))
    library = _library(("DD Rock 2025.01.07", [duet, solo, same_name]))

    import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    duet_artists, solo_artists, other_artists = (recording.artists for recording in _recordings(found))
    assert [artist.name for artist in duet_artists] == ["Artist A", "Artist B"]
    assert solo_artists == duet_artists[1:]
    assert other_artists[0].name == "Artist B"
    assert other_artists[0] != duet_artists[1]


def test_an_artist_with_no_provider_id_is_kept_by_name(archive: Archive) -> None:
    demo = dataclasses.replace(
        made_up_track("Demo Take 3"), id=None, artists=(Artist("My Band", None), Artist(None, None)), local=True
    )
    library = _library(("DD Rock 2025.01.07", [demo, demo]))

    import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    first, second = _recordings(found)
    assert first is not None
    assert second is not None
    assert [artist.name for artist in first.artists] == ["My Band", None]
    # A local file is its own recording, and nothing is guessed about its artists.
    assert first.id != second.id
    assert first.artists[0] != second.artists[0]


def test_an_item_that_is_not_a_track_keeps_its_position(archive: Archive) -> None:
    library = _library(
        (
            "DD Rock 2025.01.07",
            [made_up_track("Intro"), UnavailableItem(), Episode("A podcast episode"), made_up_track("Outro")],
        )
    )

    import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == [
        "Intro",
        "not available",
        "episode: A podcast episode",
        "Outro",
    ]


def _recordings(found: domain.Set) -> list[Recording]:
    """The set's recordings, for a set where every position is a track."""
    assert all(isinstance(track, Recording) for track in found.tracks)
    return [track for track in found.tracks if isinstance(track, Recording)]


def _described(item: Recording | domain.Episode | Unavailable) -> str:
    match item:
        case Recording():
            return item.title
        case domain.Episode():
            return f"episode: {item.title}"
        case Unavailable():
            return "not available"


def test_an_episode_with_no_title_is_kept_as_an_episode(archive: Archive) -> None:
    import_from_history(archive, _library(("DD Rock 2025.01.07", [Episode(None)])), DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert found.tracks == (domain.Episode(None),)


def test_the_dj_is_asked_about_a_set_playlists_unavailable_items_by_position(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem(), made_up_track("Song"), UnavailableItem()]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    # Counted from 1, as the DJ sees them in the playlist.
    assert dj.asked_to_replace == [ReplaceUnavailable("DD Rock 2025.01.07", positions=(2, 4))]


def test_unavailable_items_the_dj_cannot_replace_are_recorded_as_not_available(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert found.tracks[1] == Unavailable()
    assert summary.performed == 1
    assert summary.recorded_unavailable == ("DD Rock 2025.01.07",)


def test_a_set_playlist_whose_unavailable_items_the_dj_will_replace_waits_for_the_next_import(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))

    summary = import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)

    assert sets(archive, TODAY) == []
    assert (summary.performed, summary.to_replace) == (0, ("DD Rock 2025.01.07",))


def test_the_set_playlists_after_one_left_to_replace_are_still_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [UnavailableItem()]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )

    import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 14)]


def test_a_set_playlist_is_imported_once_the_dj_has_replaced_its_unavailable_items(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))
    import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)
    library.playlist_items["playlist-DD Rock 2025.01.07"] = [made_up_track("Intro"), made_up_track("Replacement")]
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Intro", "Replacement"]
    assert (summary.performed, dj.asked_to_replace) == (1, [])


def test_a_set_playlist_with_no_unavailable_items_asks_nothing_about_them(archive: Archive) -> None:
    dj = DJ()

    import_from_history(archive, _library(("DD Rock 2025.01.07", [made_up_track("Anthem")])), dj, TODAY)

    assert dj.asked_to_replace == []


def test_progress_carries_what_the_import_has_done_so_far(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", []),
        ("DD Rock 2025.01.21", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.28", [made_up_track("Anthem")]),
    )
    del library.playlist_items["playlist-DD Rock 2025.01.14"]
    reported: list[Reading] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    # As the last playlist is read: the two before it are done, one imported and one unreadable.
    so_far = reported[-1].so_far
    assert (so_far.performed, [found.name for found in so_far.unreadable]) == (1, ["DD Rock 2025.01.14"])
    assert so_far.duplicates == ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)")


def test_importing_again_changes_nothing_and_asks_nothing(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("Pepsi Blues 2026.12.30", [made_up_track("Planned Song", "Artist B")]),
    )
    import_from_history(archive, library, DJ(), TODAY)
    before = sets(archive, TODAY)
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert sets(archive, TODAY) == before
    assert again.asked == []
    assert summary == ImportSummary(
        performed=0, planned=0, already_archived=2, unconfirmed_venue=(), duplicates=(), changed_since_import=0
    )


def test_a_new_set_at_a_known_venue_is_imported_without_asking(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Next Week")])
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert again.asked == []
    assert summary.performed == 1
    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7), date(2025, 1, 14)]


def test_the_dj_confirms_the_new_venue_names_before_any_set_is_stored(archive: Archive) -> None:
    library = _library(
        ("Pepsi Blues 2025.01.08", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    stored_when_asked: list[int] = []

    class Watching(DJ):
        def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
            stored_when_asked.append(len(sets(archive, TODAY)))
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

    assert [found.venue for found in sets(archive, TODAY)] == ["DD Rock"]
    # Named, so the DJ can see which sets wait on the venue name.
    assert summary.unconfirmed_venue == ("Double D Rock 2019.01.08",)
    assert again.asked == [ConfirmVenueNames(("Double D Rock",))]


def test_an_entry_the_library_could_not_read_in_its_list_of_playlists_is_named_and_the_rest_imported(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    unreadable = UnreadableListing(position=2, name="Gym Mix", reason="id")
    library.unreadable_listings.append(unreadable)

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 1
    assert summary.unreadable_listings == (unreadable,)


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

    assert [(found.set_date, found.theme) for found in sets(archive, TODAY)] == [
        (date(2025, 1, 7), None),
        (date(2025, 1, 14), "Xmas"),
    ]
    assert dj.asked == [ConfirmVenueNames(("DD Rock",))]


def test_two_playlists_for_one_set_are_both_left_out(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 14)]
    # Named, so the DJ can rename or delete one of them.
    assert summary.duplicates == ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)")


def test_a_playlist_listed_twice_is_imported_once_and_not_called_a_duplicate(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    # As when a playlist is added while the list is paged through, and so moves one along into the next page.
    listed = library.playlists()
    library.playlists = lambda: listed + listed

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.duplicates) == (1, ())


def test_tells_how_far_through_reading_set_playlists_it_is(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]), ("DD Rock 2025.01.14", []))
    reported: list[Reading] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    assert [(now.number, now.total, now.name) for now in reported] == [
        (1, 2, "DD Rock 2025.01.07"),
        (2, 2, "DD Rock 2025.01.14"),
    ]


def test_tells_nothing_of_reading_when_there_is_nothing_new(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    reported: list[Reading] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    assert reported == []


def test_the_archive_is_backed_up_before_each_import(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Next Week")])

    import_from_history(archive, library, DJ(), TODAY)

    assert [len(_set_dates(backup)) for backup in _backups(archive)] == [0, 1]


def _backups(archive: Archive) -> list[Path]:
    """The backups beside the archive, oldest first, in the folder named exactly `backups`."""
    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    return sorted(folder.iterdir())


def _set_dates(database: Path) -> list[str]:
    """The set dates a backup holds, read with plain SQLite: a backup is a database anyone can open."""
    with contextlib.closing(sqlite3.connect(database)) as connection:
        return [row[0] for row in connection.execute("SELECT set_date FROM sets")]


def test_sets_are_listed_by_set_date_and_then_venue(archive: Archive) -> None:
    # The venue confirmed first, and its sets stored first, sorts last by name.
    library = _library(
        ("Pepsi Blues 2025.01.07", [made_up_track("Anthem")]), ("Pepsi Blues 2025.01.01", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])

    import_from_history(archive, library, DJ(), TODAY)

    assert [(found.set_date, found.venue) for found in sets(archive, TODAY)] == [
        (date(2025, 1, 1), "Pepsi Blues"),
        (date(2025, 1, 7), "DD Rock"),
        (date(2025, 1, 7), "Pepsi Blues"),
        (date(2025, 1, 14), "DD Rock"),
    ]


def test_a_recording_keeps_its_details(archive: Archive) -> None:
    anthem = dataclasses.replace(
        made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001", duration_ms=245000, release_date="2025-03"
    )
    library = _library(("DD Rock 2025.01.07", [anthem]))

    import_from_history(archive, library, DJ(), TODAY)

    [recording] = _recordings(sets(archive, TODAY)[0])
    assert recording is not None
    assert (recording.title, recording.isrc, recording.duration_ms, recording.release_date) == (
        "Anthem",
        "GBAAA2500001",
        245000,
        "2025-03",
    )


def test_the_same_id_from_another_provider_is_another_recording_and_artist(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    import_from_history(archive, _library(("DD Rock 2025.01.07", [anthem])), DJ(), TODAY)
    elsewhere = _library(("DD Rock 2025.01.14", [anthem]))
    elsewhere.provider = "another-provider"

    import_from_history(archive, elsewhere, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert first.artists[0] != second.artists[0]


def test_a_set_at_another_venue_on_the_same_set_date_is_a_different_set(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("Pepsi Blues 2025.01.07"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 1
    assert [found.venue for found in sets(archive, TODAY)] == ["DD Rock", "Pepsi Blues"]


def test_venues_confirmed_earlier_still_count_when_a_new_one_is_confirmed(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 2025.01.08"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.already_archived, summary.unconfirmed_venue) == (2, 1, ())


@pytest.fixture
def far_from_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Local time 14 hours ahead of UTC."""
    if not hasattr(time, "tzset"):
        pytest.skip("only POSIX can change the local time zone while running")
    monkeypatch.setenv("TZ", "Etc/GMT-14")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("far_from_utc")
def test_a_backup_is_named_for_when_it_was_made_in_utc(archive: Archive) -> None:
    before = datetime.now(UTC)

    import_from_history(archive, _library(), DJ(), TODAY)

    [backup] = _backups(archive)
    made = datetime.strptime(backup.name, "archive-%Y%m%dT%H%M%S%fZ.db").replace(tzinfo=UTC)
    assert before <= made <= datetime.now(UTC)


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

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7), date(2025, 2, 1)]
    assert (summary.performed, summary.already_archived) == (1, 1)


def test_a_recording_first_seen_without_its_isrc_keeps_one_identity_once_the_isrc_appears(archive: Archive) -> None:
    without = made_up_track("Anthem", "Artist A")
    with_isrc = dataclasses.replace(without, isrc="GBAAA2500001")
    album = dataclasses.replace(with_isrc, id="album-anthem")
    library = _library(
        ("DD Rock 2025.01.07", [without]), ("DD Rock 2025.01.14", [with_isrc]), ("DD Rock 2025.01.21", [album])
    )

    import_from_history(archive, library, DJ(), TODAY)

    recordings = [_recordings(found)[0] for found in sets(archive, TODAY)]
    assert recordings[0] is not None
    assert len({recording.id for recording in recordings if recording}) == 1
    assert recordings[0].isrc == "GBAAA2500001"


@pytest.mark.parametrize("written", ["gbaaa2500001", " GBAAA2500001 "])
def test_an_isrc_matches_however_it_is_written(archive: Archive, written: str) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(made_up_track("Anthem"), id="single", isrc="GBAAA2500001")]),
        ("DD Rock 2025.01.14", [dataclasses.replace(made_up_track("Anthem"), id="album", isrc=written)]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first == second


def test_an_empty_isrc_matches_nothing(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(made_up_track("Anthem"), isrc="")]),
        ("DD Rock 2025.01.14", [dataclasses.replace(made_up_track("Other Song"), isrc="")]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert first.isrc is None


def test_a_set_playlist_that_cannot_be_read_is_left_out_and_named_and_the_rest_are_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", []),
        ("DD Rock 2025.01.21", [made_up_track("Anthem")]),
    )
    # The middle playlist can no longer be read, as when it's deleted between listing and reading.
    del library.playlist_items["playlist-DD Rock 2025.01.14"]

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7), date(2025, 1, 21)]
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
    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7)]


def test_a_music_library_that_cannot_be_read_at_all_stops_the_import_and_keeps_the_sets_already_imported(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem")])
    # As when the connection drops: every playlist would fail, so trying the rest would only wait on each one.
    library.reading_error = SourceError("could not reach Spotify: connection refused")

    with pytest.raises(SourceError):
        import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7)]


def test_a_music_library_that_cannot_list_its_playlists_stops_the_import(archive: Archive) -> None:
    with pytest.raises(SourceError):
        import_from_history(archive, FakeMusicLibrary(error=SourceError("Spotify returned 503")), DJ(), TODAY)


def test_a_new_playlist_naming_an_archived_set_is_left_out_as_a_duplicate(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    library.add(
        dataclasses.replace(set_playlist("DD Rock 2025.01.07"), id="another-playlist"), [made_up_track("Other Song")]
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert [track.title for track in _recordings(found)] == ["Anthem"]
    assert (summary.already_archived, summary.duplicates, summary.set_already_archived) == (
        1,
        (),
        ("DD Rock 2025.01.07",),
    )


def test_a_backup_that_cannot_be_made_is_a_storage_error_and_nothing_is_imported(archive: Archive) -> None:
    (archive.path.parent / "backups").write_text("a file where the backups folder goes", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        import_from_history(archive, _library(("DD Rock 2025.01.07", [made_up_track("Anthem")])), DJ(), TODAY)

    assert sets(archive, TODAY) == []


def test_an_archive_that_stops_being_readable_is_a_storage_error(archive: Archive) -> None:
    archive.close()
    archive.path.write_text("not a database any more", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        sets(archive, TODAY)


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


def test_a_recording_seen_without_its_isrc_and_then_under_another_id_with_it_is_merged_into_one(
    archive: Archive,
) -> None:
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [single, made_up_track("Other Song")]),
        ("DD Rock 2025.01.14", [album]),
        ("DD Rock 2025.01.21", [dataclasses.replace(single, isrc="GBAAA2500001")]),
        ("DD Rock 2025.01.28", [single]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    archived = sets(archive, TODAY)
    anthems = [_recordings(found)[0] for found in archived]
    assert len({anthem.id for anthem in anthems if anthem}) == 1
    assert {anthem.isrc for anthem in anthems if anthem} == {"GBAAA2500001"}
    assert [track.title for track in _recordings(archived[0])] == ["Anthem", "Other Song"]


def test_the_summary_counts_archived_set_playlists_that_have_changed_since_their_import(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]), ("DD Rock 2025.01.14", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], change_marker="changed on the night")

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.already_archived, summary.changed_since_import) == (2, 1)


def test_a_backup_that_fails_part_way_leaves_nothing_in_the_backups_folder(archive: Archive) -> None:
    archive.close()
    archive.path.write_text("not a database any more", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        import_from_history(archive, _library(), DJ(), TODAY)

    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    assert list(folder.iterdir()) == []


def test_a_backup_that_cannot_read_the_archive_reports_sqlites_reason(archive: Archive) -> None:
    archive.close()
    # Something that can't be opened as a database at all, so the backup fails before it writes anything.
    archive.path.unlink()
    archive.path.mkdir()

    with pytest.raises(StorageError) as raised:
        import_from_history(archive, _library(), DJ(), TODAY)

    # SQLite's own error, not one from cleaning up a partial copy that was never made.
    assert isinstance(raised.value.__cause__, sqlite3.Error)

    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    assert list(folder.iterdir()) == []
