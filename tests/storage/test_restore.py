"""Restoring a backup: the list to choose from, putting one back, and refusing one that can't be."""

import _thread
import contextlib
import re
import shutil
import signal
import sqlite3
import threading
import time
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pytest
from support import (
    DJ,
    TODAY,
    FakeMusicLibrary,
    archive_at,
    archive_from_before_songs,
    every_set,
    made_up_track,
    set_playlist,
)

from setledger.operations import backups, import_from_history, restore
from setledger.storage import Archive, StorageError, open_archive


def _import_set(archive: Archive, name: str) -> None:
    """Import one set, which backs the archive up as it was before."""
    library = FakeMusicLibrary()
    library.add(set_playlist(name), [made_up_track("Anthem", "Artist A")])
    import_from_history(archive, library, DJ(), TODAY)


def _venues(archive: Archive) -> list[str]:
    return [found.venue for found in every_set(archive, TODAY)]


@contextlib.contextmanager
def _read_by_another_program(archive: Archive, *, for_seconds: float) -> Generator[None]:
    """Another program in the middle of reading the archive, which it finishes after the seconds.

    It always finishes, so a restore that waits for it when it shouldn't fails its test, not hangs it.
    """
    with contextlib.closing(sqlite3.connect(archive.path, check_same_thread=False)) as reading:
        reading.execute("BEGIN")
        reading.execute("SELECT * FROM sets").fetchall()
        finished = threading.Timer(for_seconds, reading.rollback)
        finished.start()
        try:
            yield
        finally:
            finished.cancel()
            finished.join()


@contextlib.contextmanager
def _ctrl_c_pressed_once_held_back() -> Generator[list[float]]:
    """Press Ctrl-C soon after a restore starts holding it back, and add when to the list.

    Pressed any sooner, on a slow machine, it could land in a callback where Python discards the KeyboardInterrupt. If
    the restore ends first, it's never pressed, as it would stop another test.
    """
    on_ctrl_c = signal.getsignal(signal.SIGINT)
    ended = threading.Event()
    pressed: list[float] = []

    def press() -> None:
        while signal.getsignal(signal.SIGINT) is on_ctrl_c:
            if ended.wait(0.01):
                return
        # Long enough for the restore to find the archive busy and be waiting.
        if not ended.wait(0.1):
            pressed.append(time.monotonic())
            _thread.interrupt_main()

    pressing = threading.Thread(target=press)
    pressing.start()
    try:
        yield pressed
    finally:
        ended.set()
        pressing.join()


def test_the_backups_are_listed_newest_first_by_when_each_was_made(archive: Archive) -> None:
    folder = archive.path.parent / "backups"
    folder.mkdir()
    # Made in this order, so neither the files' own times nor the order they're made in gives the right one.
    for name in (
        "archive-20260301T090000000000Z.db",
        "archive-20261228T210533000007Z.db",
        "archive-20251231T235959999999Z.db",
    ):
        shutil.copyfile(archive.path, folder / name)

    found = backups(archive)

    assert [backup.made for backup in found] == [
        datetime(2026, 12, 28, 21, 5, 33, 7, tzinfo=UTC),
        datetime(2026, 3, 1, 9, tzinfo=UTC),
        datetime(2025, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
    ]
    assert found[1].path == folder / "archive-20260301T090000000000Z.db"


def test_an_archive_never_backed_up_has_no_backups(archive: Archive) -> None:
    assert backups(archive) == []


def test_restoring_puts_back_what_the_backup_held_and_backs_up_the_archive_as_it_was(archive: Archive) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    _import_set(archive, "Pepsi Blues 2025.01.08")
    before_pepsi_blues, before_dd_rock = backups(archive)

    restore(archive, before_pepsi_blues)

    assert _venues(archive) == ["DD Rock"]
    as_it_was, *others = backups(archive)
    assert others == [before_pepsi_blues, before_dd_rock]

    restore(archive, as_it_was)

    assert _venues(archive) == ["DD Rock", "Pepsi Blues"]


def test_the_next_import_picks_up_the_sets_a_restore_undid(archive: Archive) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    [empty] = backups(archive)
    restore(archive, empty)
    assert _venues(archive) == []

    _import_set(archive, "DD Rock 2025.01.07")

    assert _venues(archive) == ["DD Rock"]


def test_only_complete_backups_of_this_archive_are_listed(archive: Archive) -> None:
    folder = archive.path.parent / "backups"
    folder.mkdir()
    for name in (
        "archive-20261228T210533000007Z.db.partial",
        "other-20261228T210533000007Z.db",
        "archive-copy.db",
        "20261228T210533000007Z.db",
        "notes.txt",
    ):
        (folder / name).write_text("not a backup", encoding="utf-8")
    kept = folder / "archive-20260301T090000000000Z.db"
    shutil.copyfile(archive.path, kept)

    assert [backup.path for backup in backups(archive)] == [kept]


def test_a_backups_folder_that_cannot_be_read_is_a_storage_error_naming_it(archive: Archive) -> None:
    folder = archive.path.parent / "backups"
    folder.write_text("a file where the backups folder goes", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(folder))):
        backups(archive)


def test_a_backup_from_an_older_version_is_restored_and_migrated_when_the_archive_is_next_opened(
    archive: Archive,
) -> None:
    folder = archive.path.parent / "backups"
    folder.mkdir()
    older = folder / "archive-20260301T090000000000Z.db"
    archive_from_before_songs(older)
    as_made = older.read_bytes()
    [backup] = backups(archive)

    restore(archive, backup)

    assert older.read_bytes() == as_made
    with open_archive(archive.path) as reopened:
        [found] = every_set(reopened, TODAY)
    assert (found.venue, len(found.tracks)) == ("DD Rock", 3)


