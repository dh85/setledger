"""`setledger now-playing` and the command it replaces: the track list, and the exit codes."""

import dataclasses
import sys

import pytest
import responses
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from support import (
    ERROR_SCENARIOS,
    ErrorScenario,
    FakeMusicLibrary,
    SpotifyLogin,
    made_up_track,
    set_playlist,
)

from setledger.cli.main import main, spotify_playlist
from setledger.music_library import Artist, Episode, Item, MusicVideo, Track, UnavailableItem, UnreadableListing

# Any text at all: Spotify titles and local-file names aren't checked, and can hold line breaks or tags.
names = st.text(min_size=1) | st.sampled_from(["</noparse>", "</NOPARSE >", "\n", "\r\n", "\u2028", "<b>"])
tracks = st.builds(lambda title, artists: made_up_track(title, *artists), names, st.lists(names, max_size=3))


# capsys is shared by every example, so each one clears it first.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(tracks, max_size=5))
def test_track_list_has_one_line_per_track_in_playlist_order(
    capsys: pytest.CaptureFixture[str], playlist: list[Track]
) -> None:
    capsys.readouterr()

    # Number the titles, to check the order without depending on how they're shown.
    numbered: list[Item] = [
        dataclasses.replace(found, title=f"#{index} {found.title}") for index, found in enumerate(playlist)
    ]

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": numbered}))

    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == len(playlist)
    for index, line in enumerate(printed):
        assert f"#{index} " in line
        assert line.count("</noparse>") == 1


def test_track_list_leaves_out_episodes_and_unavailable_items(capsys: pytest.CaptureFixture[str]) -> None:
    items = [UnavailableItem(), made_up_track("Intro", "Artist"), Episode("A podcast episode"), made_up_track("Outro")]

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": items}))

    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == 2
    assert "Intro" in printed[0]
    assert "Outro" in printed[1]


def test_track_list_leaves_out_music_videos_and_notes_their_positions_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    items = [made_up_track("Intro"), MusicVideo(), made_up_track("Outro"), MusicVideo()]

    main(["now-playing", "party"], library=FakeMusicLibrary({"party": items}))

    printed = capsys.readouterr()
    first, second = printed.out.splitlines()
    assert "Intro" in first
    assert "Outro" in second
    assert "items 2 and 4" in printed.err


def test_track_list_leaves_out_artists_with_no_name(capsys: pytest.CaptureFixture[str]) -> None:
    demo = dataclasses.replace(
        made_up_track("Duet"),
        id=None,
        artists=(Artist(None, None), Artist("", None), Artist("Singer", None)),
        local=True,
    )
    nameless = dataclasses.replace(made_up_track("Demo Take 3"), id=None, artists=(Artist(None, None),), local=True)

    main(["now-playing", "demos"], library=FakeMusicLibrary({"demos": [demo, nameless]}))

    printed = capsys.readouterr().out.splitlines()
    assert "<noparse>Singer — Duet</noparse>" in printed[0]
    assert "<noparse>Demo Take 3</noparse>" in printed[1]


def test_empty_playlist_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    main(["now-playing", "empty"], library=FakeMusicLibrary({"empty": []}))

    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("owned", [True, False], ids=["owned", "only followed"])
def test_prints_the_playlist_with_exactly_that_name(capsys: pytest.CaptureFixture[str], owned: bool) -> None:
    library = FakeMusicLibrary()
    for name in ("Party", "party ", "party mix", "the party"):
        library.add(set_playlist(name), [made_up_track("Another Song")])
    library.add(set_playlist("party", owned=owned), [made_up_track("One More Time")])

    main(["now-playing", "party"], library=library)

    [line] = capsys.readouterr().out.splitlines()
    assert "One More Time" in line


def _refused(library: FakeMusicLibrary, capsys: pytest.CaptureFixture[str]) -> str:
    """What now-playing says on stderr when it refuses to print a track list for the playlist named party."""
    with pytest.raises(SystemExit) as exit_info:
        main(["now-playing", "party"], library=library)

    assert exit_info.value.code == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    return printed.err


