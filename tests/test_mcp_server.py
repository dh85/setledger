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
from datetime import date
from pathlib import Path
from typing import BinaryIO

import pytest
from mcp import Client
from mcp.types import CallToolResult, TextContent, Tool
from support import DJ, FakeMusicLibrary, made_up_track, set_playlist

from setledger import main
from setledger.mcp_server import make_server
from setledger.music_library import Artist, Episode, Item, UnavailableItem
from setledger.operations import import_from_history
from setledger.storage import default_path, open_archive

TODAY = date(2026, 12, 28)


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
        ]
    }


@pytest.mark.usefixtures("archived")
def test_lists_every_set_when_not_filtered() -> None:
    result = _call("list_sets")

    assert result.structured_content is not None
    assert [(one["venue"], one["set_date"], one["status"]) for one in result.structured_content["sets"]] == [
        ("DD Rock", "2025-10-31", "performed"),
        ("Pepsi Blues", "2025-10-31", "performed"),
        ("DD Rock", "2025-11-07", "performed"),
        ("DD Rock", "2026-12-29", "planned"),
    ]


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


def test_offers_the_tools_with_their_inputs() -> None:
    tools = _tools()

    assert {name: set(tool.input_schema["properties"]) for name, tool in tools.items()} == {
        "list_sets": {"venue", "since", "until", "theme"},
        "show_set": {"venue", "set_date"},
    }
    assert "required" not in tools["list_sets"].input_schema
    assert tools["show_set"].input_schema["required"] == ["venue", "set_date"]
    assert all(tool.description for tool in tools.values())
    # It's not a count of tracks, so Claude has to be told.
    assert "positions" in (tools["list_sets"].description or "")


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
        ("list_sets", {"song": "Anthem", "artist": "Artist A"}, ["artist, song", "venue, since, until, theme"]),
    ],
    ids=[
        "unknown venue",
        "unknown theme",
        "not a date",
        "dates the wrong way round",
        "a set at an unknown venue",
        "no such set",
        "no set date",
        "filters it lacks",
    ],
)
def test_a_refused_call_tells_claude_what_was_wrong(tool: str, arguments: dict[str, str], told: list[str]) -> None:
    message = _refusal(_call(tool, **arguments))

    for expected in told:
        assert expected in message


def test_a_venue_asked_about_before_anything_is_imported_is_refused(new_archive: Path) -> None:
    shutil.copyfile(new_archive, default_path())

    assert "no venues yet" in _refusal(_call("list_sets", venue="DD Rock"))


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
    assert {tool["name"] for tool in answers[2]["tools"]} == {"list_sets", "show_set"}