def _not_a_database(backup: Path) -> None:
    backup.write_text("not a database" * 100, encoding="utf-8")


def _damaged(backup: Path) -> None:
    """Its first page is whole, so it still opens as a database."""
    whole = backup.read_bytes()
    backup.write_bytes(whole[:4096] + b"\xff" * (len(whole) - 4096))


def _breaking_its_own_rules(backup: Path) -> None:
    """Every page can be read, but a column that's never empty is."""
    with contextlib.closing(sqlite3.connect(backup)) as connection:
        connection.execute("CREATE TABLE extra (name TEXT)")
        connection.execute("INSERT INTO extra VALUES (NULL)")
        connection.execute("PRAGMA writable_schema = ON")
        connection.execute(
            "UPDATE sqlite_master SET sql = 'CREATE TABLE extra (name TEXT NOT NULL)' WHERE name = 'extra'"
        )
        connection.commit()


def _empty(backup: Path) -> None:
    """As a copy stopped part way by something else could be. SQLite reads it as a database with nothing in it."""
    backup.write_bytes(b"")


def _deleted(backup: Path) -> None:
    backup.unlink()


def _from_a_newer_setledger(backup: Path) -> None:
    with contextlib.closing(sqlite3.connect(backup)) as connection:
        connection.execute("UPDATE alembic_version SET version_num = 'from-a-newer-setledger'")
        connection.commit()


def _older_and_referring_to_something_it_does_not_hold(backup: Path) -> None:
    backup.unlink()
    archive_at(backup, "0004")
    with contextlib.closing(sqlite3.connect(backup)) as connection:
        connection.execute("INSERT INTO sets (id, venue_id, set_date) VALUES (1, 9, '2025-01-07')")
        connection.commit()


def _older_and_breaking_a_rule(backup: Path) -> None:
    backup.unlink()
    archive_at(backup, "0005")
    with contextlib.closing(sqlite3.connect(backup)) as connection:
        connection.execute("INSERT INTO songs (id) VALUES (1)")
        connection.execute("INSERT INTO recordings (song_id, title, duration_ms, local) VALUES (1, 'Anthem', -1, 0)")
        connection.commit()


def _without_its_tables(backup: Path, revision: str) -> None:
    backup.unlink()
    with contextlib.closing(sqlite3.connect(backup)) as connection:
        connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        connection.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
        connection.commit()


@pytest.mark.parametrize(
    ("spoil", "reason"),
    [
        (_not_a_database, "not a database"),
        (_damaged, "damaged|malformed"),
        (_breaking_its_own_rules, "damaged"),
        (_empty, "isn't an archive"),
        (_deleted, "No such file"),
        (_from_a_newer_setledger, "newer version"),
        (_older_and_referring_to_something_it_does_not_hold, "refers to something it doesn't hold"),
        (_older_and_breaking_a_rule, "ck_recordings_duration_ms"),
        (partial(_without_its_tables, revision="0001"), "no such table"),
        (partial(_without_its_tables, revision="0004"), "no table recordings"),
    ],
)
def test_a_backup_that_cannot_be_restored_is_refused_with_the_reason_and_the_archive_is_unchanged(
    archive: Archive, spoil: Callable[[Path], None], reason: str
) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    [backup] = backups(archive)
    spoil(backup.path)
    files = sorted(archive.path.parent.rglob("*"))

    with pytest.raises(StorageError, match=re.escape(str(backup.path))) as refusal:
        restore(archive, backup)

    assert re.search(reason, str(refusal.value))
    assert _venues(archive) == ["DD Rock"]
    # Nothing is backed up either, nor a deleted backup made again as an empty one.
    assert sorted(archive.path.parent.rglob("*")) == files


def test_a_backup_is_restored_while_another_program_has_the_archive_open(archive: Archive) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    [empty] = backups(archive)

    with open_archive(archive.path) as elsewhere:
        assert _venues(elsewhere) == ["DD Rock"]
        restore(archive, empty)

        assert _venues(elsewhere) == []


def test_a_restore_is_refused_not_left_waiting_while_another_program_goes_on_reading_the_archive(
    archive: Archive,
) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    [empty] = backups(archive)

    # Longer than a restore waits before it's refused.
    with _read_by_another_program(archive, for_seconds=10), pytest.raises(StorageError, match="in use"):
        restore(archive, empty)

    assert _venues(archive) == ["DD Rock"]


def test_an_archive_that_cannot_be_written_to_is_a_storage_error_and_is_unchanged(archive: Archive) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    [empty] = backups(archive)
    archive.path.chmod(0o400)

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        restore(archive, empty)

    assert _venues(archive) == ["DD Rock"]


def test_ctrl_c_while_a_restore_waits_for_another_program_stops_it_at_once_and_leaves_the_archive(
    archive: Archive,
) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    [empty] = backups(archive)
    on_ctrl_c = signal.getsignal(signal.SIGINT)
    waits: list[float] = []

    with _read_by_another_program(archive, for_seconds=10):
        # The shortest of three, so a pause of the machine's own doesn't count.
        for _ in range(3):
            with _ctrl_c_pressed_once_held_back() as pressed, pytest.raises(KeyboardInterrupt):
                restore(archive, empty)
            waits.append(time.monotonic() - pressed[0])

    assert min(waits) < 0.6
    assert _venues(archive) == ["DD Rock"]
    assert signal.getsignal(signal.SIGINT) is on_ctrl_c


def test_a_restore_waits_for_another_program_to_finish_reading_the_archive(archive: Archive) -> None:
    _import_set(archive, "DD Rock 2025.01.07")
    [empty] = backups(archive)

    with _read_by_another_program(archive, for_seconds=0.5):
        restore(archive, empty)

    assert _venues(archive) == []
