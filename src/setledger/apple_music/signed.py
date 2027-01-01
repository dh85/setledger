"""Apple's API, read with the DJ's developer key."""

import math
from collections.abc import Callable, Mapping
from http import HTTPStatus

from setledger.apple_music.key import DeveloperKey
from setledger.json_api import JsonApi, NotJson, RateLimited, ReadFailed, Refused
from setledger.music_library import SourceError

# How long to wait before each new try of a request refused with a 401, in seconds. Apple sometimes refuses a good key.
_PAUSES = (1, 2, 4)


class SignedApi:
    """Apple's API for the length of a run. Each request has a developer token, which is signed again after a 401."""

    def __init__(self, api: JsonApi, key: DeveloperKey, wait: Callable[[float], None]) -> None:
        self._api = api
        self._key = key
        self._wait = wait
        self._developer_token = key.token()

    def new_token(self) -> str:
        """A newly signed developer token, which later requests have too."""
        self._developer_token = self._key.token()
        return self._developer_token

    def read(self, link: str, headers: Mapping[str, str] | None = None) -> object:
        """What JsonApi.read gives. A 401 is raised only once new tries, each with a new token, have got one too."""
        for pause in _PAUSES:
            try:
                return self._read_once(link, headers)
            except Refused as error:
                if error.status != HTTPStatus.UNAUTHORIZED:
                    raise
            self._wait(pause)
            self.new_token()
        return self._read_once(link, headers)

    def check_key(self) -> None:
        """Ask Apple whether it accepts the key, with nothing of the DJ's login. Raises a SourceError unless it does."""
        try:
            self.read("/v1/test")
        except NotJson:
            # Apple documents only that the request succeeds, not what it sends.
            return
        except ReadFailed as error:
            if isinstance(error, Refused) and error.status == HTTPStatus.UNAUTHORIZED:
                raise SourceError(
                    "Apple Music doesn't accept your developer key: check APPLE_TEAM_ID, APPLE_KEY_ID and APPLE_KEY_FILE"
                ) from error
            raise source_error(error) from error

    def _read_once(self, link: str, headers: Mapping[str, str] | None) -> object:
        return self._api.read(link, {"Authorization": f"Bearer {self._developer_token}", **(headers or {})})


def source_error(error: ReadFailed) -> SourceError:
    """What to tell the DJ about a failed read that neither their key nor their login explains."""
    if isinstance(error, RateLimited):
        return SourceError(f"Apple Music is getting too many requests: try again {_after(error.wait)}")
    if isinstance(error, Refused):
        return SourceError(f"Apple Music: {error}")
    return SourceError(f"could not reach Apple Music: {error}")


def _after(wait: int | None) -> str:
    """When to try again after the wait Apple asked for, in seconds. A wait in minutes is rounded up."""
    if not wait:
        return "later"
    if wait == 1:
        return "in 1 second"
    return f"in {wait} seconds" if wait < 120 else f"in {math.ceil(wait / 60)} minutes"
