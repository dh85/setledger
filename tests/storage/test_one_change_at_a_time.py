"""Only one operation changes an archive at a time, whichever process starts it."""

import contextlib
import re
import sqlite3
import time
from pathlib import Path

import pytest
from support import (
    DJ,
    TODAY,
    FakeMusicLibrary,
    anthem_and_its_radio_edit,
    every_set,
    import_running_in_another_process,
    local_file,
    made_up_track,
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