@pytest.mark.parametrize("owned", [True, False], ids=["owned", "only followed"])
def test_a_name_more_than_one_playlist_has_is_an_error(capsys: pytest.CaptureFixture[str], owned: bool) -> None:
    library = FakeMusicLibrary({"party": [made_up_track("One More Time")]})
    another = dataclasses.replace(set_playlist("party", owned=owned), id="another-party")
    library.add(another, [made_up_track("Another Song")])

    assert "2 playlists" in _refused(library, capsys)


def test_a_playlist_listed_twice_is_still_one_playlist(capsys: pytest.CaptureFixture[str]) -> None:
    library = FakeMusicLibrary({"party": [made_up_track("One More Time")]})
    # As when it's changed and another is added while the list is paged through, so it moves along into the next page.
    library.listed.append(dataclasses.replace(library.listed[0], change_marker="changed meanwhile"))

    main(["now-playing", "party"], library=library)

    assert len(capsys.readouterr().out.splitlines()) == 1


@pytest.mark.parametrize("name", [None, "another"])
def test_a_playlist_that_could_not_be_read_in_the_list_does_not_hide_another(
    capsys: pytest.CaptureFixture[str], name: str | None
) -> None:
    library = FakeMusicLibrary({"party": [made_up_track("One More Time")]})
    library.unreadable_listings = [UnreadableListing(2, name, "id")]

    main(["now-playing", "party"], library=library)

    assert len(capsys.readouterr().out.splitlines()) == 1


def test_a_name_shared_with_a_playlist_that_could_not_be_read_is_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    library = FakeMusicLibrary({"party": [made_up_track("One More Time")]})
    library.unreadable_listings = [UnreadableListing(2, "party", "id")]

    assert "2 playlists" in _refused(library, capsys)


EXIT_CODES = {
    "no playlist argument": 2,
    "no playlist with that name": 1,
    "a playlist's ID": 1,
    "a playlist's link": 1,
    "two playlists with that name": 1,
    "unreadable playlist with that name": 1,
    "no playlist with that name, one with no name": 1,
    "no playlist with that name, two with no name": 1,
    "Spotify refuses": 1,
    "Spotify refuses without a reason": 1,
    "no client ID": 1,
    "no redirect URI": 1,
    "failed login": 1,
    "malformed page": 1,
    "malformed track": 1,
}


@pytest.mark.parametrize("scenario", ERROR_SCENARIOS, ids=lambda scenario: scenario.name)
@responses.activate
def test_errors_exit_with_their_code(
    scenario: ErrorScenario, login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, library = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit) as exit_info:
        main(["now-playing", *argv], library=library)

    assert exit_info.value.code == EXIT_CODES[scenario.name]
    assert "NOW PLAYING" not in capsys.readouterr().out


def test_old_command_prints_the_same_track_list_with_a_deprecation_note_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    library = FakeMusicLibrary(
        {"party": [made_up_track("One More Time", "Daft Punk"), made_up_track("D.A.N.C.E.", "Justice")]}
    )
    main(["now-playing", "party"], library=library)
    track_list = capsys.readouterr().out

    spotify_playlist(["party"], library=library)

    printed = capsys.readouterr()
    assert printed.out == track_list
    assert len(printed.err.splitlines()) == 1
    assert "setledger now-playing" in printed.err


def test_old_command_reads_the_playlist_from_its_own_arguments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["spotify-playlist", "party"])

    spotify_playlist(library=FakeMusicLibrary({"party": [made_up_track("One More Time", "Daft Punk")]}))

    assert "Daft Punk — One More Time" in capsys.readouterr().out


@pytest.mark.parametrize("scenario", ERROR_SCENARIOS, ids=lambda scenario: scenario.name)
@responses.activate
def test_old_command_errors_exit_with_their_code(
    scenario: ErrorScenario, login: SpotifyLogin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, library = scenario.arrange(login, monkeypatch)

    with pytest.raises(SystemExit) as exit_info:
        spotify_playlist(argv, library=library)

    assert exit_info.value.code == EXIT_CODES[scenario.name]
    assert "NOW PLAYING" not in capsys.readouterr().out
