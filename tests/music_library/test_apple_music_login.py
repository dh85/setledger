"""Logging in to Apple Music, with the test playing the browser, and keeping the user token private."""

import http.client
import logging
import signal
import socket
import stat
import struct
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
import pytest
from apple_music_json import USER_TOKEN, AppleLogin, ask, log_in
from support import needs_posix_modes

# The browser the test plays talks to SetLedger's own page on this machine.
pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _connection(url: str) -> socket.socket:
    address = urlsplit(url)
    assert address.hostname is not None
    assert address.port is not None
    return socket.create_connection((address.hostname, address.port), timeout=10)


def _assert_not_served(url: str) -> None:
    with pytest.raises(ConnectionRefusedError):
        _connection(url)


@pytest.fixture
def ready(apple_login: AppleLogin) -> AppleLogin:
    """A DJ who has set up their key, but never logged in."""
    apple_login.key_settings()
    return apple_login


def test_a_login_gives_the_djs_library_and_is_saved_for_later_runs(ready: AppleLogin) -> None:
    ready.browser(log_in)
    with ready.connect() as library:
        library.playlists()
    with ready.connect() as library:
        library.playlists()

    assert len(ready.opened) == 1
    # The key is checked once, before the login: a saved login needs no check.
    assert [request.url.path for request in ready.requests] == ["/v1/test", *["/v1/me/library/playlists"] * 2]
    assert [request.headers.get("Music-User-Token") for request in ready.requests] == [None, USER_TOKEN, USER_TOKEN]
    assert ready.token_file.read_text() == USER_TOKEN
    assert [path.name for path in ready.token_file.parent.iterdir()] == [ready.token_file.name]


@pytest.mark.parametrize("accepted", [httpx2.Response(200, json={}), httpx2.Response(200)], ids=["JSON", "empty"])
def test_a_key_apple_accepts_in_the_end_is_used(ready: AppleLogin, accepted: httpx2.Response) -> None:
    ready.key_answers = [*[httpx2.Response(401)] * 3, accepted]
    ready.browser(log_in)

    with ready.connect():
        pass

    assert ready.waits == [1, 2, 4]
    assert len(ready.opened) == 1


def test_the_page_holds_a_developer_token_and_isnt_kept_by_the_browser(ready: AppleLogin) -> None:
    pages: list[tuple[str | None, str | None, str]] = []

    def browser(url: str) -> None:
        with _connection(url) as connection:
            address = urlsplit(url)
            connection.sendall(f"GET {address.path} HTTP/1.1\r\nHost: {address.netloc}\r\n\r\n".encode())
            head, _, body = b"".join(iter(lambda: connection.recv(65536), b"")).decode().partition("\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.split("\r\n")[1:])
        assert int(headers["Content-Length"]) == len(body.encode())
        pages.append((headers.get("Content-Type"), headers.get("Cache-Control"), body))
        log_in(url)

    ready.browser(browser)
    with ready.connect():
        pass

    [(kind, caching, page)] = pages
    assert kind == "text/html; charset=utf-8"
    assert caching == "no-store"
    checked = ready.requests[0].headers["Authorization"].removeprefix("Bearer ")
    # The same key signed it, so it starts with the same header.
    assert f'developerToken: "{checked.partition(".")[0]}.' in page
    assert "DEVELOPER_TOKEN" not in page


def test_each_login_has_an_address_of_its_own(ready: AppleLogin) -> None:
    ready.browser(log_in)
    for _ in range(2):
        with ready.connect():
            pass
        ready.token_file.unlink()

    first, second = (urlsplit(url).path for url in ready.opened)
    assert first != second
    # 256 random bits, in base 64.
    assert len(first) == len(second) == len("/") + 43


def _wrong_secret(url: str) -> str:
    return url[:-1] + ("A" if url[-1] != "A" else "B")


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_wrong_secret_is_refused(ready: AppleLogin, method: str) -> None:
    replies: list[tuple[int, str]] = []

    def browser(url: str) -> None:
        root = url.rpartition("/")[0]
        wrong = (_wrong_secret(url), f"{root}/", f"{url}/")
        replies.extend(ask(address, method, USER_TOKEN.encode()) for address in wrong)

    ready.browser(browser, opens=False)
    ready.failure()

    assert [status for status, _ in replies] == [403] * 3
    assert not ready.token_file.exists()


def test_a_secret_that_isnt_ascii_is_refused(ready: AppleLogin) -> None:
    replies: list[bytes] = []

    def browser(url: str) -> None:
        with _connection(url) as connection:
            connection.sendall(f"GET /\xe9 HTTP/1.1\r\nHost: {urlsplit(url).netloc}\r\n\r\n".encode("latin-1"))
            replies.append(connection.recv(1024).split(b"\r\n")[0])

    ready.browser(browser, opens=False)
    ready.failure()

    assert replies == [b"HTTP/1.0 403 Forbidden"]


@pytest.mark.parametrize(
    ("method", "headers"),
    [
        ("GET", {"Host": "example.com"}),
        ("GET", {"Host": "127.0.0.1"}),
        ("GET", {"Host": None}),
        ("POST", {"Host": "example.com"}),
        ("POST", {"Origin": "https://example.com"}),
        ("POST", {"Origin": "http://127.0.0.1"}),
        ("POST", {"Origin": "null"}),
        ("POST", {"Origin": None}),
    ],
)
def test_a_request_for_or_from_a_wrong_address_is_refused(
    ready: AppleLogin, method: str, headers: dict[str, str | None]
) -> None:
    replies: list[tuple[int, str]] = []
    ready.browser(lambda url: replies.append(ask(url, method, USER_TOKEN.encode(), headers)), opens=False)

    ready.failure()

    assert [status for status, _ in replies] == [403]
    assert not ready.token_file.exists()


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"", {}),
        (b"two words", {}),
        (b"a-line\n", {}),
        ("\xe9".encode(), {}),
        (b"x" * 4097, {}),
        (b"x" * 10, {"Content-Length": None}),
        (b"x" * 10, {"Content-Length": "-1"}),
        (b"x" * 10, {"Content-Length": "ten"}),
        (b"x" * 10, {"Content-Length": "10000"}),
    ],
    ids=["empty", "a space", "a line break", "not ASCII", "too long", "no length", "negative", "not a number", "huge"],
)
def test_what_cant_be_a_user_token_is_refused_and_the_dj_can_try_again(
    ready: AppleLogin, body: bytes, headers: dict[str, str | None]
) -> None:
    replies: list[tuple[int, str]] = []

    def browser(url: str) -> None:
        replies.append(ask(url, "POST", body, headers))
        log_in(url)

    ready.browser(browser)
    with ready.connect():
        pass

    assert replies == [(400, "")]
    assert ready.token_file.read_text() == USER_TOKEN


