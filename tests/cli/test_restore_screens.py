"""The exact wording of `setledger restore`: its questions, answers and errors."""

import io
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from support import (
    FakeMusicLibrary,
    Interrupted,
    songs_library,
)

from setledger.cli.main import main
from setledger.operations import (
    backups,
    restore,
)
from setledger.storage import StorageError, open_archive


def _two_backups(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """An archive imported into twice, and when each of its backups was made, newest first, on the DJ's own clock."""
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=songs_library())
    main(["import"], library=FakeMusicLibrary())
    capsys.readouterr()
    with open_archive() as archive:
        folder = archive.path.parent / "backups"
        newest, oldest = backups(archive)
    newest.path.rename(folder / "archive-20260702T200533000000Z.db")
    oldest.path.rename(folder / "archive-20260105T090000000000Z.db")
    newest_made = datetime(2026, 7, 2, 20, 5, 33, tzinfo=UTC).astimezone()
    oldest_made = datetime(2026, 1, 5, 9, 0, 0, tzinfo=UTC).astimezone()
    return f"{newest_made:%Y.%m.%d %H:%M:%S}", f"{oldest_made:%Y.%m.%d %H:%M:%S}"


def test_restore_lists_the_backups_and_says_what_it_put_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    newest, oldest = _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO("3\n2\ny\n"))

    main(["restore"])

    assert capsys.readouterr().out == (
        "Backups of the archive, by when each was made:\n"
        f"  1. {newest} (archive-20260702T200533000000Z.db)\n"
        f"  2. {oldest} (archive-20260105T090000000000Z.db)\n"
        "Which one do you want to restore? Its number: "
        "Which one do you want to restore? Its number: "
        f"Restore the backup made at {oldest}? Everything since then is undone. "
        "The archive is backed up first. [y/n] "
        f"Restored the backup made at {oldest}. The archive as it was before is now the newest backup. "
        "The next import picks up any later sets again.\n"
    )


def test_restore_answered_no_leaves_the_archive(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\nn\n"))

    main(["restore"])

    assert capsys.readouterr().out.endswith("[y/n] Nothing was restored, so the archive is unchanged.\n")


def test_restore_with_no_backups_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    main(["restore"])

    assert capsys.readouterr().out == "The archive has no backups to restore.\n"


def test_error_message_for_restore_with_no_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit):
        main(["restore"])

    assert capsys.readouterr().err == "setledger restore: error: no answer, so nothing changed\n"


def test_error_message_for_restore_stopped_with_ctrl_c(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_backups(monkeypatch, capsys)
    monkeypatch.setattr(sys, "stdin", Interrupted())

    with pytest.raises(SystemExit):
        main(["restore"])

    assert capsys.readouterr().err == "setledger restore: error: stopped, so nothing changed\n"


def test_reasons_a_backup_cannot_be_restored(new_archive: Path) -> None:
    folder = new_archive.parent / "backups"
    folder.mkdir()
    backup = folder / "archive-20260105T090000000000Z.db"
    with open_archive(new_archive) as archive:
        backup.write_bytes(b"")
        with pytest.raises(StorageError) as empty:
            restore(archive, backups(archive)[0])
        backup.write_text("not a database", encoding="utf-8")
        with pytest.raises(StorageError) as not_a_database:
            restore(archive, backups(archive)[0])

    assert [str(refused.value) for refused in (empty, not_a_database)] == [
        f"the backup {backup} isn't an archive",
        f"could not read the backup {backup}: file is not a database",
    ]
