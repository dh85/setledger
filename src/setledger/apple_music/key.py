"""The DJ's own Apple developer key, and the developer tokens signed with it. The only module that imports PyJWT."""

import contextlib
import os
import time
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path

import jwt

from setledger.json_api import JsonApi, NotJson, ReadFailed, Refused
from setledger.music_library import SourceError

_SETTINGS = ("APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_KEY_FILE")

# How long a developer token lasts, in seconds. Apple allows six months, but each run signs its own.
_LIFETIME = 60 * 60

# How long to wait before each new try of a refused key, in seconds. Apple sometimes refuses a good one.
_PAUSES = (1, 2, 4)


class DeveloperKey:
    """A key that's been shown to sign. None of its parts is ever in an error."""

    def __init__(self, team_id: str, key_id: str, pem: bytes) -> None:
        self._team_id = team_id
        self._key_id = key_id
        self._pem = pem

    def token(self) -> str:
        """A newly signed developer token."""
        now = int(time.time())
        claims = {"iss": self._team_id, "iat": now, "exp": now + _LIFETIME}
        return jwt.encode(claims, self._pem, algorithm="ES256", headers={"kid": self._key_id})


def developer_key() -> DeveloperKey:
    """The key that the DJ's settings name."""
    team_id, key_id, file = (os.environ.get(setting, "") for setting in _SETTINGS)
    missing = [setting for setting, value in zip(_SETTINGS, (team_id, key_id, file), strict=True) if not value]
    if missing:
        raise SourceError(f"set {', '.join(missing)} to your Apple developer key's details")
    try:
        pem = Path(file).read_bytes()
    except OSError as error:
        reason = error.strerror
    else:
        key = DeveloperKey(team_id, key_id, pem)
        # PyJWT and the library under it raise many kinds of error for a file that isn't a key, so all of them count.
        with contextlib.suppress(Exception):
            key.token()
            return key
        raise SourceError("the file that APPLE_KEY_FILE names isn't an Apple developer key (.p8)")
    # Raised out here so that it doesn't carry the file's name: the DJ may have set the key itself in its place.
    raise SourceError(f"could not read the key file that APPLE_KEY_FILE names: {reason}")


def check_key(key: DeveloperKey, api: JsonApi, wait: Callable[[float], None]) -> None:
    """Ask Apple whether it accepts the key, with nothing of the DJ's login. Raises a SourceError unless it does."""
    for pause in _PAUSES:
        if _accepted(key, api):
            return
        wait(pause)
    if not _accepted(key, api):
        raise SourceError(
            "Apple Music doesn't accept your developer key: check APPLE_TEAM_ID, APPLE_KEY_ID and APPLE_KEY_FILE"
        )


def _accepted(key: DeveloperKey, api: JsonApi) -> bool:
    try:
        api.read("/v1/test", {"Authorization": f"Bearer {key.token()}"})
    except NotJson:
        # Apple documents only that the request succeeds, not what it sends.
        return True
    except Refused as error:
        if error.status == HTTPStatus.UNAUTHORIZED:
            return False
        raise SourceError(f"Apple Music: {error}") from error
    except ReadFailed as error:
        raise SourceError(f"could not reach Apple Music: {error}") from error
    return True