def test_the_page_is_told_that_the_login_was_accepted(ready: AppleLogin) -> None:
    replies: list[tuple[int, str]] = []
    threads: list[threading.Thread] = []

    def browser(url: str) -> None:
        threads.append(threading.current_thread())
        replies.append(ask(url, "POST", USER_TOKEN.encode()))

    ready.browser(browser)
    with ready.connect():
        pass
    threads[0].join()

    assert replies == [(204, "")]


def test_the_longest_user_token_is_accepted(ready: AppleLogin) -> None:
    ready.browser(lambda url: ask(url, "POST", b"x" * 4096))

    with ready.connect():
        pass

    assert ready.token_file.read_text() == "x" * 4096


def test_reloading_the_page_says_what_to_do(ready: AppleLogin) -> None:
    replies: list[tuple[int, str]] = []
    # The page takes the secret out of the address bar, so a reload asks for this.
    ready.browser(lambda url: replies.append(ask(f"{url.rpartition('/')[0]}/")), opens=False)

    ready.failure()

    [(status, said)] = replies
    assert status == 403
    assert "run the command again" in said


def test_a_browser_command_that_stays_open_doesnt_hold_up_the_login(ready: AppleLogin) -> None:
    closed = threading.Event()
    threads: list[threading.Thread] = []

    def browser(url: str) -> None:
        threads.append(threading.current_thread())
        log_in(url)
        closed.wait(10)

    ready.browser(browser)
    with ready.connect():
        still_open = not closed.is_set()
    # So SetLedger can end while the browser is open.
    daemon = threads[0].daemon
    closed.set()
    threads[0].join()

    assert still_open
    assert daemon
    assert ready.token_file.read_text() == USER_TOKEN


def test_a_browser_command_that_stays_open_doesnt_put_off_the_time_limit(ready: AppleLogin) -> None:
    closed = threading.Event()
    threads: list[threading.Thread] = []

    def browser(_: str) -> None:
        threads.append(threading.current_thread())
        closed.wait(10)

    ready.browser(browser)
    started = time.monotonic()
    ready.failure(patience=0.2)
    took = time.monotonic() - started
    closed.set()
    threads[0].join()

    assert 0.2 <= took < 5


