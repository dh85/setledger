"""`setledger restore`: what each answer in the terminal does, and the exit codes."""

import _thread
import io
import signal
import sqlite3
import sys
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from support import (
    FakeMusicLibrary,
    Interrupted,
    anthem_grouped_with_its_radio_edit,
    every_set,
)

from setledger.cli.main import main
from setledger.operations import backups
from setledger.storage import open_archive


def _sets_and_backups() -> tuple[int, int]:
    with open_archive() as archive:
        return len(every_set(archive, date.today())), len(backups(archive))


def test_restore_puts_back_the_backup_the_dj_chooses(monkeypatch: pytest.MonkeyPatch) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    main(["import"], library=FakeMusicLibrary())
    # The second backup is the older, made before the first import stored anything.
    monkeypatch.setattr(sys, "stdin", io.StringIO("2\ny\n"))

    main(["restore"])

    assert _sets_and_backups() == (0, 3)


def test_restore_answered_no_leaves_the_archive_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\nn\n"))

    main(["restore"])

    assert _sets_and_backups() == (2, 1)


@pytest.mark.parametrize("answers", ["", "1\n"])
def test_restore_with_no_answer_exits_with_an_error_and_leaves_the_archive_as_it_is(
    answers: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(answers))

    with pytest.raises(SystemExit) as exit_info:
        main(["restore"])

    assert exit_info.value.code == 1
    assert _sets_and_backups() == (2, 1)


def test_restore_stopped_once_the_backup_is_put_back_reports_it_as_restored(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    on_ctrl_c = signal.getsignal(signal.SIGINT)
    connect = sqlite3.connect
    pressed: list[Path] = []

    class StoppedWhileCopying(sqlite3.Connection):
        """The DJ presses Ctrl-C during a copy, which Python only notices once SQLite has finished it."""

        def backup(self, target: sqlite3.Connection, **options: Any) -> None:
            super().backup(target, **options)
            [(_, _, copied_to)] = target.execute("PRAGMA database_list").fetchall()
            if Path(copied_to).name == "archive.db":
                pressed.append(Path(copied_to))
                _thread.interrupt_main()

    monkeypatch.setattr(sqlite3, "connect", partial(connect, factory=StoppedWhileCopying))
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\ny\n"))

    main(["restore"])

    assert len(pressed) == 1
    assert "Restored" in capsys.readouterr().out
    assert _sets_and_backups() == (0, 2)
    assert signal.getsignal(signal.SIGINT) is on_ctrl_c


@pytest.mark.parametrize("answers", ["", "1\n"])
def test_restore_stopped_at_a_prompt_leaves_the_archive_as_it_is_and_exits_as_interrupted(
    answers: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", Interrupted(answers))

    with pytest.raises(SystemExit) as exit_info:
        main(["restore"])

    assert exit_info.value.code == 130
    assert _sets_and_backups() == (2, 1)


def test_restore_of_a_backup_that_cannot_be_restored_exits_with_an_error_naming_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    with open_archive() as archive:
        [backup] = backups(archive)
    backup.path.write_text("not a database", encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\ny\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["restore"])

    assert exit_info.value.code == 1
    assert str(backup.path) in capsys.readouterr().err
    assert _sets_and_backups() == (2, 1)
