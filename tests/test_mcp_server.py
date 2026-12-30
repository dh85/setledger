"""The MCP server's tools, called in-process as Claude calls them, with a real archive. No Claude is involved."""

import asyncio
import dataclasses
import io
import json
import os
import shutil
import signal
import sys
from collections.abc import Buffer
from pathlib import Path
from typing import Any, BinaryIO

import platformdirs
import pytest
from mcp import Client
from mcp.types import CallToolResult, TextContent, Tool
from support import DJ, TODAY, FakeMusicLibrary, import_running_in_another_process, made_up_track, set_playlist

from setledger.cli.main import main
from setledger.mcp_server import make_server
from setledger.music_library import Artist, Episode, Item, Track, UnavailableItem
from setledger.operations import import_from_history
from setledger.settings import default_path as settings_path
from setledger.storage import default_path, open_archive

# An asyncio event loop needs sockets, which the network block refuses. On Windows it also connects to its own machine.
pytestmark = pytest.mark.allow_hosts(["127.0.0.1", "::1"])


def _tools() -> dict[str, Tool]:
    async def listing() -> list[Tool]:
        async with Client(make_server()) as client:
            return (await client.list_tools()).tools

    return {tool.name: tool for tool in asyncio.run(listing())}


def _call(tool: str, **arguments: object) -> CallToolResult:
    async def calling() -> CallToolResult:
        async with Client(make_server(today=lambda: TODAY)) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(calling())


def _refusal(result: CallToolResult) -> str:
    """The message of a call that was refused, which Claude reads."""
    assert result.is_error
    [message] = result.content
    assert isinstance(message, TextContent)
    return message.text


@pytest.fixture
def archived(migrated_archive: Path) -> None:
    """The DJ's own archive, holding three performed sets and a planned one."""
    shutil.copyfile(migrated_archive, default_path())
    halloween: list[Item] = [
        made_up_track("Zombie", "Artist B", "Artist C"),
        Episode("Talk"),
        UnavailableItem(),
        made_up_track("Anthem"),
    ]
    library = FakeMusicLibrary()
    library.add(set_playlist("Double D Rock 2025.10.31 (Halloween)"), halloween)
    library.add(set_playlist("DD Rock 2025.11.07"), [made_up_track("Other", "Artist A")])
    library.add(set_playlist("Pepsi Blues 2025.10.31 (Halloween)"), [made_up_track("Another", "Artist A")])
    library.add(set_playlist("DD Rock 2026.12.29"), [made_up_track("Planned", "Artist A")])
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})
    with open_archive() as archive:
        import_from_history(archive, library, dj, TODAY)


@pytest.mark.usefixtures("archived")
def test_lists_sets_by_venue_date_range_and_theme() -> None:
    result = _call("list_sets", venue="DD Rock", since="2025-10-01", until="2025-10-31", theme="Halloween")

    assert not result.is_error
    assert result.structured_content == {
        "sets": [
            {"venue": "DD Rock", "set_date": "2025-10-31", "theme": "Halloween", "status": "performed", "positions": 4}
        ],
        "total": 1,
    }


@pytest.mark.usefixtures("archived")
def test_lists_every_set_when_not_filtered() -> None:
    result = _call("list_sets")

    assert result.structured_content is not None
    assert [(one["venue"], one["set_date"], one["status"]) for one in result.structured_content["sets"]] == [
        ("DD Rock", "2026-12-29", "planned"),
        ("DD Rock", "2025-11-07", "performed"),
        ("DD Rock", "2025-10-31", "performed"),
        ("Pepsi Blues", "2025-10-31", "performed"),
    ]
    assert result.structured_content["total"] == 4


@pytest.mark.usefixtures("archived")
def test_lists_the_newest_sets_up_to_a_limit_with_how_many_there_are() -> None:
    result = _call("list_sets", limit=1)

    assert result.structured_content is not None
    assert [one["set_date"] for one in result.structured_content["sets"]] == ["2026-12-29"]
    assert result.structured_content["total"] == 4


