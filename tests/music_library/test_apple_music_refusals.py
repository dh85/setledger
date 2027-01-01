"""Recovering when Apple refuses a request, and what the DJ is pointed to when it can't be: their key or their login."""

import io
import logging
import re
import sys
import time
import traceback
from datetime import date
from urllib.parse import urlsplit

import httpx2
import jwt
import pytest
from apple_music_json import (
    CATALOGUE,
    KEY_CHECK,
    PLAYLISTS,
    STOREFRONT,
    USER_TOKEN,
    AppleLogin,
    ask,
    catalogue_json,
    log_in,
    playlist_json,
    song_json,
    tracks_path,
)
from support import every_set

from setledger.cli.main import main
from setledger.music_library import SourceError, UnreadablePlaylist
from setledger.storage import open_archive

NEW_USER_TOKEN = "made-up-newer-user-token"
TRACKS = tracks_path("p.1")
UNAUTHORIZED = httpx2.Response(401)
FORBIDDEN = httpx2.Response(403)


@pytest.fixture
def ready(apple_login: AppleLogin) -> AppleLogin:
    """A DJ who logged in before, and has a playlist of one song."""
    apple_login.key_settings()
    apple_login.saved()
    apple_login.apple.listed = [playlist_json("p.1")]
    apple_login.apple.add("p.1", song_json("Anthem", catalogue_id="1001"))
    apple_login.apple.catalogue["1001"] = catalogue_json("1001", ("Artist A", "1"))
    return apple_login


@pytest.mark.parametrize("path", [PLAYLISTS, TRACKS, STOREFRONT, CATALOGUE])
def test_a_read_apple_refuses_now_and_then_is_tried_three_more_times(ready: AppleLogin, path: str) -> None:
    ready.apple.answers[path] = [UNAUTHORIZED] * 3

    with ready.connect() as library:
        [playlist] = library.playlists()
        [item] = library.items("p.1")

    assert playlist.name == "DD Rock 2026.12.22"
    assert getattr(item, "title", None) == "Anthem"
    tries = [request for request in ready.requests if request.url.path == path]
    assert len(tries) == 4
    assert len({request.headers["Authorization"] for request in tries}) == 4, "each try has a newly signed token"
    assert {request.headers["Music-User-Token"] for request in tries} == {USER_TOKEN}
    assert ready.waits == [1, 2, 4]
    assert ready.opened == []


def _refusal(login: AppleLogin, *, log_in: bool = True) -> str:
    """The message of the error that reading the list of playlists fails with."""
    with login.connect(log_in=log_in) as library, pytest.raises(SourceError) as error:
        library.playlists()
    assert not isinstance(error.value, UnreadablePlaylist)
    return str(error.value)


def test_the_key_is_blamed_only_once_its_refused_alone(ready: AppleLogin) -> None:
    ready.apple.answers[PLAYLISTS] = [UNAUTHORIZED] * 4
    ready.key_answers = [UNAUTHORIZED] * 4

    message = _refusal(ready)

    assert "developer key" in message
    assert ready.paths == [PLAYLISTS] * 4 + [KEY_CHECK] * 4
    assert not any("Music-User-Token" in request.headers for request in ready.requests[4:])
    assert ready.waits == [1, 2, 4] * 2
    # The login may be good, so it's kept.
    assert ready.token_file.read_text() == USER_TOKEN


@pytest.mark.parametrize("log_in_allowed", [True, False])
def test_a_login_apple_refuses_with_a_good_key_is_forgotten(ready: AppleLogin, log_in_allowed: bool) -> None:
    ready.apple.answers[PLAYLISTS] = [UNAUTHORIZED] * 4

    message = _refusal(ready, log_in=log_in_allowed)

    assert "log in" in message
    assert "subscription" in message
    assert "key" not in message
    assert ready.paths == [PLAYLISTS] * 4 + [KEY_CHECK]
    assert not ready.token_file.exists()
    assert ready.opened == []


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
def test_the_run_after_a_login_is_forgotten_logs_in_again(ready: AppleLogin) -> None:
    ready.apple.answers[PLAYLISTS] = [UNAUTHORIZED] * 4
    _refusal(ready)
    ready.browser(lambda url: log_in(url, NEW_USER_TOKEN))

    with ready.connect() as library:
        library.playlists()

    assert ready.requests[-1].headers["Music-User-Token"] == NEW_USER_TOKEN


