"""Only one operation changes an archive at a time, whichever process starts it."""

import _thread
import contextlib
import re
import sqlite3
import threading
import time
from collections.abc import Generator
from pathlib import Path

import pytest
from support import (
    DJ,
    TODAY,
    FakeMusicLibrary,
    anthem_and_its_radio_edit,
    archive_from_before_songs,
    backups_in,
    every_set,
    import_running_in_another_process,
    local_file,
    made_up_track,
    opened_by_two_processes_at_once,
    set_playlist,
    song_recordings,
)

from setledger.music_library import Item, SourceError
from setledger.operations import (
    backups,
    import_from_history,
    link_local_file,
    recordings_of_its_song,
    restore,
    ungroup,
)
from setledger.storage import Archive, ArchiveInUse, StorageError, open_archive


def _backups(archive: Archive) -> list[Path]:
    return list((archive.path.parent / "backups").glob("*"))


def test_a_second_import_is_refused_while_one_runs_and_changes_nothing(archive: Archive) -> None:
    refused: list[ArchiveInUse] = []

    class ImportedMeanwhile(FakeMusicLibrary):
        """Another import starts while each of its playlists is read."""

        def items(self, playlist: str) -> list[Item]:
            other = FakeMusicLibrary()
            other.add(set_playlist("Pepsi Blues 2025.01.08"), [made_up_track("Blue Song", "Artist C")])
            with open_archive(archive.path) as same, pytest.raises(ArchiveInUse) as refusal:
                import_from_history(same, other, DJ(), TODAY)
            refused.append(refusal.value)
            return super().items(playlist)

    library = ImportedMeanwhile()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem", "Artist A")])

    import_from_history(archive, library, DJ(), TODAY)

    assert len(refused) == 1
    assert [found.venue for found in every_set(archive, TODAY)] == ["DD Rock"]
    assert len(_backups(archive)) == 1


def test_an_ungrouping_is_refused_while_an_import_runs_and_changes_nothing(archive: Archive) -> None:
    [grouped] = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY).grouped
    backups = len(_backups(archive))

    with archive.hold(), pytest.raises(ArchiveInUse):
        ungroup(archive, grouped.recording.id)

    assert recordings_of_its_song(archive, grouped.recording.id)[1] != []
    assert len(_backups(archive)) == backups


def test_linking_a_local_file_is_refused_while_an_import_runs_and_changes_nothing(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem", "Artist A"), local_file("my edit")])
    import_from_history(archive, library, DJ(), TODAY)
    anthem, file = song_recordings(archive)
    # An answer that linking them again would replace.
    link_local_file(archive, file.id, anthem.song)
    ungroup(archive, file.id)
    before, made = archive.path.read_bytes(), backups(archive)

    with archive.hold(), pytest.raises(ArchiveInUse):
        link_local_file(archive, file.id, anthem.song)

    assert archive.path.read_bytes() == before
    assert backups(archive) == made


def test_a_restore_is_refused_while_an_import_runs_and_changes_nothing(archive: Archive) -> None:
    import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY)
    [empty] = backups(archive)

    with archive.hold(), pytest.raises(ArchiveInUse):
        restore(archive, empty)

    assert len(every_set(archive, TODAY)) == 2
    assert backups(archive) == [empty]


def test_an_import_and_an_ungrouping_are_refused_while_a_restore_runs(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    [grouped] = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY).grouped
    [empty] = backups(archive)
    refused: list[str] = []
    back_up = Archive.backup

    def changed_meanwhile(self: Archive) -> Path:
        """Both start while the restore backs up the archive as it is."""
        with open_archive(archive.path) as same:
            with pytest.raises(ArchiveInUse):
                import_from_history(same, anthem_and_its_radio_edit(), DJ(), TODAY)
            refused.append("import")
            with pytest.raises(ArchiveInUse):
                ungroup(same, grouped.recording.id)
            refused.append("ungrouping")
        return back_up(self)

    monkeypatch.setattr(Archive, "backup", changed_meanwhile)

    restore(archive, empty)

    assert refused == ["import", "ungrouping"]
    assert every_set(archive, TODAY) == []


def test_a_second_import_is_refused_at_once_not_left_waiting(archive: Archive) -> None:
    waits: list[float] = []
    with archive.hold():
        # The shortest of three, so a pause of the machine's own doesn't count.
        for _ in range(3):
            started = time.monotonic()
            with pytest.raises(ArchiveInUse):
                import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY)
            waits.append(time.monotonic() - started)

    assert min(waits) < 0.5


def test_an_import_is_not_refused_because_another_is_only_trying_to_start(archive: Archive) -> None:
    # A start reads the lock file before it locks it, so two at the same instant would otherwise refuse each other.
    with contextlib.closing(sqlite3.connect(_lock_file(archive))) as starting:
        starting.execute("BEGIN")
        starting.execute("SELECT * FROM sqlite_master").fetchall()

        summary = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY)

    assert summary.performed == 2


def test_the_archive_can_be_changed_again_once_an_import_has_failed(archive: Archive) -> None:
    failing = FakeMusicLibrary(error=SourceError("no connection"))
    with pytest.raises(SourceError):
        import_from_history(archive, failing, DJ(), TODAY)

    [grouped] = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY).grouped

    assert ungroup(archive, grouped.recording.id).was_grouped


