"""The DJ's own Apple developer key: its settings, its file, and the developer tokens signed with it."""

import time
from pathlib import Path

import httpx2
import jwt
import pytest
from apple_music_json import USER_TOKEN, AppleLogin
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from setledger.apple_music import connect
from setledger.music_library import SourceError

SETTINGS = ["APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_KEY_FILE"]

PLAIN = (Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())


def test_requests_are_signed_with_the_djs_key(apple_login: AppleLogin) -> None:
    apple_login.key_settings()
    apple_login.saved()
    before = int(time.time())

    with apple_login.connect() as library:
        library.playlists()

    [request] = apple_login.requests
    token = request.headers["Authorization"].removeprefix("Bearer ")
    assert jwt.get_unverified_header(token) == {"alg": "ES256", "kid": "KEY1234567", "typ": "JWT"}
    claims = jwt.decode(token, apple_login.key.public_key(), algorithms=["ES256"])
    assert set(claims) == {"iss", "iat", "exp"}
    assert claims["iss"] == "TEAM123456"
    assert before <= claims["iat"] <= time.time()
    # Long enough for an import that stops to ask questions, and far under Apple's limit of six months.
    assert claims["exp"] - claims["iat"] == 60 * 60
    assert request.headers["Music-User-Token"] == USER_TOKEN


@pytest.mark.parametrize("unset", [True, False], ids=["unset", "empty"])
@pytest.mark.parametrize("missing", ["APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_KEY_FILE"])
def test_a_missing_setting_is_named(
    apple_login: AppleLogin, monkeypatch: pytest.MonkeyPatch, missing: str, unset: bool
) -> None:
    apple_login.key_settings()
    apple_login.saved()
    if unset:
        monkeypatch.delenv(missing)
    else:
        monkeypatch.setenv(missing, "")

    message = apple_login.failure()

    assert [name for name in SETTINGS if name in message] == [missing]
    assert apple_login.requests == []


def test_every_missing_setting_is_named_at_once(apple_login: AppleLogin) -> None:
    message = apple_login.failure()

    assert [name for name in SETTINGS if name in message] == SETTINGS


def test_a_key_given_in_place_of_its_files_path_isnt_repeated(
    apple_login: AppleLogin, monkeypatch: pytest.MonkeyPatch
) -> None:
    apple_login.key_settings()
    monkeypatch.setenv("APPLE_KEY_FILE", apple_login.key_file.read_text())

    assert "PRIVATE KEY" not in apple_login.failure()


@pytest.mark.parametrize(
    "contents",
    [
        b"",
        b"made-up-contents",
        b"\xff\xfe",
        b"-----BEGIN PRIVATE KEY-----\nbWFkZS11cA==\n-----END PRIVATE KEY-----\n",
        ec.generate_private_key(ec.SECP384R1()).private_bytes(*PLAIN),
        ed25519.Ed25519PrivateKey.generate().private_bytes(*PLAIN),
        rsa.generate_private_key(65537, 2048).private_bytes(*PLAIN),
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        ec.generate_private_key(ec.SECP256R1()).private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(b"made up")
        ),
    ],
    ids=["empty", "text", "not text", "damaged", "another curve", "Ed25519", "RSA", "public", "with a password"],
)
def test_a_file_that_isnt_an_apple_key_is_reported(apple_login: AppleLogin, contents: bytes) -> None:
    apple_login.key_settings()
    apple_login.saved()
    apple_login.key_file.write_bytes(contents)

    message = apple_login.failure()

    assert [name for name in SETTINGS if name in message] == ["APPLE_KEY_FILE"]
    assert "\n" not in message
    assert apple_login.requests == []


def test_a_proxy_setting_that_cant_be_used_is_a_source_error(
    apple_login: AppleLogin, monkeypatch: pytest.MonkeyPatch
) -> None:
    apple_login.key_settings()
    apple_login.saved()
    monkeypatch.setenv("HTTPS_PROXY", "socks5://dj:made-up-password@127.0.0.1:1")

    with pytest.raises(SourceError) as error, connect(log_in=True):
        pass

    assert "proxy setting can't be used" in str(error.value)
    assert "made-up-password" not in str(error.value)


def test_a_key_apple_refuses_is_tried_three_more_times_and_the_browser_stays_closed(apple_login: AppleLogin) -> None:
    apple_login.key_settings()
    apple_login.key_answers = [httpx2.Response(401)] * 4

    message = apple_login.failure()

    assert [name for name in SETTINGS if name in message] == SETTINGS
    assert [request.url.path for request in apple_login.requests] == ["/v1/test"] * 4
    assert apple_login.waits == [1, 2, 4]
    sent = {request.headers["Authorization"] for request in apple_login.requests}
    assert len(sent) == 4, "each try has a newly signed token"
    assert not any("Music-User-Token" in request.headers for request in apple_login.requests)
    assert apple_login.opened == []


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (httpx2.Response(403), "returned 403"),
        (httpx2.ConnectError("made up"), "couldn't connect"),
    ],
)
def test_a_key_that_cant_be_checked_isnt_blamed(apple_login: AppleLogin, answer: object, said: str) -> None:
    apple_login.key_settings()
    apple_login.key_answers = [answer] * 3

    message = apple_login.failure()

    assert said in message
    assert not [name for name in SETTINGS if name in message]
    assert apple_login.waits == []
    assert apple_login.opened == []


def test_a_key_file_is_never_copied(apple_login: AppleLogin, isolated_environment: Path) -> None:
    apple_login.key_settings()
    apple_login.saved()

    with apple_login.connect() as library:
        library.playlists()

    token = apple_login.requests[0].headers["Authorization"].removeprefix("Bearer ")
    for path in isolated_environment.rglob("*"):
        if path.is_file() and path != apple_login.key_file:
            assert "PRIVATE KEY" not in path.read_text()
            assert token not in path.read_text()
