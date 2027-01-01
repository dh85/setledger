"""The DJ's own Apple developer key, and the developer tokens signed with it. The only module that imports PyJWT."""

import contextlib
import os
import time
from pathlib import Path

import jwt

from setledger.music_library import SourceError

_SETTINGS = ("APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_KEY_FILE")

# How long a developer token lasts, in seconds. Apple allows six months, but each run signs its own.
_LIFETIME = 60 * 60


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
    missing = [setting for setting in _SETTINGS if not os.environ.get(setting)]
    if missing:
        raise SourceError(f"set {', '.join(missing)} to your Apple developer key's details")
    team_id, key_id, file = (os.environ[setting] for setting in _SETTINGS)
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