@contextlib.contextmanager
def _held(database: Path) -> Generator[sqlite3.Connection]:
    """Something else is changing the archive, which may be at an older version, until the connection is closed."""
    lock = database.with_name(f"{database.name}.lock")
    # Any thread may close it, so a timer can.
    with contextlib.closing(sqlite3.connect(lock, check_same_thread=False)) as holding:
        holding.execute("BEGIN IMMEDIATE")
        yield holding


def test_opening_an_archive_that_needs_migrating_is_refused_while_something_else_changes_it(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)
    before = database.read_bytes()

    with _held(database), pytest.raises(ArchiveInUse):
        open_archive(database)

    assert database.read_bytes() == before
    assert backups_in(tmp_path) == []


def test_an_up_to_date_archive_is_opened_at_once_while_something_else_changes_it(new_archive: Path) -> None:
    with _held(new_archive), open_archive(new_archive) as archive:
        assert every_set(archive, TODAY) == []


def test_opening_an_archive_that_needs_migrating_waits_for_a_change_about_to_finish(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)

    with _held(database) as holding:
        finished = threading.Timer(0.5, holding.close)
        finished.start()
        try:
            with open_archive(database) as archive:
                assert len(every_set(archive, TODAY)) == 1
        finally:
            finished.join()


def test_ctrl_c_while_opening_an_archive_waits_for_something_else_stops_it_at_once(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)
    waits: list[float] = []

    with _held(database):
        # The shortest of three, so a pause of the machine's own doesn't count.
        for _ in range(3):
            started = time.monotonic()
            threading.Timer(0.3, _thread.interrupt_main).start()
            with pytest.raises(KeyboardInterrupt):
                open_archive(database)
            waits.append(time.monotonic() - started)

    assert min(waits) < 0.9


def test_two_processes_opening_a_new_archive_at_once_both_succeed(tmp_path: Path) -> None:
    assert opened_by_two_processes_at_once(tmp_path / "archive.db") == ["0 sets", "0 sets"]

    assert backups_in(tmp_path) == []


def test_two_processes_opening_an_archive_that_needs_migrating_at_once_both_succeed_and_back_it_up_once(
    tmp_path: Path,
) -> None:
    archive_from_before_songs(tmp_path / "archive.db")

    assert opened_by_two_processes_at_once(tmp_path / "archive.db") == ["1 sets", "1 sets"]

    assert len(backups_in(tmp_path)) == 1


def test_an_ungrouping_is_refused_and_changes_nothing_once_the_archive_is_at_another_version(archive: Archive) -> None:
    [grouped] = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY).grouped
    # As when a newer SetLedger opened the archive while the DJ was deciding.
    with contextlib.closing(sqlite3.connect(archive.path)) as connection:
        connection.execute("UPDATE alembic_version SET version_num = 'from-a-newer-setledger'")
        connection.commit()
    before, made = archive.path.read_bytes(), backups(archive)

    with pytest.raises(StorageError, match="another version"):
        ungroup(archive, grouped.recording.id)

    assert archive.path.read_bytes() == before
    assert backups(archive) == made


def test_an_archive_that_cannot_be_read_once_it_is_held_is_a_storage_error_naming_it(archive: Archive) -> None:
    archive.close()
    archive.path.write_text("not a database any more", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY)


def _lock_file(archive: Archive) -> Path:
    """The file beside the archive that an operation changing it locks, made by an import."""
    import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY)
    return archive.path.with_name(f"{archive.path.name}.lock")


def test_an_import_that_cannot_lock_the_archive_is_a_storage_error_naming_the_lock_file(archive: Archive) -> None:
    lock = _lock_file(archive)
    lock.write_text("not a lock file" * 100, encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(lock))) as refusal:
        import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY)

    assert not isinstance(refusal.value, ArchiveInUse)
    assert every_set(archive, TODAY) == []


def test_an_import_that_cannot_write_to_the_lock_file_is_refused_as_it_could_not_keep_others_out(
    archive: Archive,
) -> None:
    lock = _lock_file(archive)
    # As when root made it, in a run with sudo.
    lock.chmod(0o400)

    with pytest.raises(StorageError, match=re.escape(str(lock))):
        import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY)

    assert every_set(archive, TODAY) == []


def test_an_import_in_another_process_keeps_out_an_import_and_an_ungrouping_until_it_is_killed(
    archive: Archive,
) -> None:
    [grouped] = import_from_history(archive, anthem_and_its_radio_edit(), DJ(), TODAY).grouped
    later = FakeMusicLibrary()
    later.add(set_playlist("Pepsi Blues 2025.03.01"), [made_up_track("Blue Song", "Artist C")])

    with import_running_in_another_process(archive.path) as running:
        backups = len(_backups(archive))
        with pytest.raises(ArchiveInUse):
            import_from_history(archive, later, DJ(), TODAY)
        with pytest.raises(ArchiveInUse):
            ungroup(archive, grouped.recording.id)
        assert "Pepsi Blues" not in {found.venue for found in every_set(archive, TODAY)}
        assert recordings_of_its_song(archive, grouped.recording.id)[1] != []
        assert len(_backups(archive)) == backups

        running.kill()
        # Until its output closes, not only until it ends: on Windows, a virtual environment's Python is a launcher, and
        # the process it started, which runs the import, can end just after it.
        running.communicate()

        assert import_from_history(archive, later, DJ(), TODAY).performed == 1
        assert ungroup(archive, grouped.recording.id).was_grouped
