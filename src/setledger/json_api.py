"""Reads JSON from one provider's API over HTTPS. The only module that imports httpx2, and it knows no provider."""

import contextlib
import logging
import re
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from enum import Enum
from http import HTTPStatus
from typing import Self

import httpx2

# Off unless something turns DEBUG on for it.
_log = logging.getLogger(__name__)

# HTTPX2 logs whole URLs, and the library under it logs headers. Neither may reach a log, even with every log turned on.
for _library in ("httpx2", "httpcore2"):
    logging.getLogger(_library).setLevel(logging.CRITICAL + 1)

# In seconds. It limits connecting and each wait for more of the reply, not the whole reply.
_TIMEOUT = 10

# How long to wait before each retry, in seconds, unless a rate limit asks for its own wait.
_PAUSES = (1, 2)

_PASSING = {HTTPStatus.BAD_GATEWAY, HTTPStatus.SERVICE_UNAVAILABLE, HTTPStatus.GATEWAY_TIMEOUT}

# The longest wait a rate limit can ask for that's waited out, in seconds.
_LONGEST_WAIT = 10

# HTTP's format for a date, always in GMT.
_HTTP_DATE = "%a, %d %b %Y %H:%M:%S GMT"


class ReadFailed(Exception):
    """A read failed, or none can be made. The message never holds a header, a query string or a body, so it's safe to show."""


class ProxyUnusable(ReadFailed):
    """The proxy the system is set to use can't be, so there's no reading anything. Raised on making a JsonApi."""


class LinkRefused(ReadFailed):
    """The link leads somewhere other than the provider's API, so nothing was sent."""


class NoReply(ReadFailed):
    """The provider couldn't be reached, or its reply was lost, timed out or couldn't be read."""


class Refused(ReadFailed):
    """The provider answered with a status that isn't a success. A redirect is one too, as it isn't followed."""

    def __init__(self, path: str, status: int) -> None:
        super().__init__(f"GET {path} returned {status}")
        self.status = status


class RateLimited(Refused):
    """The provider is limiting requests, and the wait it asks for is too long, unknown or already tried."""

    def __init__(self, path: str, status: int, wait: int | None) -> None:
        super().__init__(path, status)
        self.wait = wait
        """The wait the provider asked for, in seconds. None when it gave none."""


class NotJson(ReadFailed):
    """The provider answered with something that isn't JSON."""


class _Failure(Enum):
    """Why a request got no reply. HTTPX2's own errors aren't kept: they hold the request, with its headers."""

    NOT_CONNECTED = "couldn't connect"
    LOST = "connection lost"
    TIMED_OUT = "timed out"
    UNUSABLE = "failed"


class JsonApi:
    """One provider's API. It sends one request at a time, all through the same pool of connections.

    Use it as a context manager for the length of the run, which closes the connections at the end.
    """

    def __init__(
        self,
        host: str,
        *,
        transport: httpx2.BaseTransport | None = None,
        wait: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._root = httpx2.URL(f"https://{host}/")
        self._wait = wait
        self._clock = clock
        self._client = _client(transport)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._client.close()

    def read(self, link: str, headers: Mapping[str, str]) -> object:
        """The JSON at a link, which is a full URL or a path within the API. Raises a ReadFailed when there's none."""
        url = self._within(link)
        if url is None:
            raise LinkRefused(f"refused a link that leads outside https://{self._root.host}")
        reply = self._send(url, headers, retry=0)
        for retry, pause in enumerate(_PAUSES, start=1):
            wait = _wait_before_retry(reply, pause)
            if wait is None:
                break
            self._wait(wait)
            reply = self._send(url, headers, retry)
        return _content(_path(url), reply)

    def _within(self, link: str) -> httpx2.URL | None:
        """The link's full URL, or None when it isn't a link into the provider's API."""
        try:
            url = self._root.join(link)
        except httpx2.InvalidURL, ValueError:
            return None
        same = (url.scheme, url.host, url.port, url.userinfo) == ("https", self._root.host, None, b"")
        return url if same else None

    def _send(self, url: httpx2.URL, headers: Mapping[str, str], retry: int) -> httpx2.Response | _Failure:
        started = self._clock()
        reply = self._reply(url, headers)
        status = reply.value if isinstance(reply, _Failure) else reply.status_code
        _log.debug("GET %s %s %.2fs retry %d", _path(url), status, self._clock() - started, retry)
        return reply

    def _reply(self, url: httpx2.URL, headers: Mapping[str, str]) -> httpx2.Response | _Failure:
        try:
            return self._client.get(url, headers=headers)
        except httpx2.TimeoutException:
            return _Failure.TIMED_OUT
        except httpx2.ConnectError:
            return _Failure.NOT_CONNECTED
        except httpx2.NetworkError, httpx2.RemoteProtocolError:
            return _Failure.LOST
        except httpx2.RequestError, UnicodeEncodeError:
            # A header that isn't ASCII can't be sent, and the error for it holds the header's value.
            return _Failure.UNUSABLE


def _client(transport: httpx2.BaseTransport | None) -> httpx2.Client:
    # HTTPX2 reads the system's proxy settings here. Each of these is a proxy it can't use: a SOCKS one, a kind it
    # doesn't know, or one that isn't a URL.
    with contextlib.suppress(ImportError, ValueError, httpx2.InvalidURL):
        return httpx2.Client(transport=transport, timeout=_TIMEOUT)
    # Raised out here so that it doesn't carry HTTPX2's error, which can hold the proxy's URL, and so its password.
    raise ProxyUnusable("the proxy setting can't be used: check HTTPS_PROXY, HTTP_PROXY and ALL_PROXY")


def _path(url: httpx2.URL) -> str:
    """The URL's path, still percent-encoded so that it stays on one line, without the query string."""
    return url.raw_path.partition(b"?")[0].decode("ascii")


def _wait_before_retry(reply: httpx2.Response | _Failure, pause: int) -> int | None:
    """How long to wait before trying again, in seconds, or None when there's no use in trying."""
    if isinstance(reply, _Failure):
        return None if reply is _Failure.UNUSABLE else pause
    if reply.status_code == HTTPStatus.TOO_MANY_REQUESTS:
        asked = _wait_asked_for(reply)
        return asked if asked is not None and asked <= _LONGEST_WAIT else None
    return pause if reply.status_code in _PASSING else None


def _wait_asked_for(reply: httpx2.Response) -> int | None:
    """The wait a rate limit asks for, in seconds, or None when it doesn't clearly give one."""
    try:
        asked = reply.headers["Retry-After"]
        if re.fullmatch(r"[0-9]{1,9}", asked):
            return int(asked)
        # It can also be the time to try again, which only the provider's own clock can be compared with.
        until = datetime.strptime(asked, _HTTP_DATE)
        now = datetime.strptime(reply.headers["Date"], _HTTP_DATE)
    except KeyError, ValueError:
        return None
    return max(0, int((until - now).total_seconds()))


def _content(path: str, reply: httpx2.Response | _Failure) -> object:
    if isinstance(reply, _Failure):
        raise NoReply(f"GET {path} got no reply: {reply.value}")
    if reply.status_code == HTTPStatus.TOO_MANY_REQUESTS:
        raise RateLimited(path, reply.status_code, _wait_asked_for(reply))
    if not reply.is_success:
        raise Refused(path, reply.status_code)
    try:
        return reply.json()
    except ValueError, RecursionError:
        pass
    # Raised out here so that it doesn't carry the parser's error, which holds the whole body.
    raise NotJson(f"GET {path} didn't return JSON")
