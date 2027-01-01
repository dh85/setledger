"""Exactly what the DJ is told when Apple refuses a request and it can't be put right in the same run."""

import httpx2
import pytest
from apple_music_json import PLAYLISTS, AppleLogin, log_in

from setledger.music_library import SourceError

UNAUTHORIZED = [httpx2.Response(401)] * 4
FORBIDDEN = httpx2.Response(403)


def _said(login: AppleLogin, *answers: httpx2.Response, log_in: bool = True) -> str:
    """What the DJ is told when Apple answers the request for their playlists with these."""
    login.key_settings()
    login.saved()
    login.apple.answers[PLAYLISTS] = list(answers)
    with login.connect(log_in=log_in) as library, pytest.raises(SourceError) as error:
        library.playlists()
    return str(error.value)


def test_a_refused_key(apple_login: AppleLogin) -> None:
    apple_login.key_answers = list(UNAUTHORIZED)

    said = "Apple Music doesn't accept your developer key: check APPLE_TEAM_ID, APPLE_KEY_ID and APPLE_KEY_FILE"
    assert _said(apple_login, *UNAUTHORIZED) == said


@pytest.mark.parametrize(
    ("log_in", "advice"), [(True, "run the command again to log in"), (False, "log in from the terminal")]
)
def test_a_refused_login_or_no_subscription(apple_login: AppleLogin, log_in: bool, advice: str) -> None:
    said = f"Apple Music doesn't accept your login: {advice}, and check your Apple Music subscription"
    assert _said(apple_login, *UNAUTHORIZED, log_in=log_in) == said


@pytest.mark.allow_hosts(["127.0.0.1"])  # The login page is served on this machine.
def test_a_new_login_refused_with_a_403(apple_login: AppleLogin) -> None:
    apple_login.browser(log_in)

    said = "Apple Music refuses your new login: open Apple Music, accept its privacy notice and try again"
    assert _said(apple_login, FORBIDDEN, FORBIDDEN) == said


def test_a_403_where_logging_in_isnt_allowed(apple_login: AppleLogin) -> None:
    said = "Apple Music doesn't accept your login: log in from the terminal"
    assert _said(apple_login, FORBIDDEN, log_in=False) == said


@pytest.mark.parametrize(
    ("retry_after", "advice"),
    [
        (None, "later"),
        # A wait this short is reported once it's been tried twice.
        ("0", "later"),
        ("1", "in 1 second"),
        ("2", "in 2 seconds"),
        ("11", "in 11 seconds"),
        ("119", "in 119 seconds"),
        ("120", "in 2 minutes"),
        ("121", "in 3 minutes"),
        ("7200", "in 120 minutes"),
    ],
)
def test_a_rate_limit(apple_login: AppleLogin, retry_after: str | None, advice: str) -> None:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    limited = httpx2.Response(429, headers=headers)

    said = f"Apple Music is getting too many requests: try again {advice}"
    assert _said(apple_login, limited, limited, limited) == said


def test_a_rate_limit_on_checking_the_key(apple_login: AppleLogin) -> None:
    apple_login.key_answers = [httpx2.Response(429, headers={"Retry-After": "60"})]

    said = "Apple Music is getting too many requests: try again in 60 seconds"
    assert _said(apple_login, *UNAUTHORIZED) == said
