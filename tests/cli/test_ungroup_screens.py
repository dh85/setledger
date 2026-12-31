"""The exact wording of `setledger ungroup`: its question, answers, help and errors."""

import dataclasses
import io
import sys

import pytest
from support import (
    FakeMusicLibrary,
    archive_from_before_songs,
    made_up_track,
    set_playlist,
    songs_library,
)

from setledger.cli.main import main
from setledger.music_library import Artist
from setledger.operations import backups, restore
from setledger.storage import open_archive


def test_ungroup_says_the_recording_is_its_own_song(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=songs_library())
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["ungroup", "2"])

    assert capsys.readouterr().out == (
        '"Artist A — Anthem - Radio Edit" is grouped with:\n'
        '  "Artist A — Anthem"\n'
        "Make it its own song? It won't be grouped with that song again. The archive is backed up first. [y/n] "
        '"Artist A — Anthem - Radio Edit" is its own song now, and won\'t be grouped with that song again.\n'
    )


def test_ungroup_answered_no_leaves_the_grouping(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=songs_library())
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["ungroup", "2"])

    assert capsys.readouterr().out.endswith('[y/n] "Artist A — Anthem - Radio Edit" is still grouped.\n')


def test_error_message_for_ungroup_with_no_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=songs_library())
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit):
        main(["ungroup", "2"])

    assert capsys.readouterr().err == "setledger ungroup: error: no answer, so nothing changed\n"


def test_error_message_for_ungroup_when_an_older_backup_is_restored_while_it_waits_for_an_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=songs_library())
    capsys.readouterr()

    class RestoredMeanwhile(io.StringIO):
        def readline(self, size: int | None = -1) -> str:
            with open_archive() as archive:
                archive_from_before_songs(archive.path.parent / "backups" / "archive-20260301T090000000000Z.db")
                restore(archive, backups(archive)[-1])
            return super().readline(-1 if size is None else size)

    monkeypatch.setattr(sys, "stdin", RestoredMeanwhile("y\n"))

    with pytest.raises(SystemExit):
        main(["ungroup", "2"])

    assert capsys.readouterr().err == (
        "setledger ungroup: error: the archive was changed to another version of SetLedger's while this was waiting, "
        "so nothing was changed: run it again\n"
    )


def test_error_message_for_ungrouping_a_recording_the_archive_does_not_hold(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["ungroup", "7"])

    assert capsys.readouterr().err == "setledger ungroup: error: the archive holds no recording 7\n"


def test_ungroup_help_says_where_to_find_a_recordings_number(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit):
        main(["ungroup", "-h"])

    assert capsys.readouterr().out == (
        "usage: setledger ungroup [-h] recording\n"
        "\n"
        "positional arguments:\n"
        "  recording   the recording's number, as the import's summary gives it\n"
        "\n"
        "options:\n"
        "  -h, --help  show this help message and exit\n"
    )


def test_ungroup_names_a_recording_whose_artists_have_no_names_by_its_title(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unnamed = (Artist(None, "artist-unnamed"),)
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [dataclasses.replace(made_up_track("Anthem"), artists=unnamed)])
    library.add(
        set_playlist("DD Rock 2020.01.14"),
        [dataclasses.replace(made_up_track("Anthem - Radio Edit"), artists=unnamed)],
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["ungroup", "2"])

    assert capsys.readouterr().out.startswith('"Anthem - Radio Edit" is grouped with:\n  "Anthem"\n')


def test_ungroup_says_a_recording_that_is_its_own_song_already_is(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=songs_library())
    capsys.readouterr()

    main(["ungroup", "4"])

    assert capsys.readouterr().out == '"Artist A — Ballad" is its own song already.\n'


def test_error_message_for_ungroup_stopped_with_ctrl_c(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))
    main(["import"], library=songs_library())
    capsys.readouterr()

    def stopped(_prompt: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", stopped)

    with pytest.raises(SystemExit) as exit_info:
        main(["ungroup", "2"])

    assert exit_info.value.code == 130
    assert capsys.readouterr().err == "setledger ungroup: error: stopped, so nothing changed\n"
