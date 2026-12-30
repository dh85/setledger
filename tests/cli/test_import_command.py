"""`setledger import`: what each answer in the terminal does, and the exit codes."""

import io
import sys
from datetime import date

import platformdirs
import pytest
from support import (
    FakeMusicLibrary,
    Interrupted,
    anthem_grouped_with_its_radio_edit,
    every_set,
    made_up_track,
    one_song,
    set_playlist,
)

from setledger.cli.main import main
from setledger.domain import Status
from setledger.music_library import SourceError
from setledger.operations import corrected_names
from setledger.storage import open_archive


def _set_library() -> FakeMusicLibrary:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("Pepsi Blues 2099.01.08"), [made_up_track("Planned Song", "Artist B")])
    return library


def test_import_asks_about_each_new_venue_name_in_the_terminal_and_stores_the_confirmed_sets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\nlater\n"))

    main(["import"], library=_set_library())

    printed = capsys.readouterr().out
    assert printed.index("DD Rock") < printed.index("Pepsi Blues")
    with open_archive() as archive:
        assert [(found.venue, found.status) for found in every_set(archive, date.today())] == [
            ("DD Rock", Status.PERFORMED)
        ]


def test_import_asks_again_until_the_answer_is_yes_or_no(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("maybe\n\nYES\nno\nlater\n"))

    main(["import"], library=_set_library())

    assert capsys.readouterr().out.count('Is "Pepsi Blues" a standard venue name?') == 1
    with open_archive() as archive:
        assert [found.venue for found in every_set(archive, date.today())] == ["DD Rock"]


def test_import_with_no_answer_stores_nothing_and_exits_with_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 1
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert every_set(archive, date.today()) == []


def test_import_again_asks_nothing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    library = _set_library()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))
    main(["import"], library=library)
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    main(["import"], library=library)

    assert "?" not in capsys.readouterr().out


def test_import_resolves_an_odd_name_as_a_set_from_the_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020 Xmas"), [made_up_track("Anthem")])
    # The odd name is a set, at a venue given with spaces to spare, on a date first given wrongly, with a theme first
    # given with a bracket. Then the set's name, the venue and the theme are confirmed.
    answers = ["maybe", "Yes", "", "  DD Rock ", "24.12.2020", "2020.02.30", "2020.12.24", "(Xmas", "Xmas)", "Xmas"]
    answers += ["y", "y", "y"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    capsys.readouterr()
    with open_archive() as archive:
        assert [(found.venue, found.set_date, found.theme) for found in every_set(archive, date.today())] == [
            ("DD Rock", date(2020, 12, 24), "Xmas")
        ]
        assert [(found.name, found.corrected) for found in corrected_names(archive)] == [
            ("DD Rock 24.12.2020 Xmas", "DD Rock 2020.12.24 (Xmas)")
        ]


@pytest.mark.parametrize(("answer", "asked_again"), [("n", False), ("No", False), ("later", True), ("l", True)])
def test_import_marks_an_odd_name_as_not_a_set_or_leaves_it_for_later_from_the_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], answer: str, asked_again: bool
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("Best of 2020.01-2020.06"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{answer}\n"))
    main(["import"], library=library)
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("later\n"))

    main(["import"], library=library)

    assert ("Best of 2020.01-2020.06" in capsys.readouterr().out) == asked_again


def test_import_asks_for_an_odd_names_details_again_when_the_dj_does_not_confirm_them(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020"), [made_up_track("Anthem")])
    answers = ["y", "DD Rock", "2020.12.25", "", "n", "y", "DD Rock", "2020.12.24", "", "y", "y"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    capsys.readouterr()
    with open_archive() as archive:
        assert [found.set_date for found in every_set(archive, date.today())] == [date(2020, 12, 24)]


def test_import_lets_the_dj_leave_an_odd_name_for_later_after_starting_to_correct_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020"), [made_up_track("Anthem")])
    answers = ["y", "DD Rock", "2020.12.25", "", "n", "later"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    assert '"DD Rock 24.12.2020"' in capsys.readouterr().out.rsplit("Imported", 1)[1]
    with open_archive() as archive:
        assert every_set(archive, date.today()) == []


def test_import_with_no_answer_to_an_odd_name_stores_nothing_and_exits_with_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nDD Rock\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == 1
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert every_set(archive, date.today()) == []


def test_import_that_cannot_read_the_music_library_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=FakeMusicLibrary(error=SourceError("Spotify returned 503: Service Unavailable")))

    assert exit_info.value.code == 1
    assert "Spotify returned 503" in capsys.readouterr().err


def test_import_with_an_archive_it_cannot_open_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    archive = platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"
    archive.write_text("not a database", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 1
    assert str(archive) in capsys.readouterr().err


def test_import_stopped_at_a_prompt_stores_nothing_and_exits_as_interrupted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", Interrupted())

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 130
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert every_set(archive, date.today()) == []


def test_import_stopped_while_reading_playlists_keeps_what_was_imported_and_exits_as_interrupted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = _set_library()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))
    main(["import"], library=library)
    library.error = KeyboardInterrupt()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == 130
    assert capsys.readouterr().err.startswith("setledger import: error:")
    with open_archive() as archive:
        assert len(every_set(archive, date.today())) == 2


def test_import_with_a_data_folder_it_cannot_make_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    folder = platformdirs.user_data_path("setledger")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("a file where the data folder goes", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=_set_library())

    assert exit_info.value.code == 1
    assert str(folder) in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "status"),
    [(SourceError("could not reach Spotify"), 1), (KeyboardInterrupt(), 130)],
    ids=["error", "ctrl-c"],
)
def test_import_stopped_between_set_playlists_keeps_the_sets_before_it_and_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, status: int
) -> None:
    library = _set_library()
    library.reading_errors[library.listed[-1].id] = error
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == status
    with open_archive() as archive:
        assert len(every_set(archive, date.today())) == len(library.playlists()) - 1


def test_import_with_no_answer_to_a_near_miss_exits_with_an_error_and_keeps_the_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem", "Artist A")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem - Demo", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == 1
    with open_archive() as archive:
        assert len(every_set(archive, date.today())) == 2


@pytest.mark.parametrize(("argv", "answers"), [(["import"], ""), (["ungroup", "2"], "y\n"), (["restore"], "1\ny\n")])
def test_a_command_that_changes_the_archive_exits_with_an_error_while_an_import_runs(
    argv: list[str], answers: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    anthem_grouped_with_its_radio_edit(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(answers))

    with open_archive() as archive, archive.hold(), pytest.raises(SystemExit) as exit_info:
        main(argv, library=FakeMusicLibrary())

    assert exit_info.value.code == 1
    assert one_song()