@pytest.mark.usefixtures("archived")
def test_shows_a_set_with_its_tracks_in_order_and_its_venues_standard_name() -> None:
    result = _call("show_set", venue="Double D Rock", set_date="2025-10-31")

    assert not result.is_error
    assert result.structured_content == {
        "venue": "DD Rock",
        "set_date": "2025-10-31",
        "theme": "Halloween",
        "status": "performed",
        "tracks": [
            {"position": 1, "kind": "track", "title": "Zombie", "artists": ["Artist B", "Artist C"]},
            {"position": 2, "kind": "episode", "title": "Talk", "artists": []},
            {"position": 3, "kind": "unknown track", "title": None, "artists": []},
            {"position": 4, "kind": "track", "title": "Anthem", "artists": []},
        ],
    }


def test_leaves_out_an_artist_with_no_name(migrated_archive: Path) -> None:
    shutil.copyfile(migrated_archive, default_path())
    library = FakeMusicLibrary()
    track = made_up_track("Anthem", "Artist A")
    nameless = dataclasses.replace(track, artists=(Artist(None, None), *track.artists))
    library.add(set_playlist("DD Rock 2025.10.31"), [nameless])
    with open_archive() as archive:
        import_from_history(archive, library, DJ(), TODAY)

    result = _call("show_set", venue="DD Rock", set_date="2025-10-31")

    assert result.structured_content is not None
    assert [track["artists"] for track in result.structured_content["tracks"]] == [["Artist A"]]


