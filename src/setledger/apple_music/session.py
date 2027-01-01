"""Reading Apple's API as the DJ, for the length of a run."""

from http import HTTPStatus

from setledger.apple_music.login import forget_login, new_login, saved_login
from setledger.apple_music.signed import SignedApi
from setledger.json_api import Refused
from setledger.music_library import SourceError


class Session:
    """The DJ logged in: with their saved login or, when there's none or Apple refuses it, with a new one.

    They log in at most once a run. A SourceError says what to do when they aren't logged in, and can't be.
    """

    def __init__(self, api: SignedApi, *, log_in: bool, patience: float) -> None:
        self._api = api
        self._may_log_in = log_in
        self._patience = patience
        saved = saved_login()
        if saved is None and not log_in:
            raise SourceError("there's no saved login to Apple Music: log in from the terminal first")
        self._new = saved is None
        self._user_token = new_login(api, patience) if saved is None else saved

    def read(self, link: str) -> object:
        """What JsonApi.read gives for the DJ. Raises a SourceError when Apple goes on refusing their key or login."""
        try:
            return self._read_once(link)
        except Refused as error:
            if error.status != HTTPStatus.FORBIDDEN:
                raise
            if self._new:
                raise SourceError(
                    "Apple Music refuses your new login: open Apple Music, accept its privacy notice and try again"
                ) from error
            if not self._may_log_in:
                raise SourceError("Apple Music doesn't accept your login: log in from the terminal") from error
        self._user_token = new_login(self._api, self._patience)
        self._new = True
        return self.read(link)

    def _read_once(self, link: str) -> object:
        try:
            return self._api.read(link, {"Music-User-Token": self._user_token})
        except Refused as error:
            if error.status != HTTPStatus.UNAUTHORIZED:
                raise
            self._api.check_key()
            # Kept, it would be used at every later run, and refused.
            forget_login(self._user_token)
            advice = "run the command again to log in" if self._may_log_in else "log in from the terminal"
            raise SourceError(
                f"Apple Music doesn't accept your login: {advice}, and check your Apple Music subscription"
            ) from error
