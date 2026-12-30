"""`setledger ungroup`: what each answer in the terminal does, and the exit codes."""

import io
import sys
from datetime import date

import pytest
from support import (
    FakeMusicLibrary,
    anthem_grouped_with_its_radio_edit,
    made_up_track,
    one_song,
    set_playlist,
)

from setledger.cli.main import main
from setledger.domain import Recording
from setledger.operations import sets
from setledger.storage import open_archive


def test_ungroup_makes_a_recording_its_own_song(monkeypatch: pytest.MonkeyPatch) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["ungroup", "2"])

    with open_archive() as archive:
        first, second = (found.tracks[0] for found in sets(archive, date.today()))
    assert isinstance(first, Recording)
    assert isinstance(second, Recording)
    assert first.song != second.song


def test_ungroup_answered_no_leaves_the_recording_in_its_song(monkeypatch: pytest.MonkeyPatch) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["ungroup", "2"])

    assert one_song()


def test_ungroup_with_no_answer_exits_with_an_error_and_leaves_the_recording_in_its_song(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit) as exit_info:
        main(["ungroup", "2"])

    assert exit_info.value.code == 1
    assert one_song()


@pytest.mark.parametrize(("argv", "code"), [(["ungroup", "7"], 1), (["ungroup", "seven"], 2), (["ungroup"], 2)])
def test_ungroup_without_a_recording_the_archive_holds_exits_with_an_error(argv: list[str], code: int) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(argv)

    assert exit_info.value.code == code


def test_ungroup_with_an_archive_that_cannot_be_opened_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    with open_archive() as archive:
        path = archive.path
    path.write_text("not a database", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main(["ungroup", "1"])

    assert exit_info.value.code == 1
    assert str(path) in capsys.readouterr().err