def _answer(tool: str, **arguments: object) -> dict[str, Any]:
    result = _call(tool, **arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


def _import(sets: dict[str, list[Item]]) -> None:
    """Import set playlists into the DJ's own archive."""
    library = FakeMusicLibrary()
    for name, items in sets.items():
        library.add(set_playlist(name), items)
    with open_archive() as archive:
        import_from_history(archive, library, DJ(), TODAY)


@pytest.mark.usefixtures("archived")
def test_finds_songs_with_their_plays_and_when_they_were_last_played() -> None:
    found = _answer("find_songs", artist="artist c")

    [song] = found["songs"]
    assert isinstance(song.pop("song"), int)
    assert song == {"title": "Zombie", "artists": ["Artist B", "Artist C"], "plays": 1, "last_played": "2025-10-31"}
    assert found["total"] == 1


@pytest.fixture
def played(migrated_archive: Path) -> None:
    """The DJ's own archive, where each song but Wanted fails one filter of the test that finds only Wanted."""
    shutil.copyfile(migrated_archive, default_path())

    def new(title: str, artist: str = "Artist A") -> Track:
        return dataclasses.replace(made_up_track(title, artist), release_date="2026-02-01")

    wanted, once, often, recent, long_ago = (new(title) for title in ("Wanted", "Once", "Often", "Recent", "Long Ago"))
    another, elsewhere, early, late = new("Another", "Artist B"), new("Elsewhere"), new("Early"), new("Late")
    old = made_up_track("Old", "Artist A")
    march: list[Item] = [wanted, once, often, recent, long_ago, another, old]
    _import(
        {
            "DD Rock 2026.02.03": [early],
            "DD Rock 2026.02.10": [early],
            "DD Rock 2026.03.03": march,
            "DD Rock 2026.03.10": [*march[2:], wanted],
            "DD Rock 2026.03.17": [often],
            "DD Rock 2026.05.05": [late],
            "DD Rock 2026.05.12": [late],
            "Pepsi Blues 2026.03.24": [elsewhere],
            "Pepsi Blues 2026.03.31": [elsewhere],
            "Pepsi Blues 2026.04.07": [wanted, once, often, another, old, early, elsewhere],
            "Pepsi Blues 2026.11.03": [recent],
        }
    )


@pytest.mark.usefixtures("played")
def test_finds_only_the_songs_meeting_every_filter_claude_gives() -> None:
    filters = {
        "venue": "DD Rock",
        "since": "2026-03-01",
        "until": "2026-04-30",
        "artist": "Artist A",
        "min_plays": 2,
        "max_plays": 2,
        "last_played_since": "2026-04-01",
        "last_played_until": "2026-06-30",
        "new_release": True,
    }

    def titles(**arguments: object) -> set[str]:
        return {song["title"] for song in _answer("find_songs", **arguments)["songs"]}

    assert titles(**filters) == {"Wanted"}
    # Each filter does something: without it, songs it left out are found.
    without = {name: titles(**{other: value for other, value in filters.items() if other != name}) for name in filters}
    assert {name: found - {"Wanted"} for name, found in without.items()} == {
        "venue": {"Once"},
        "since": {"Early"},
        "until": {"Late"},
        "artist": {"Another"},
        "min_plays": {"Once"},
        "max_plays": {"Often"},
        "last_played_since": {"Long Ago"},
        "last_played_until": {"Recent"},
        "new_release": {"Old"},
    }


@pytest.mark.usefixtures("archived")
def test_finds_unplayed_songs() -> None:
    [song] = _answer("find_songs", unplayed=True)["songs"]

    assert (song["title"], song["plays"], song["last_played"]) == ("Planned", 0, None)


@pytest.mark.usefixtures("archived")
def test_a_limited_answer_tells_claude_how_many_there_are() -> None:
    found = _answer("find_songs", limit=2)
    counted = _answer("play_counts", by="song", limit=2)
    rediscovered = _answer("rediscoveries", limit=2)

    assert (len(found["songs"]), found["total"]) == (2, 5)
    assert (len(counted["counts"]), counted["total"]) == (2, 4)
    assert (len(rediscovered["songs"]), rediscovered["total"]) == (2, 4)


@pytest.mark.usefixtures("archived")
def test_counts_plays_by_song_artist_and_venue() -> None:
    [song] = _answer("play_counts", by="song", venue="DD Rock", since="2025-11-01", until="2025-11-30")["counts"]
    assert isinstance(song.pop("song"), int)
    assert song == {"name": "Other", "plays": 1, "artists": ["Artist A"]}

    # Only the plays at the venue and in the dates asked about: Anthem has no artist.
    assert _answer("play_counts", by="artist", until="2025-10-31") == {
        "counts": [
            {"name": "Artist A", "plays": 1, "song": None, "artists": []},
            {"name": "Artist B", "plays": 1, "song": None, "artists": []},
            {"name": "Artist C", "plays": 1, "song": None, "artists": []},
        ],
        "total": 3,
    }
    assert _answer("play_counts", by="venue") == {
        "counts": [
            {"name": "DD Rock", "plays": 3, "song": None, "artists": []},
            {"name": "Pepsi Blues", "plays": 1, "song": None, "artists": []},
        ],
        "total": 2,
    }


@pytest.mark.usefixtures("archived")
def test_finds_rediscoveries_the_longest_since_last_played_first() -> None:
    found = _answer("rediscoveries")

    assert [(song["title"], song["last_played"], song["plays"]) for song in found["songs"]] == [
        ("Another", "2025-10-31", 1),
        ("Anthem", "2025-10-31", 1),
        ("Zombie", "2025-10-31", 1),
        ("Other", "2025-11-07", 1),
    ]


def _set(settings: bytes) -> None:
    settings_path().parent.mkdir(parents=True, exist_ok=True)
    settings_path().write_bytes(settings)


@pytest.fixture
def releases(migrated_archive: Path) -> None:
    """The DJ's own archive, with a song released two months ago and one released 20 months ago."""
    shutil.copyfile(migrated_archive, default_path())
    recent = dataclasses.replace(made_up_track("Recent"), release_date="2026-10-28")
    older = dataclasses.replace(made_up_track("Older"), release_date="2025-04-28")
    _import({"DD Rock 2026.12.01": [recent, older]})


@pytest.mark.usefixtures("releases")
@pytest.mark.parametrize(
    ("settings", "new"),
    [
        (None, ["Recent"]),
        (b"", ["Recent"]),
        (b"new_release_months = 24\n", ["Older", "Recent"]),
        (b"new_release_months = 1\n", []),
        # As Notepad can save it.
        (b"\xef\xbb\xbf# M\xc3\xb6nths\r\nnew_release_months = 24\r\n", ["Older", "Recent"]),
    ],
    ids=["no settings", "empty settings", "a longer window", "the shortest window", "with a byte order mark"],
)
def test_the_new_release_window_comes_from_the_djs_settings(settings: bytes | None, new: list[str]) -> None:
    if settings is not None:
        _set(settings)

    assert [song["title"] for song in _answer("find_songs", new_release=True)["songs"]] == new


@pytest.mark.usefixtures("releases")
@pytest.mark.parametrize(
    ("settings", "told"),
    [
        (b"new_release_months = 0", ["new_release_months", "0"]),
        (b"new_release_months = true", ["new_release_months", "True"]),
        (b"new_release_months = '12'", ["new_release_months", "'12'"]),
        (b"new_release_month = 6", ["new_release_month,"]),
        (b"new_release_months: 6", ["line 1"]),
        (b"\xff", ["UTF-8"]),
    ],
    ids=["no months", "not a number", "text", "no such setting", "not TOML", "not text"],
)
def test_settings_that_make_no_sense_are_refused_naming_the_file(settings: bytes, told: list[str]) -> None:
    _set(settings)

    message = _refusal(_call("find_songs", new_release=True))

    for expected in [str(settings_path()), *told]:
        assert expected in message


def test_the_settings_are_in_the_djs_config_folder() -> None:
    assert settings_path() == platformdirs.user_config_path("setledger") / "settings.toml"


@pytest.mark.usefixtures("releases")
def test_settings_that_cannot_be_read_are_a_refusal_not_a_crash() -> None:
    settings_path().mkdir(parents=True)

    assert str(settings_path()) in _refusal(_call("find_songs", new_release=True))


def test_settings_that_cannot_be_read_only_stop_finding_new_releases() -> None:
    settings_path().mkdir(parents=True)

    assert _answer("find_songs")["total"] == 0


def test_offers_the_tools_with_their_inputs() -> None:
    tools = _tools()

    assert {name: set(tool.input_schema["properties"]) for name, tool in tools.items()} == {
        "list_sets": {"venue", "since", "until", "theme", "limit"},
        "show_set": {"venue", "set_date"},
        "find_songs": {
            "venue",
            "since",
            "until",
            "artist",
            "min_plays",
            "max_plays",
            "last_played_since",
            "last_played_until",
            "unplayed",
            "new_release",
            "limit",
        },
        "play_counts": {"by", "venue", "since", "until", "limit"},
        "rediscoveries": {"limit"},
    }
    assert "required" not in tools["find_songs"].input_schema
    assert tools["play_counts"].input_schema["required"] == ["by"]
    assert "required" not in tools["rediscoveries"].input_schema
    assert "required" not in tools["list_sets"].input_schema
    assert tools["show_set"].input_schema["required"] == ["venue", "set_date"]
    assert all(tool.description for tool in tools.values())
    # Positions aren't a count of tracks, and there can be more sets than are listed, so Claude has to be told.
    for told in ("positions", "newest", "limit", "total"):
        assert told in (tools["list_sets"].description or "")


def test_tells_claude_the_tools_only_read_the_archive() -> None:
    for tool in _tools().values():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is False


@pytest.mark.usefixtures("archived")
@pytest.mark.parametrize(
    ("tool", "arguments", "told"),
    [
        ("list_sets", {"venue": "Made Up Venue"}, ["Made Up Venue", "DD Rock", "Pepsi Blues"]),
        ("list_sets", {"theme": "Easter"}, ["Easter", "Halloween"]),
        ("list_sets", {"since": "last week"}, ["since"]),
        ("list_sets", {"since": "2025-11-01", "until": "2025-10-31"}, ["2025.11.01", "2025.10.31"]),
        ("show_set", {"venue": "Made Up Venue", "set_date": "2025-10-31"}, ["Made Up Venue", "DD Rock", "Pepsi Blues"]),
        ("show_set", {"venue": "DD Rock", "set_date": "2025-11-01"}, ["DD Rock", "2025.11.01"]),
        ("show_set", {"venue": "DD Rock"}, ["set_date"]),
        ("find_songs", {"artist": "Artist Z"}, ["Artist Z", "closest are Artist A, Artist B, Artist C"]),
        ("find_songs", {"min_plays": 3, "max_plays": 2}, ["3", "2"]),
        ("find_songs", {"mainstream": True}, ["mainstream", "new_release"]),
        ("play_counts", {"by": "theme"}, ["by", "song", "artist", "venue"]),
        ("play_counts", {"by": "song", "since": "2025-11-01", "until": "2025-10-31"}, ["2025.11.01", "2025.10.31"]),
        ("rediscoveries", {"limit": 0}, ["limit", "0"]),
        ("list_sets", {"limit": 0}, ["limit", "0"]),
        ("list_sets", {"song": "Anthem", "artist": "Artist A"}, ["artist, song", "venue, since, until, theme, limit"]),
    ],
    ids=[
        "unknown venue",
        "unknown theme",
        "not a date",
        "dates the wrong way round",
        "a set at an unknown venue",
        "no such set",
        "no set date",
        "unknown artist",
        "more plays at least than at most",
        "a filter that isn't built yet",
        "counted by something else",
        "play counts with dates the wrong way round",
        "no room for an answer",
        "no room for a set",
        "filters it lacks",
    ],
)
def test_a_refused_call_tells_claude_what_was_wrong(tool: str, arguments: dict[str, object], told: list[str]) -> None:
    message = _refusal(_call(tool, **arguments))

    for expected in told:
        assert expected in message


def test_a_venue_asked_about_before_anything_is_imported_is_refused(new_archive: Path) -> None:
    shutil.copyfile(new_archive, default_path())

    assert "no venues yet" in _refusal(_call("list_sets", venue="DD Rock"))


def test_an_artist_asked_about_before_anything_is_imported_is_refused(new_archive: Path) -> None:
    shutil.copyfile(new_archive, default_path())

    assert _refusal(_call("find_songs", artist="Artist A")).endswith(": it has no artists yet")


def test_an_archive_that_cannot_be_opened_is_a_refusal_not_a_crash() -> None:
    default_path().write_bytes(b"not an archive" * 100)

    assert str(default_path()) in _refusal(_call("list_sets"))


class _Answers(io.BytesIO):
    """The client's end of the server's stdout. The client closes the server's stdin once it has every answer it expects,
    as the server drops whatever it's still answering when its stdin closes.
    """

    def __init__(self, expected: int, stdin: BinaryIO) -> None:
        super().__init__()
        self.expected = expected
        self.stdin = stdin

    def write(self, data: Buffer) -> int:
        written = super().write(data)
        if self.getvalue().count(b"\n") == self.expected:
            self.stdin.close()
        return written


class _CtrlC(_Answers):
    """A terminal where the DJ presses Ctrl-C, and then Enter, once the server has answered."""

    def write(self, data: Buffer) -> int:
        signal.raise_signal(signal.SIGINT)
        return super().write(data)


def test_ctrl_c_stops_the_mcp_command_without_a_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    read_end, write_end = os.pipe()
    with os.fdopen(read_end, encoding="utf-8") as stdin, os.fdopen(write_end, "wb") as sending:
        sending.write(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n')
        sending.flush()
        monkeypatch.setattr(sys, "stdin", stdin)
        monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(_CtrlC(expected=1, stdin=sending)))

        with pytest.raises(SystemExit) as stopped:
            main(["mcp"])

    # As for any command a shell sees stopped by Ctrl-C.
    assert stopped.value.code == 130


def test_the_mcp_command_serves_the_tools_over_stdin_and_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    client = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": client},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    read_end, write_end = os.pipe()
    with os.fdopen(read_end, encoding="utf-8") as stdin, os.fdopen(write_end, "wb") as sending:
        sending.write("".join(f"{json.dumps(message)}\n" for message in messages).encode())
        sending.flush()
        answered = _Answers(expected=2, stdin=sending)
        monkeypatch.setattr(sys, "stdin", stdin)
        monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(answered))

        main(["mcp"])

    # Every line on stdout is an answer: anything else there would break the protocol.
    answers = {answer["id"]: answer["result"] for answer in map(json.loads, answered.getvalue().splitlines())}
    assert answers[1]["serverInfo"]["name"] == "setledger"
    assert {tool["name"] for tool in answers[2]["tools"]} == {
        "list_sets",
        "show_set",
        "find_songs",
        "play_counts",
        "rediscoveries",
    }


@pytest.mark.usefixtures("archived")
def test_sets_are_listed_and_shown_while_an_import_runs() -> None:
    with import_running_in_another_process(default_path()):
        listed = _call("list_sets", venue="Peaches & Cream").structured_content
        shown = _call("show_set", venue="DD Rock", set_date="2025-11-07").structured_content

    assert listed is not None
    assert [found["set_date"] for found in listed["sets"]] == ["2025-02-01"]
    assert shown is not None
    assert [track["title"] for track in shown["tracks"]] == ["Other"]
