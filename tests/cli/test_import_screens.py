"""The exact wording of `setledger import`: its questions, progress, summary and errors."""

import contextlib
import dataclasses
import io
import sqlite3
import sys

import platformdirs
import pytest
from support import (
    FakeMusicLibrary,
    Interrupted,
    made_up_track,
    set_playlist,
    songs_library,
)

from setledger.cli.main import main
from setledger.music_library import (
    Artist,
    Episode,
    MusicVideo,
    SourceError,
    UnavailableItem,
    UnreadableListing,
    UnreadablePlaylist,
)
from setledger.storage import open_archive


def test_import_prompts_for_each_new_venue_name_and_prints_a_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("Double D Rock 2019.01.08"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 2099.01.08"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\nmaybe\ny\nl\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        'Is "Double D Rock" a standard venue name? [y/n] '
        'Is "Pepsi Blues" a standard venue name? [y/n] '
        'Is "Pepsi Blues" a standard venue name? [y/n] '
        'Is "Double D Rock" another spelling of one of these venues?\n'
        "  1. DD Rock\n"
        "  2. Pepsi Blues\n"
        "Its number, or later: "
        "Imported 2 performed sets and 1 planned set.\n"
        "Left out 1 set playlist at a venue name you didn't confirm:\n"
        '  "Double D Rock 2019.01.08"\n'
    )


def test_import_prompts_for_a_venue_spelling_until_it_has_a_venues_number_and_prints_the_corrected_names(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("Double D Rock 2019.01.08"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n0\n2\nDD Rock\n1\n"))

    main(["import"], library=library)

    spelling = 'Is "Double D Rock" another spelling of one of these venues?\n  1. DD Rock\nIts number, or later: '
    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        'Is "Double D Rock" a standard venue name? [y/n] '
        f"{spelling}"
        "Its number, or later: "
        "Its number, or later: "
        "Its number, or later: "
        "Imported 2 performed sets and 0 planned sets.\n"
        "Imported 1 set playlist under a corrected name, to be renamed in Spotify once SetLedger can change playlists:\n"
        '  "Double D Rock 2019.01.08" as "DD Rock 2019.01.08"\n'
    )


def test_import_prompts_for_a_theme_spelling_and_prints_the_corrected_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2019.12.24 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\n"))
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.12.24 (Xmass)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\nXmas\n1\n"))
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "Xmass" a theme? [y/n] '
        'Is "Xmass" another spelling of one of these themes?\n'
        "  1. Xmas\n"
        "Its number, or later: "
        "Its number, or later: "
        "Imported 1 performed set and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Imported 1 set playlist under a corrected name, to be renamed in Spotify once SetLedger can change playlists:\n"
        '  "DD Rock 2020.12.24 (Xmass)" as "DD Rock 2020.12.24 (Xmas)"\n'
    )


def test_import_prompts_for_a_duplicate_set_and_names_the_playlists_not_chosen(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas Eve)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n4\n2\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "These set playlists all name the set at DD Rock on 2020.01.07. Which is the set?\n"
        '  1. "DD Rock 2020.01.07"\n'
        '  2. "DD Rock 2020.01.07 (Xmas Eve)"\n'
        '  3. "DD Rock 2020.01.07 (Xmas)"\n'
        "Its number, or later: "
        "Its number, or later: "
        'Is "Xmas Eve" a theme? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 2 set playlists you didn't choose for their set: rename or delete them in Spotify.\n"
        '  "DD Rock 2020.01.07"\n'
        '  "DD Rock 2020.01.07 (Xmas)"\n'
    )


