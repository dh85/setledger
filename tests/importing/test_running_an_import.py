"""An import as a whole: its progress, its backup, running it again, and what stops it."""

import contextlib
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from support import DJ, TODAY, FakeMusicLibrary, backups, every_set, made_up_track, set_playlist
from support import library as _library

from setledger.music_library import SourceError
from setledger.operations import AskingNearMisses, ImportSummary, Reading, import_from_history
from setledger.storage import Archive, StorageError


def test_progress_carries_what_the_import_has_done_so_far(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", []),
        ("DD Rock 2025.01.21", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.28", [made_up_track("Anthem")]),
    )
    del library.playlist_items["playlist-DD Rock 2025.01.14"]
    reported: list[Reading | AskingNearMisses] = []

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
    before = every_set(archive, TODAY)
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert every_set(archive, TODAY) == before
    assert again.asked == []
    assert summary == ImportSummary(
        performed=0, planned=0, already_archived=2, unconfirmed_venue=(), duplicates=(), changed_since_import=0
    )


def test_tells_how_far_through_reading_set_playlists_it_is(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]), ("DD Rock 2025.01.14", []))
    reported: list[Reading | AskingNearMisses] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    assert [(now.number, now.total, now.name) if isinstance(now, Reading) else now for now in reported] == [
        (1, 2, "DD Rock 2025.01.07"),
        (2, 2, "DD Rock 2025.01.14"),
    ]


def test_tells_nothing_of_reading_when_there_is_nothing_new(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    reported: list[Reading | AskingNearMisses] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    assert reported == []


def test_the_archive_is_backed_up_before_each_import(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Next Week")])

    import_from_history(archive, library, DJ(), TODAY)

    assert [len(_set_dates(backup)) for backup in backups(archive)] == [0, 1]


def _set_dates(database: Path) -> list[str]:
    """The set dates a backup holds, read with plain SQLite: a backup is a database anyone can open."""
    with contextlib.closing(sqlite3.connect(database)) as connection:
        return [row[0] for row in connection.execute("SELECT set_date FROM sets")]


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

    [backup] = backups(archive)
    made = datetime.strptime(backup.name, "archive-%Y%m%dT%H%M%S%fZ.db").replace(tzinfo=UTC)
    assert before <= made <= datetime.now(UTC)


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

    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 7)]


def test_a_music_library_that_cannot_list_its_playlists_stops_the_import(archive: Archive) -> None:
    with pytest.raises(SourceError):
        import_from_history(archive, FakeMusicLibrary(error=SourceError("Spotify returned 503")), DJ(), TODAY)


def test_a_backup_that_cannot_be_made_is_a_storage_error_and_nothing_is_imported(archive: Archive) -> None:
    (archive.path.parent / "backups").write_text("a file where the backups folder goes", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        import_from_history(archive, _library(("DD Rock 2025.01.07", [made_up_track("Anthem")])), DJ(), TODAY)

    assert every_set(archive, TODAY) == []


def _spoiled_just_before_its_backup(monkeypatch: pytest.MonkeyPatch, spoil: Callable[[Path], object]) -> None:
    """The archive is spoiled once an import has started, as one that's spoiled already is refused before its backup."""
    back_up = Archive.backup

    def spoiled(self: Archive) -> Path:
        self.close()
        spoil(self.path)
        return back_up(self)

    monkeypatch.setattr(Archive, "backup", spoiled)


def test_a_backup_that_fails_part_way_leaves_nothing_in_the_backups_folder(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spoiled_just_before_its_backup(
        monkeypatch, lambda path: path.write_text("not a database any more", encoding="utf-8")
    )

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        import_from_history(archive, _library(), DJ(), TODAY)

    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    assert list(folder.iterdir()) == []


def test_a_backup_that_cannot_read_the_archive_reports_sqlites_reason(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    def replaced_with_a_folder(path: Path) -> None:
        # Something that can't be opened as a database at all, so the backup fails before it writes anything.
        path.unlink()
        path.mkdir()

    _spoiled_just_before_its_backup(monkeypatch, replaced_with_a_folder)

    with pytest.raises(StorageError) as raised:
        import_from_history(archive, _library(), DJ(), TODAY)

    # SQLite's own error, not one from cleaning up a partial copy that was never made.
    assert isinstance(raised.value.__cause__, sqlite3.Error)

    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    assert list(folder.iterdir()) == []


def test_tells_before_each_batch_of_near_misses_after_reading_every_set_playlist(archive: Archive) -> None:
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 12))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    reported: list[Reading | AskingNearMisses] = []
    dj = DJ()

    import_from_history(archive, library, dj, TODAY, progress=reported.append)

    asking = [now for now in reported if isinstance(now, AskingNearMisses)]
    assert reported[-len(asking) :] == asking
    assert len(asking) == len(dj.asked_near_misses) > 1
    assert {now.so_far.performed for now in asking} == {12}
