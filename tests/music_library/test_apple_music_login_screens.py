"""Exactly what the DJ is told when their key or their login to Apple Music is no use."""

from collections.abc import Callable

import httpx2
import pytest
from apple_music_json import AppleLogin, log_in
from support import needs_posix_modes

# The login page is served on this machine.
pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])


def _damaged_key(login: AppleLogin) -> None:
    login.key_file.write_text("made up")


def _key_refused(login: AppleLogin) -> None:
    login.key_answers = [httpx2.Response(401)] * 4


def _key_check_refused(login: AppleLogin) -> None:
    login.key_answers = [httpx2.Response(403)]


def _not_reached(login: AppleLogin) -> None:
    login.key_answers = [httpx2.ConnectError("made up")] * 3


def _no_browser(login: AppleLogin) -> None:
    login.browser(lambda _: None, opens=False)


@pytest.mark.parametrize(
    ("arrange", "said"),
    [
        (
            lambda login: login.key_file.unlink(),
            "could not read the key file that APPLE_KEY_FILE names: No such file or directory",
        ),
        (_damaged_key, "the file that APPLE_KEY_FILE names isn't an Apple developer key (.p8)"),
        (
            _key_refused,
            "Apple Music doesn't accept your developer key: check APPLE_TEAM_ID, APPLE_KEY_ID and APPLE_KEY_FILE",
        ),
        (_key_check_refused, "Apple Music: GET /v1/test returned 403"),
        (_not_reached, "could not reach Apple Music: GET /v1/test got no reply: couldn't connect"),
        (
            _no_browser,
            "couldn't open a browser to log in to Apple Music: set BROWSER to the command that opens yours, and try again",
        ),
        (
            lambda login: login.cannot_serve(),
            "could not serve the Apple Music login page on 127.0.0.1: Operation not permitted",
        ),
    ],
)
def test_why_a_login_failed(apple_login: AppleLogin, arrange: Callable[[AppleLogin], None], said: str) -> None:
    apple_login.key_settings()
    arrange(apple_login)

    assert apple_login.failure() == said


def test_a_login_thats_never_finished(apple_login: AppleLogin) -> None:
    apple_login.key_settings()
    apple_login.browser(lambda _: None)

    said = "the Apple Music login wasn't finished in time: run the command again to log in"
    assert apple_login.failure(patience=0.2) == said


def test_missing_settings(apple_login: AppleLogin) -> None:
    said = "set APPLE_TEAM_ID, APPLE_KEY_ID, APPLE_KEY_FILE to your Apple developer key's details"

    assert apple_login.failure() == said


def test_no_saved_login_where_logging_in_isnt_allowed(apple_login: AppleLogin) -> None:
    apple_login.key_settings()

    said = "there's no saved login to Apple Music: log in from the terminal first"
    assert apple_login.failure(log_in=False) == said


@needs_posix_modes
def test_a_saved_login_thats_a_link(apple_login: AppleLogin) -> None:
    apple_login.key_settings()
    token = apple_login.saved()
    token.unlink()
    token.symlink_to(apple_login.key_file)

    said = f"could not keep the Apple Music login private: {token} is a link to another file"
    assert apple_login.failure() == said


@needs_posix_modes
def test_a_login_that_cant_be_saved(apple_login: AppleLogin) -> None:
    apple_login.key_settings()
    folder = apple_login.token_file.parent

    def browser(url: str) -> None:
        folder.chmod(0o500)
        log_in(url)

    apple_login.browser(browser)
    message = apple_login.failure()
    folder.chmod(0o700)

    new = apple_login.token_file.with_suffix(".new")
    assert message == f"could not keep the Apple Music login private: {new}: Permission denied"