def test_import_tells_apart_playlists_with_one_name_for_a_duplicate_set_by_their_spotify_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 0999.01.07"), [made_up_track("Anthem")])
    library.add(dataclasses.replace(set_playlist("DD Rock 0999.01.07"), id="the-copy"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 0999.01.07 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nlater\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.startswith(
        'Is "DD Rock" a standard venue name? [y/n] '
        "These set playlists all name the set at DD Rock on 0999.01.07. Which is the set?\n"
        '  1. "DD Rock 0999.01.07" (Spotify ID playlist-DD Rock 0999.01.07)\n'
        '  2. "DD Rock 0999.01.07" (Spotify ID the-copy)\n'
        '  3. "DD Rock 0999.01.07 (Xmas)"\n'
        "Its number, or later: "
    )


def test_import_summary_names_one_set_playlist_not_chosen_for_its_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n1\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Left out 1 set playlist you didn't choose for its set: rename or delete it in Spotify.\n"
        '  "DD Rock 2020.01.07 (Xmas)"\n'
    )


def test_import_prompts_for_an_odd_name_and_a_new_theme_and_prints_what_it_skipped_and_corrected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 24.12.2020 Xmas"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.10.31 (Halloweeen)"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 1.2.2020"), [made_up_track("Anthem")])
    library.add(set_playlist("Best of 2020.01-2020.06"), [made_up_track("Anthem")])
    library.add(set_playlist("Gym Mix"), [made_up_track("Anthem")])
    library.add(set_playlist("Party Mix"), [made_up_track("Anthem")])
    library.add(set_playlist("Their Mix", owned=False), [made_up_track("Anthem")])
    answers = ["n", "y", "DD Rock", "24.12.2020", "2020.12.24", "(Xmas)", "Xmas", "y", "later", "y", "n", "y", "later"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{answer}\n" for answer in answers)))

    main(["import"], library=library)

    odd = "looks like a set playlist's, but doesn't fit \"<venue> <YYYY.MM.DD> (<theme>)\". Is it a set? [y/n/later] "
    assert capsys.readouterr().out == (
        f'"Best of 2020.01-2020.06" {odd}'
        f'"DD Rock 24.12.2020 Xmas" {odd}'
        "  Venue: "
        "  Set date (YYYY.MM.DD): "
        '  "24.12.2020" isn\'t a date written YYYY.MM.DD.\n'
        "  Set date (YYYY.MM.DD): "
        "  Theme (leave empty for none): "
        "  A theme can't hold brackets.\n"
        "  Theme (leave empty for none): "
        '  Import it as "DD Rock 2020.12.24 (Xmas)"? [y/n] '
        f'"Pepsi Blues 1.2.2020" {odd}'
        'Is "DD Rock" a standard venue name? [y/n] '
        'Is "Halloweeen" a theme? [y/n] '
        'Is "Xmas" a theme? [y/n] '
        'Is "Halloweeen" another spelling of one of these themes?\n'
        "  1. Xmas\n"
        "Its number, or later: "
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 1 set playlist with a theme you didn't confirm:\n"
        '  "DD Rock 2020.10.31 (Halloweeen)"\n'
        "Left out 1 playlist with an odd name, to resolve at the next import:\n"
        '  "Pepsi Blues 1.2.2020"\n'
        "Imported 1 set playlist under a corrected name, to be renamed in Spotify once SetLedger can change playlists:\n"
        '  "DD Rock 24.12.2020 Xmas" as "DD Rock 2020.12.24 (Xmas)"\n'
        "Skipped 2 playlists with no date, 1 you marked as not a set and 1 you don't own.\n"
    )


def test_import_summary_counts_one_kind_of_skipped_playlist_on_its_own(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("Their Mix", owned=False), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    main(["import"], library=library)

    assert (
        capsys.readouterr().out == "Imported 0 performed sets and 0 planned sets.\nSkipped 1 playlist you don't own.\n"
    )


def test_import_summary_counts_sets_already_archived_and_duplicates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14 (Xmas)"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("later\n"))
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Its number, or later: "
        "Imported 0 performed sets and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Left out 2 set playlists naming the same set as another, for you to choose between at the next import:\n"
        '  "DD Rock 2020.01.14"\n'
        '  "DD Rock 2020.01.14 (Xmas)"\n'
    )


def test_import_summary_names_a_set_playlist_for_a_set_already_archived_from_another(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.01.07 (Xmas)"), [made_up_track("Anthem")])
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 0 performed sets and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Left out 1 set playlist naming a set already archived from another playlist: rename or delete it in Spotify.\n"
        '  "DD Rock 2020.01.07 (Xmas)"\n'
    )


def test_import_shows_its_progress_as_it_reads_each_set_playlist(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().err == (
        'Reading set playlist 1 of 2: "DD Rock 2020.01.07"\nReading set playlist 2 of 2: "DD Rock 2020.01.14"\n'
    )


def test_error_message_for_an_import_that_fails_part_way(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.reading_error = SourceError("could not reach Spotify: connection refused")
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == (
        'Reading set playlist 1 of 1: "DD Rock 2020.01.07"\n'
        "setledger import: error: could not reach Spotify: connection refused\n"
        'Stopped at set playlist 1 of 1, "DD Rock 2020.01.07": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


def test_a_venue_name_is_prompted_for_without_its_control_characters_and_with_its_spaces(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    # A tab and a terminal escape that would clear the screen.
    library.add(set_playlist("DD\tRock  \x1b[2J 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.startswith('Is "DD Rock   [2J" a standard venue name? [y/n] Imported')


def test_error_message_for_an_import_with_no_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == "setledger import: error: no answer, so nothing was imported\n"


def test_error_message_for_an_import_that_cannot_read_the_music_library(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary(error=SourceError("Spotify returned 503: Service Unavailable")))

    assert capsys.readouterr().err == "setledger import: error: Spotify returned 503: Service Unavailable\n"


def test_error_message_for_an_archive_that_cannot_be_opened(capsys: pytest.CaptureFixture[str]) -> None:
    archive = platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"
    archive.write_text("not a database", encoding="utf-8")

    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        f"setledger import: error: could not open the archive {archive}: file is not a database\n"
    )


def test_error_message_for_an_archive_from_a_newer_setledger(capsys: pytest.CaptureFixture[str]) -> None:
    archive = platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"
    with contextlib.closing(sqlite3.connect(archive)) as connection:
        connection.execute("CREATE TABLE alembic_version (version_num TEXT)")
        connection.execute("INSERT INTO alembic_version VALUES ('from-a-newer-setledger')")
        connection.commit()

    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        f"setledger import: error: the archive {archive} is from a newer version of SetLedger: update SetLedger\n"
    )


def test_import_summary_counts_archived_set_playlists_changed_since_their_import(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    main(["import"], library=library)
    library.listed[0] = dataclasses.replace(library.listed[0], change_marker="changed on the night")
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 0 performed sets and 0 planned sets.\n"
        "1 set playlist already in the archive.\n"
        "Changed since their import: 1 set playlist in the archive, kept as imported until syncing picks the changes up.\n"
    )


def test_error_message_for_an_import_stopped_while_reading_playlists(capsys: pytest.CaptureFixture[str]) -> None:
    library = FakeMusicLibrary(error=KeyboardInterrupt())

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == (
        "setledger import: error: stopped before the import finished: any sets already imported are kept\n"
    )


def test_error_message_for_a_data_folder_that_cannot_be_made(capsys: pytest.CaptureFixture[str]) -> None:
    folder = platformdirs.user_data_path("setledger")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("a file where the data folder goes", encoding="utf-8")
    # The operating system's own words for it, which differ between Windows and the rest.
    with pytest.raises(FileExistsError) as refused:
        folder.mkdir(exist_ok=True)

    with pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        f"setledger import: error: could not make the archive's folder {folder}: {refused.value.strerror}\n"
    )


def test_error_message_for_an_import_stopped_at_a_prompt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", Interrupted())

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    assert capsys.readouterr().err == (
        "setledger import: error: stopped before the import finished: any sets already imported are kept\n"
    )


def test_import_summary_names_each_set_playlist_that_could_not_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [])
    del library.playlist_items["playlist-DD Rock 2020.01.14"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 1 set playlist that couldn't be read, to try again next time:\n"
        '  "DD Rock 2020.01.14": no playlist playlist-DD Rock 2020.01.14\n'
    )


def test_import_summary_shows_why_a_set_playlist_could_not_be_read_on_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.reading_error = UnreadablePlaylist("Spotify said:\nnot here")
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith('  "DD Rock 2020.01.07": Spotify said: not here\n')


def test_the_dj_is_asked_whether_they_can_replace_a_set_playlists_unavailable_items(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2020.01.07"),
        [made_up_track("Intro"), UnavailableItem(), made_up_track("Song"), UnavailableItem()],
    )
    library.add(set_playlist("DD Rock 2020.01.14"), [UnavailableItem()])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        '"DD Rock 2020.01.07": items 2 and 4 aren\'t available on Spotify. '
        "Will you replace them before the next import? [y/n] "
        '"DD Rock 2020.01.14": item 1 isn\'t available on Spotify. '
        "Will you replace it before the next import? [y/n] "
        "Imported 1 performed set and 0 planned sets.\n"
        "Imported 1 set playlist with unknown tracks for items not available on Spotify:\n"
        '  "DD Rock 2020.01.07"\n'
        "Left out 1 set playlist for you to replace its unavailable items, to import next time:\n"
        '  "DD Rock 2020.01.14"\n'
    )


def test_the_dj_is_asked_whether_each_episode_in_a_set_playlist_is_part_of_the_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2020.01.07"),
        [made_up_track("Intro"), Episode("A podcast episode"), Episode(None)],
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        '"DD Rock 2020.01.07": item 2 is the episode "A podcast episode". '
        "Is it part of the set? [y/n] "
        '"DD Rock 2020.01.07": item 3 is an episode with no title. '
        "Is it part of the set? [y/n] "
        "Imported 1 performed set and 0 planned sets.\n"
        "Imported 1 set playlist without the items you said were mistakes, to take out in Spotify too:\n"
        '  "DD Rock 2020.01.07"\n'
    )


def test_the_dj_is_asked_whether_a_song_a_performed_set_holds_twice_was_played_each_time(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    anthem = made_up_track("Anthem", "Artist A", "Artist B")
    ballad = made_up_track("Ballad")
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [anthem, ballad, anthem, ballad, anthem])
    library.add(set_playlist("DD Rock 2020.01.14"), [anthem, anthem])
    # Not every position can be a mistake, nor one the song isn't at, nor nothing, so those are asked again.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n1 3 5\n2\n\nfive\n3, 5\ny\nlater\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        '"DD Rock 2020.01.07" holds "Artist A, Artist B — Anthem" at items 1, 3 and 5. '
        "Was it played each time? [y/n/later] "
        "  Which weren't played? Their numbers: "
        "  Keep at least one of items 1, 3 and 5.\n"
        "  Which weren't played? Their numbers: "
        "  Only items 1, 3 and 5 hold it.\n"
        "  Which weren't played? Their numbers: "
        "  Only items 1, 3 and 5 hold it.\n"
        "  Which weren't played? Their numbers: "
        "  Only items 1, 3 and 5 hold it.\n"
        "  Which weren't played? Their numbers: "
        '"DD Rock 2020.01.07" holds "Ballad" at items 2 and 4. Was it played each time? [y/n/later] '
        '"DD Rock 2020.01.14" holds "Artist A, Artist B — Anthem" at items 1 and 2. '
        "Was it played each time? [y/n/later] "
        "Imported 1 performed set and 0 planned sets.\n"
        "Imported 1 set playlist without the items you said were mistakes, to take out in Spotify too:\n"
        '  "DD Rock 2020.01.07"\n'
        "Left out 1 set playlist holding a song twice, to resolve at the next import:\n"
        '  "DD Rock 2020.01.14"\n'
    )


def test_a_lead_artist_twice_in_a_performed_set_is_a_warning_in_the_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    nameless = dataclasses.replace(made_up_track("Untitled"), artists=(Artist(None, "artist-with-no-name"),))
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2020.01.07"),
        [
            made_up_track("Anthem", "Artist A"),
            made_up_track("Request", "Artist A"),
            nameless,
            dataclasses.replace(nameless, title="B-side", id="recording-B-side"),
        ],
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Warning: a lead artist more than once in a performed set, perhaps for a request:\n"
        '  "DD Rock 2020.01.07": Artist A\n'
        '  "DD Rock 2020.01.07": an artist with no name\n'
    )


def test_unavailable_items_are_named_by_every_position(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [UnavailableItem(), UnavailableItem(), UnavailableItem()])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\n"))

    main(["import"], library=library)

    assert "items 1, 2 and 3 aren't available on Spotify. Will you replace them" in capsys.readouterr().out


def _stops_at_the_second(library: FakeMusicLibrary, error: BaseException) -> None:
    """Three set playlists: the first imported, the second stopping the import, and the first left out as unreadable."""
    library.add(set_playlist("DD Rock 2020.01.07"), [])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.21"), [made_up_track("Anthem")])
    del library.playlist_items["playlist-DD Rock 2020.01.07"]
    library.reading_errors["playlist-DD Rock 2020.01.21"] = error


def test_an_import_that_fails_part_way_shows_what_it_did_before_it_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    _stops_at_the_second(library, SourceError("could not reach Spotify: connection refused"))
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    shown = capsys.readouterr()
    assert shown.out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 1 set playlist that couldn't be read, to try again next time:\n"
        '  "DD Rock 2020.01.07": no playlist playlist-DD Rock 2020.01.07\n'
    )
    assert shown.err.endswith(
        "setledger import: error: could not reach Spotify: connection refused\n"
        'Stopped at set playlist 3 of 3, "DD Rock 2020.01.21": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


def test_an_import_stopped_with_ctrl_c_part_way_says_where_and_shows_what_it_did(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    _stops_at_the_second(library, KeyboardInterrupt())
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    shown = capsys.readouterr()
    assert shown.out.endswith("Imported 1 performed set and 0 planned sets.\n" + _UNREADABLE_FIRST)
    assert shown.err.endswith(
        "setledger import: error: stopped before the import finished\n"
        'Stopped at set playlist 3 of 3, "DD Rock 2020.01.21": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


_UNREADABLE_FIRST = (
    "Left out 1 set playlist that couldn't be read, to try again next time:\n"
    '  "DD Rock 2020.01.07": no playlist playlist-DD Rock 2020.01.07\n'
)


def test_an_import_with_no_answer_part_way_says_where_it_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2020.01.14"), [UnavailableItem()])
    # The terminal closes at the question about the second playlist's unavailable item.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=library)

    shown = capsys.readouterr()
    assert shown.out.endswith("Imported 1 performed set and 0 planned sets.\n")
    assert shown.err.endswith(
        "setledger import: error: no answer\n"
        'Stopped at set playlist 2 of 2, "DD Rock 2020.01.14": the sets imported before it are kept, '
        "and the next import picks up the rest.\n"
    )


def test_import_summary_for_several_set_playlists_left_to_replace(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [UnavailableItem()])
    library.add(set_playlist("DD Rock 2020.01.14"), [UnavailableItem()])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Left out 2 set playlists for you to replace their unavailable items, to import next time:\n"
        '  "DD Rock 2020.01.07"\n'
        '  "DD Rock 2020.01.14"\n'
    )


def test_import_summary_for_a_set_playlist_holding_a_music_video(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [made_up_track("Intro"), MusicVideo()])
    library.add(set_playlist("DD Rock 2020.01.14"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Imported 1 performed set and 0 planned sets.\n"
        "Left out 1 set playlist holding music videos. Swap in the song for each before the next import:\n"
        '  "DD Rock 2020.01.07": item 2\n'
    )


def test_import_summary_for_several_set_playlists_holding_music_videos(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [MusicVideo(), made_up_track("Intro"), MusicVideo(), MusicVideo()])
    library.add(set_playlist("DD Rock 2020.01.14"), [MusicVideo()])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Left out 2 set playlists holding music videos. Swap in the song for each before the next import:\n"
        '  "DD Rock 2020.01.07": items 1, 3 and 4\n'
        '  "DD Rock 2020.01.14": item 1\n'
    )


def test_import_summary_names_the_sets_at_a_venue_name_not_confirmed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("Double D Rock 2020.01.07"), [made_up_track("Anthem")])
    library.add(set_playlist("Double D Rock 2020.01.14"), [made_up_track("Anthem")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Imported 0 performed sets and 0 planned sets.\n"
        "Left out 2 set playlists at a venue name you didn't confirm:\n"
        '  "Double D Rock 2020.01.07"\n'
        '  "Double D Rock 2020.01.14"\n'
    )


def test_import_summary_names_each_entry_in_the_list_of_playlists_that_could_not_be_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    library = FakeMusicLibrary()
    library.unreadable_listings += [
        UnreadableListing(position=7, name="Gym\nMix", reason="id"),
        UnreadableListing(position=12, name=None, reason="name"),
    ]

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 0 performed sets and 0 planned sets.\n"
        "Skipped 2 playlists Spotify sent in an unexpected shape, so any set playlist among them wasn't imported:\n"
        '  playlist 7, "Gym Mix": id\n'
        "  playlist 12: name\n"
    )


def test_import_summary_for_one_entry_in_the_list_of_playlists_that_could_not_be_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    library = FakeMusicLibrary()
    library.unreadable_listings.append(UnreadableListing(position=3, name=None, reason="id"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Skipped 1 playlist Spotify sent in an unexpected shape, so any set playlist among them wasn't imported:\n"
        "  playlist 3: id\n"
    )


def test_import_asks_about_near_misses_and_lists_the_recordings_it_grouped_with_how_to_undo_each(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nmaybe\nlater\n"))

    main(["import"], library=songs_library())

    assert capsys.readouterr().out == (
        'Is "DD Rock" a standard venue name? [y/n] '
        "Are these recordings one song? Answer y if they are, n if they're different songs, or later.\n"
        '  "Artist A — Anthem" and "Artist A, Artist B — Anthem - Demo"? [y/n/later] '
        '  "Artist A — Anthem" and "Artist A, Artist B — Anthem - Demo"? [y/n/later] '
        "Imported 4 performed sets and 0 planned sets.\n"
        "Grouped 1 recording into a song automatically. To undo a grouping, run its command:\n"
        '  "Artist A — Anthem - Radio Edit" with "Artist A — Anthem": setledger ungroup 2\n'
        "Left 1 near-miss for later, to answer at the next import.\n"
    )


def test_import_summary_for_several_recordings_grouped_and_near_misses_left_for_later(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = songs_library()
    library.add(set_playlist("DD Rock 2020.02.04"), [made_up_track("Anthem (Extended Mix)", "Artist A")])
    library.add(set_playlist("DD Rock 2020.02.11"), [made_up_track("Ballad - Demo", "Artist A")])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nl\nl\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Grouped 2 recordings into songs automatically. To undo a grouping, run its command:\n"
        '  "Artist A — Anthem - Radio Edit" with "Artist A — Anthem": setledger ungroup 2\n'
        '  "Artist A — Anthem (Extended Mix)" with "Artist A — Anthem": setledger ungroup 5\n'
        "Left 2 near-misses for later, to answer at the next import.\n"
    )


def test_import_summary_lists_near_misses_said_to_be_one_song_that_other_answers_keep_apart(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    for number, title in enumerate(["Anthem", "Anthem - Demo", "Anthem (Instrumental)"], 1):
        library.add(set_playlist(f"DD Rock 2020.01.{number:02}"), [made_up_track(title, "Artist A")])
    # The venue, then Anthem with its demo and with its instrumental, then the demo with the instrumental.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\ny\nn\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Kept 1 near-miss as two songs, though you said it was one, as your other answers keep them apart:\n"
        '  "Artist A — Anthem" and "Artist A — Anthem (Instrumental)"\n'
    )


def test_import_summary_lists_several_near_misses_said_to_be_one_song_that_other_answers_keep_apart(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library = FakeMusicLibrary()
    for number, title in enumerate(["Anthem", "Anthem - Demo", "Anthem (Instrumental)", "Anthem (Karaoke)"], 1):
        library.add(set_playlist(f"DD Rock 2020.01.{number:02}"), [made_up_track(title, "Artist A")])
    # The venue, then Anthem with its demo, its instrumental and its karaoke, then the demo with those two, then the
    # instrumental with the karaoke.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\nn\ny\ny\ny\ny\ny\n"))

    main(["import"], library=library)

    assert capsys.readouterr().out.endswith(
        "Kept 2 near-misses as two songs, though you said they were one, as your other answers keep them apart:\n"
        '  "Artist A — Anthem - Demo" and "Artist A — Anthem (Instrumental)"\n'
        '  "Artist A — Anthem - Demo" and "Artist A — Anthem (Karaoke)"\n'
    )


def test_import_summary_lists_recordings_taken_out_of_songs_the_answers_keep_them_apart_from(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    singles = [made_up_track("Anthem", "Artist A"), made_up_track("Ballad", "Artist B")]
    edits = [made_up_track("Anthem - Radio Edit", "Artist A"), made_up_track("Ballad - Radio Edit", "Artist B")]
    with_isrcs = [dataclasses.replace(single, isrc=f"GBAAA250000{at}") for at, single in enumerate(singles)]
    albums = [dataclasses.replace(single, id=f"album-{single.title}") for single in with_isrcs]
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2020.01.07"), [*edits])
    library.add(set_playlist("DD Rock 2020.01.14"), [*singles])
    # Each single is ungrouped from its radio edit, which the album's recording is then grouped with.
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\ny\ny\n"))
    main(["import"], library=library)
    main(["ungroup", "3"])
    main(["ungroup", "4"])
    library.add(set_playlist("DD Rock 2020.01.21"), [*albums])
    main(["import"], library=library)
    library.add(set_playlist("DD Rock 2020.01.28"), [*with_isrcs])
    capsys.readouterr()

    main(["import"], library=library)

    assert capsys.readouterr().out == (
        "Imported 1 performed set and 0 planned sets.\n"
        "3 set playlists already in the archive.\n"
        "Some recordings turned out to be the same as others. That left these as different songs, "
        "as your answers keep them apart:\n"
        '  "Artist A — Anthem" and "Artist A — Anthem - Radio Edit"\n'
        '  "Artist B — Ballad" and "Artist B — Ballad - Radio Edit"\n'
    )


def test_error_message_for_an_import_with_no_answer_to_a_near_miss(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with pytest.raises(SystemExit):
        main(["import"], library=songs_library())

    shown = capsys.readouterr()
    assert shown.out.endswith(
        "Imported 4 performed sets and 0 planned sets.\n"
        "Grouped 1 recording into a song automatically. To undo a grouping, run its command:\n"
        '  "Artist A — Anthem - Radio Edit" with "Artist A — Anthem": setledger ungroup 2\n'
    )
    assert shown.err.endswith(
        "setledger import: error: no answer\n"
        "Stopped at a near-miss: every set playlist is read, and the next import asks about the near-misses left.\n"
    )


def test_error_message_for_an_import_while_another_runs(capsys: pytest.CaptureFixture[str]) -> None:
    with open_archive() as archive, archive.hold(), pytest.raises(SystemExit):
        main(["import"], library=FakeMusicLibrary())

    assert capsys.readouterr().err == (
        "setledger import: error: something else is changing the archive, so nothing was changed: "
        "try again when it has finished\n"
    )