@pytest.mark.parametrize("newer", [NEW_USER_TOKEN, None], ids=["replaced", "already gone"])
def test_a_login_another_run_made_meanwhile_isnt_forgotten(ready: AppleLogin, newer: str | None) -> None:
    ready.apple.answers[PLAYLISTS] = [UNAUTHORIZED] * 4
    with ready.connect() as library:
        if newer is None:
            ready.token_file.unlink()
        else:
            ready.saved(newer.encode())
        with pytest.raises(SourceError, match="subscription"):
            library.playlists()

    assert (ready.token_file.read_text() if ready.token_file.exists() else None) == newer


def test_a_key_that_cant_be_checked_isnt_blamed_and_neither_is_the_login(ready: AppleLogin) -> None:
    ready.apple.answers[PLAYLISTS] = [UNAUTHORIZED] * 4
    ready.key_answers = [httpx2.ConnectError("made up")] * 3

    message = _refusal(ready)

    assert "could not reach" in message
    assert ready.token_file.read_text() == USER_TOKEN


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
@pytest.mark.parametrize("path", [PLAYLISTS, TRACKS, STOREFRONT, CATALOGUE])
def test_after_a_403_the_dj_logs_in_again_and_the_request_is_made_again(ready: AppleLogin, path: str) -> None:
    ready.apple.answers[path] = [FORBIDDEN]
    ready.browser(lambda url: log_in(url, NEW_USER_TOKEN))

    with ready.connect() as library:
        [playlist] = library.playlists()
        [item] = library.items("p.1")

    assert playlist.name == "DD Rock 2026.12.22"
    assert getattr(item, "title", None) == "Anthem"
    assert len(ready.opened) == 1
    refused = ready.paths.index(path)
    # The key is checked before the login, as for any other.
    assert ready.paths[refused : refused + 3] == [path, KEY_CHECK, path]
    sent = [request.headers.get("Music-User-Token") for request in ready.requests]
    assert set(sent[: refused + 1]) == {USER_TOKEN}
    assert set(sent[refused + 2 :]) == {NEW_USER_TOKEN}
    assert ready.token_file.read_text() == NEW_USER_TOKEN
    assert ready.waits == []


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
@pytest.mark.parametrize("saved", [True, False], ids=["a saved login first", "no saved login"])
def test_a_403_for_a_login_made_in_this_run_points_to_the_privacy_notice(ready: AppleLogin, saved: bool) -> None:
    if not saved:
        ready.token_file.unlink()
    ready.apple.answers[PLAYLISTS] = [FORBIDDEN] * (2 if saved else 1)
    ready.browser(log_in)

    message = _refusal(ready)

    assert "privacy notice" in message
    assert len(ready.opened) == 1
    assert ready.apple.paths == [PLAYLISTS] * (2 if saved else 1)