def test_a_login_counts_even_if_the_browser_command_then_fails(ready: AppleLogin) -> None:
    ready.browser(log_in, opens=False)

    with ready.connect():
        pass

    assert ready.token_file.read_text() == USER_TOKEN


def test_a_browser_command_that_cant_be_understood_is_reported_at_once(
    ready: AppleLogin, capfd: pytest.CaptureFixture[str]
) -> None:
    def browser(_: str) -> None:
        # As webbrowser does for a BROWSER with an unclosed quote.
        raise ValueError("No closing quotation")

    ready.browser(browser)

    assert "BROWSER" in ready.failure()
    assert capfd.readouterr() == ("", "")


def test_a_login_counts_even_if_the_page_never_gets_the_reply(
    ready: AppleLogin, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dropped(_: BaseHTTPRequestHandler) -> None:
        raise ConnectionResetError

    def browser(url: str) -> None:
        monkeypatch.setattr(BaseHTTPRequestHandler, "end_headers", dropped)
        with pytest.raises(http.client.RemoteDisconnected):
            ask(url, "POST", USER_TOKEN.encode())

    ready.browser(browser)
    started = time.monotonic()
    with ready.connect(patience=10):
        took = time.monotonic() - started

    assert took < 5
    assert ready.token_file.read_text() == USER_TOKEN


def test_ctrl_c_before_the_page_is_served_stops_a_login(ready: AppleLogin, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(_: threading.Thread) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Thread, "start", interrupted)

    with pytest.raises(KeyboardInterrupt), ready.connect():
        pass

    assert ready.opened == []


def test_a_page_that_cant_be_served_is_reported(ready: AppleLogin) -> None:
    ready.cannot_serve()

    assert "127.0.0.1" in ready.failure()
    assert ready.opened == []


def test_the_page_is_served_only_until_the_login_is_done(ready: AppleLogin) -> None:
    ready.browser(log_in)

    with ready.connect():
        _assert_not_served(ready.opened[0])


def test_a_login_thats_never_finished_is_reported(ready: AppleLogin) -> None:
    ready.browser(lambda _: None)

    ready.failure(patience=1)

    assert not ready.token_file.exists()
    _assert_not_served(ready.opened[0])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows can't send Ctrl-C to one thread")
def test_ctrl_c_stops_a_login(ready: AppleLogin) -> None:
    main = threading.main_thread().ident
    assert main is not None
    stop = threading.Timer(0.2, signal.pthread_kill, (main, signal.SIGINT))
    ready.browser(lambda _: stop.start())

    with pytest.raises(KeyboardInterrupt), ready.connect():
        pass
    stop.join()

    assert not ready.token_file.exists()
    _assert_not_served(ready.opened[0])


def test_having_no_browser_to_open_is_reported(ready: AppleLogin) -> None:
    ready.browser(lambda _: None, opens=False)

    message = ready.failure()

    assert "BROWSER" in message
    _assert_not_served(ready.opened[0])


def test_a_connection_that_sends_nothing_doesnt_hold_up_the_login(ready: AppleLogin) -> None:
    # Browsers open spare ones.
    spare: list[socket.socket] = []

    def browser(url: str) -> None:
        spare.append(_connection(url))
        log_in(url)

    ready.browser(browser)
    with ready.connect():
        pass
    spare[0].close()

    assert ready.token_file.read_text() == USER_TOKEN


def test_nothing_about_a_login_is_printed_or_logged(
    ready: AppleLogin, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    def browser(url: str) -> None:
        # A connection that's reset part way through a request.
        with _connection(url) as dropped:
            dropped.sendall(f"POST {urlsplit(url).path} HTTP/1.1\r\n".encode())
            dropped.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        # One that isn't HTTP.
        with _connection(url) as garbled:
            garbled.sendall(b"made up\r\n\r\n")
            garbled.recv(1024)
        ask(_wrong_secret(url))
        log_in(url)

    ready.browser(browser)
    with ready.connect() as library:
        library.playlists()

    assert capfd.readouterr() == ("", "")
    secrets = [urlsplit(ready.opened[0]).path[1:], USER_TOKEN, "PRIVATE KEY"]
    secrets += [request.headers["Authorization"].removeprefix("Bearer ") for request in ready.requests]
    assert not [secret for secret in secrets if secret in caplog.text]


@pytest.mark.parametrize(
    "answers", [[httpx2.Response(401)] * 4, [httpx2.Response(403)], [httpx2.Response(200)]], ids=["401", "403", "slow"]
)
def test_no_token_key_or_secret_is_in_an_error(ready: AppleLogin, answers: list[object]) -> None:
    ready.key_answers = answers
    ready.browser(lambda _: None)

    with pytest.raises(Exception) as caught, ready.connect(patience=0.2):  # noqa: PT011 - whatever it raises
        pass

    said = "".join(traceback.format_exception(caught.value))
    error: BaseException | None = caught.value
    while error is not None:
        said += f"{error!r} {vars(error)}"
        error = error.__cause__ or error.__context__
    secrets = [request.headers["Authorization"].removeprefix("Bearer ") for request in ready.requests]
    secrets += [urlsplit(url).path[1:] for url in ready.opened]
    assert secrets
    assert not [secret for secret in secrets if secret in said]
    assert "PRIVATE KEY" not in said


def test_a_caller_that_mustnt_log_in_uses_a_saved_login(ready: AppleLogin) -> None:
    ready.saved()

    with ready.connect(log_in=False) as library:
        library.playlists()

    assert ready.requests[0].headers["Music-User-Token"] == USER_TOKEN


def test_a_caller_that_mustnt_log_in_is_told_when_theres_no_saved_login(ready: AppleLogin) -> None:
    ready.failure(log_in=False)

    assert ready.requests == []
    assert ready.opened == []


@pytest.mark.parametrize("damaged", [b"", b"two words", b"\xff\xfe", b"x" * 4097])
def test_a_saved_login_that_cant_be_a_user_token_is_replaced_by_logging_in(ready: AppleLogin, damaged: bytes) -> None:
    ready.saved(damaged)
    ready.browser(log_in)

    with ready.connect():
        pass

    assert ready.token_file.read_text() == USER_TOKEN


@needs_posix_modes
def test_a_login_is_saved_where_only_the_dj_can_read_it(ready: AppleLogin) -> None:
    ready.browser(log_in)

    with ready.connect():
        pass

    assert _mode(ready.token_file) == 0o600
    assert _mode(ready.token_file.parent) == 0o700


@needs_posix_modes
def test_a_saved_login_that_others_can_read_is_made_private(ready: AppleLogin) -> None:
    token = ready.saved()
    token.chmod(0o644)
    token.parent.chmod(0o755)

    with ready.connect():
        pass

    assert _mode(token) == 0o600
    assert _mode(token.parent) == 0o700


# A symbolic link isn't followed. A hard link is the token itself as well, so it's made private before it's refused.
@pytest.mark.parametrize(("link", "mode_after"), [("symbolic", 0o644), ("hard", 0o600)])
@needs_posix_modes
def test_a_saved_login_thats_a_link_is_refused(
    ready: AppleLogin, isolated_environment: Path, link: str, mode_after: int
) -> None:
    token = ready.saved()
    elsewhere = isolated_environment / "readable-by-others"
    elsewhere.write_text(USER_TOKEN)
    elsewhere.chmod(0o644)
    token.unlink()
    if link == "symbolic":
        token.symlink_to(elsewhere)
    else:
        token.hardlink_to(elsewhere)

    message = ready.failure()

    assert str(token) in message
    assert elsewhere.read_text() == USER_TOKEN
    assert _mode(elsewhere) == mode_after
    assert ready.requests == []


@needs_posix_modes
def test_a_link_left_where_a_new_login_is_written_isnt_followed(ready: AppleLogin, isolated_environment: Path) -> None:
    elsewhere = isolated_environment / "elsewhere"
    elsewhere.write_text("made up")
    ready.token_file.parent.mkdir(parents=True)
    ready.token_file.with_suffix(".new").symlink_to(elsewhere)
    ready.browser(log_in)

    with ready.connect():
        pass

    assert elsewhere.read_text() == "made up"
    assert ready.token_file.read_text() == USER_TOKEN
    assert not ready.token_file.is_symlink()


@needs_posix_modes
def test_a_folder_others_can_write_to_is_refused(ready: AppleLogin) -> None:
    folder = ready.saved().parent
    folder.chmod(0o777)

    message = ready.failure()

    assert str(folder) in message
    assert ready.requests == []


@needs_posix_modes
def test_a_login_that_cant_be_saved_is_reported(ready: AppleLogin) -> None:
    def browser(url: str) -> None:
        ready.token_file.parent.chmod(0o500)
        log_in(url)

    ready.browser(browser)
    message = ready.failure()
    ready.token_file.parent.chmod(0o700)

    assert str(ready.token_file.parent) in message
    assert not ready.token_file.exists()