def test_a_403_where_logging_in_isnt_allowed_says_to_use_the_terminal(ready: AppleLogin) -> None:
    ready.apple.answers[PLAYLISTS] = [FORBIDDEN]

    message = _refusal(ready, log_in=False)

    assert "log in from the terminal" in message
    assert ready.paths == [PLAYLISTS]
    assert ready.opened == []


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
def test_a_401_now_and_then_around_a_403_is_still_retried(ready: AppleLogin) -> None:
    ready.apple.answers[PLAYLISTS] = [UNAUTHORIZED, FORBIDDEN, UNAUTHORIZED]
    ready.browser(log_in)

    with ready.connect() as library:
        assert len(library.playlists()) == 1

    assert ready.waits == [1, 1]


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
def test_a_login_that_isnt_finished_after_a_403_keeps_the_saved_one(ready: AppleLogin) -> None:
    ready.apple.answers[PLAYLISTS] = [FORBIDDEN]
    ready.browser(lambda _: None, opens=False)

    assert "browser" in _refusal(ready)

    assert ready.token_file.read_text() == USER_TOKEN


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
def test_a_login_after_a_403_has_the_same_time_limit(ready: AppleLogin) -> None:
    ready.apple.answers[PLAYLISTS] = [FORBIDDEN]
    ready.browser(lambda _: None)

    with ready.connect(patience=0.2) as library, pytest.raises(SourceError, match="in time"):
        library.playlists()


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
def test_a_login_late_in_a_run_has_a_developer_token_that_lasts(
    ready: AppleLogin, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready.apple.answers[PLAYLISTS] = [FORBIDDEN]
    pages: list[str] = []

    def browser(url: str) -> None:
        pages.append(ask(url)[1])
        log_in(url)

    ready.browser(browser)
    with ready.connect() as library:
        # Just before the run's own developer token expires.
        late = time.time() + 59 * 60
        monkeypatch.setattr(time, "time", lambda: late)
        library.playlists()

    found = re.search(r'developerToken: "([^"]+)"', pages[0])
    assert found is not None
    claims = jwt.decode(
        found[1], ready.key.public_key(), algorithms=["ES256"], options={"verify_exp": False, "verify_iat": False}
    )
    assert claims["exp"] == int(late) + 60 * 60
    # The reads after it have the new one too.
    assert ready.requests[-1].headers["Authorization"] == f"Bearer {found[1]}"


def _rate_limited(wait: int | None) -> httpx2.Response:
    return httpx2.Response(429, headers={} if wait is None else {"Retry-After": str(wait)})


# What Apple answers, when reading a playlist, for each way it can stop a run.
STOPS = {
    "the key is refused": ([UNAUTHORIZED] * 4, [UNAUTHORIZED] * 4, "developer key"),
    "the login is refused": ([UNAUTHORIZED] * 4, [], "subscription"),
    "the privacy notice isn't accepted": ([FORBIDDEN] * 2, [], "privacy notice"),
    "a rate limit": ([_rate_limited(60)], [], "60 seconds"),
}
stops = pytest.mark.parametrize(("answers", "key_answers", "said"), STOPS.values(), ids=STOPS.keys())


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
@stops
def test_an_import_apple_stops_keeps_the_sets_it_stored_and_gives_its_summary(
    ready: AppleLogin,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answers: list[object],
    key_answers: list[object],
    said: str,
) -> None:
    names = ["DD Rock 2020.01.07", "DD Rock 2020.01.14"]
    ready.apple.listed = [playlist_json(f"p.{number}", name) for number, name in enumerate(names, 1)]
    ready.apple.add("p.2", song_json("Encore", catalogue_id=None))
    ready.apple.answers[tracks_path("p.2")] = list(answers)
    ready.key_answers = list(key_answers)
    ready.browser(log_in)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    with ready.connect() as library, pytest.raises(SystemExit) as exit_info:
        main(["import"], library=library)

    assert exit_info.value.code == 1
    shown = capsys.readouterr()
    assert "Imported 1 performed set" in shown.out
    assert said in shown.err
    assert "Traceback" not in shown.err
    with open_archive() as archive:
        assert len(every_set(archive, date.today())) == 1


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
@stops
def test_no_token_or_key_is_in_an_error_or_a_log(
    ready: AppleLogin,
    caplog: pytest.LogCaptureFixture,
    answers: list[object],
    key_answers: list[object],
    said: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    ready.apple.answers[PLAYLISTS] = list(answers)
    ready.key_answers = list(key_answers)
    ready.browser(lambda url: log_in(url, NEW_USER_TOKEN))

    with ready.connect() as library, pytest.raises(SourceError, match=said) as caught:
        library.playlists()

    shown = caplog.text + "".join(traceback.format_exception(caught.value))
    error: BaseException | None = caught.value
    while error is not None:
        shown += f"{error!r} {vars(error)}"
        error = error.__cause__ or error.__context__
    secrets = [request.headers["Authorization"].removeprefix("Bearer ") for request in ready.requests]
    secrets += [urlsplit(url).path[1:] for url in ready.opened]
    assert not [secret for secret in [*secrets, USER_TOKEN, NEW_USER_TOKEN, "PRIVATE KEY"] if secret in shown]
