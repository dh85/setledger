"""Reading JSON from a provider's API, over a made-up network."""

import logging
import re
import traceback
from collections.abc import Callable

import httpx2
import pytest

from setledger.json_api import JsonApi, LinkRefused, NoReply, NotJson, ProxyUnusable, RateLimited, ReadFailed, Refused

HOST = "api.example.com"


class Network:
    """A made-up network that gives each request the next reply. The last reply is given again once they run out."""

    def __init__(self, *replies: httpx2.Response | Exception) -> None:
        self._replies = replies
        self.requests: list[httpx2.Request] = []
        self.waits: list[float] = []

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        reply = self._replies[min(len(self.requests), len(self._replies) - 1)]
        self.requests.append(request)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def api(self, clock: Callable[[], float] = lambda: 0.0) -> JsonApi:
        return JsonApi(HOST, transport=httpx2.MockTransport(self._answer), wait=self.waits.append, clock=clock)


def test_a_read_gives_the_json_the_provider_sent() -> None:
    network = Network(httpx2.Response(200, json={"data": [1]}))

    found = network.api().read("/v1/playlists?limit=100", {"Authorization": "Bearer made-up"})

    assert found == {"data": [1]}
    [request] = network.requests
    assert request.method == "GET"
    assert str(request.url) == f"https://{HOST}/v1/playlists?limit=100"
    assert request.headers["Authorization"] == "Bearer made-up"


@pytest.mark.parametrize(
    "link", ["v1/next", "/v1/next", f"https://{HOST}/v1/next", f"HTTPS://{HOST.upper()}:443/v1/next"]
)
def test_a_link_within_the_providers_api_is_followed(link: str) -> None:
    network = Network(httpx2.Response(200, json=[]))

    network.api().read(link, {})

    assert [str(request.url) for request in network.requests] == [f"https://{HOST}/v1/next"]


@pytest.mark.parametrize(
    "link",
    [
        "https://elsewhere.example.com/v1/next",
        "//elsewhere.example.com/v1/next",
        f"https://{HOST}.elsewhere.example.com/v1/next",
        f"https://{HOST}@elsewhere.example.com/v1/next",
        f"https://someone:secret@{HOST}/v1/next",
        f"http://{HOST}/v1/next",
        f"https://{HOST}:8443/v1/next",
        "file:///v1/next",
        "https://[",
        "https://example.com:port/",
        "/v1/\x00",
        "/v1/\ud800",
    ],
)
def test_a_link_that_leads_anywhere_else_is_refused_before_anything_is_sent(link: str) -> None:
    network = Network(httpx2.Response(200, json=[]))

    with pytest.raises(LinkRefused, match=re.escape(HOST)):
        network.api().read(link, {})

    assert network.requests == []


@pytest.mark.parametrize("status", [301, 302, 307, 400, 401, 403, 404, 500, 501])
def test_a_refusal_is_reported_with_its_status_and_not_retried(status: int) -> None:
    network = Network(httpx2.Response(status, headers={"Location": f"https://{HOST}/elsewhere"}, json=[]))

    with pytest.raises(Refused) as error:
        network.api().read("/v1/next", {})

    assert error.value.status == status
    assert len(network.requests) == 1
    assert network.waits == []


def test_a_reply_that_isnt_json_is_reported() -> None:
    network = Network(httpx2.Response(200, text="<html>"))

    with pytest.raises(NotJson):
        network.api().read("/v1/next", {})


def test_json_nested_too_deeply_to_read_is_reported() -> None:
    network = Network(httpx2.Response(200, content=b"[" * 200_000))

    with pytest.raises(NotJson):
        network.api().read("/v1/next", {})


def test_a_header_that_cant_be_sent_is_reported_without_its_value() -> None:
    network = Network(OK)

    with pytest.raises(NoReply) as error:
        network.api().read("/v1/next", {"Authorization": f"Bearer {SECRET}é"})

    assert SECRET not in _everything_in(error.value)
    assert network.requests == []
    assert network.waits == []


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        (httpx2.Response(404), "404"),
        (httpx2.Response(429), "429"),
        (httpx2.Response(200, text="<html>"), "JSON"),
        (httpx2.ReadTimeout("made up"), "timed out"),
        (httpx2.ReadError("made up"), "connection lost"),
        (httpx2.ConnectError("made up"), "couldn't connect"),
    ],
)
def test_a_failure_says_which_path_failed_and_how(reply: httpx2.Response | Exception, said: str) -> None:
    with pytest.raises(ReadFailed) as error:
        Network(reply).api().read("/v1/next?page=2", {})

    assert "/v1/next " in str(error.value)
    assert said in str(error.value)


OK = httpx2.Response(200, json="read")

# What a retry can put right.
PASSING_PROBLEMS = {
    "no connection": httpx2.ConnectError("made up"),
    "connection lost while reading": httpx2.ReadError("made up"),
    "connection closed without a reply": httpx2.RemoteProtocolError("made up"),
    "timed out connecting": httpx2.ConnectTimeout("made up"),
    "timed out reading": httpx2.ReadTimeout("made up"),
    "502": httpx2.Response(502),
    "503": httpx2.Response(503),
    "504": httpx2.Response(504),
}
passing_problems = pytest.mark.parametrize("problem", PASSING_PROBLEMS.values(), ids=PASSING_PROBLEMS.keys())


def _rate_limited(retry_after: str | None, **headers: str) -> httpx2.Response:
    return httpx2.Response(429, headers=headers if retry_after is None else {"Retry-After": retry_after, **headers})


def test_every_request_has_a_10_second_timeout() -> None:
    network = Network(httpx2.Response(503), OK)

    network.api().read("/v1/next", {})

    timeouts = [request.extensions["timeout"] for request in network.requests]
    assert timeouts == [{"connect": 10, "read": 10, "write": 10, "pool": 10}] * 2


@passing_problems
def test_a_passing_problem_is_retried_twice_after_a_short_wait(problem: httpx2.Response | Exception) -> None:
    network = Network(problem, problem, OK)

    assert network.api().read("/v1/next?page=2", {"Authorization": "Bearer made-up"}) == "read"

    assert [str(request.url) for request in network.requests] == [f"https://{HOST}/v1/next?page=2"] * 3
    assert [request.headers["Authorization"] for request in network.requests] == ["Bearer made-up"] * 3
    assert network.waits == [1, 2]


@passing_problems
def test_a_problem_that_doesnt_pass_is_reported_after_two_retries(problem: httpx2.Response | Exception) -> None:
    network = Network(problem)

    with pytest.raises(NoReply if isinstance(problem, Exception) else Refused):
        network.api().read("/v1/next", {})

    assert len(network.requests) == 3
    assert network.waits == [1, 2]


@pytest.mark.parametrize("problem", [httpx2.LocalProtocolError("made up"), httpx2.DecodingError("made up")])
def test_a_failure_a_retry_cant_put_right_is_reported_at_once(problem: Exception) -> None:
    network = Network(problem)

    with pytest.raises(NoReply):
        network.api().read("/v1/next", {})

    assert len(network.requests) == 1


def test_each_read_has_its_own_retries() -> None:
    lost = httpx2.ReadError("made up")
    network = Network(lost, lost, OK, lost, lost, OK)
    api = network.api()

    assert [api.read("/v1/first", {}), api.read("/v1/second", {})] == ["read", "read"]


@pytest.mark.parametrize("asked", [0, 1, 10])
def test_a_rate_limit_is_waited_out_when_asked_for_10_seconds_or_less(asked: int) -> None:
    network = Network(_rate_limited(str(asked)), OK)

    assert network.api().read("/v1/next", {}) == "read"

    assert network.waits == [asked]


def test_a_longer_rate_limit_is_reported_with_the_wait_asked_for() -> None:
    network = Network(_rate_limited("11"), OK)

    with pytest.raises(RateLimited) as error:
        network.api().read("/v1/next", {})

    assert (error.value.status, error.value.wait) == (429, 11)
    assert len(network.requests) == 1
    assert network.waits == []


@pytest.mark.parametrize("retry_after", [None, "", "soon", "-1", "1.5", "٣", "9" * 5000])
def test_a_rate_limit_that_asks_for_no_clear_wait_is_reported_as_giving_none(retry_after: str | None) -> None:
    raw = [] if retry_after is None else [(b"Retry-After", retry_after.encode())]
    network = Network(httpx2.Response(429, headers=raw), OK)

    with pytest.raises(RateLimited) as error:
        network.api().read("/v1/next", {})

    assert error.value.wait is None
    assert network.waits == []


def test_a_rate_limit_wait_counts_as_a_retry() -> None:
    network = Network(_rate_limited("3"), httpx2.Response(503), _rate_limited("4"), OK)

    with pytest.raises(RateLimited) as error:
        network.api().read("/v1/next", {})

    assert error.value.wait == 4
    assert len(network.requests) == 3
    assert network.waits == [3, 2]


# HTTP lets a provider name the time to try again instead. It's compared with the provider's own clock, in Date.
NOW = "Thu, 31 Dec 2026 23:59:58 GMT"


@pytest.mark.parametrize(
    ("until", "asked"),
    [("Fri, 01 Jan 2027 00:00:05 GMT", 7), (NOW, 0), ("Thu, 31 Dec 2026 23:59:00 GMT", 0)],
)
def test_a_rate_limit_until_a_time_soon_is_waited_out(until: str, asked: int) -> None:
    network = Network(_rate_limited(until, Date=NOW), OK)

    assert network.api().read("/v1/next", {}) == "read"

    assert network.waits == [asked]


def test_a_rate_limit_until_a_later_time_is_reported_with_the_wait() -> None:
    network = Network(_rate_limited("Sat, 02 Jan 2027 00:00:00 GMT", Date=NOW))

    with pytest.raises(RateLimited) as error:
        network.api().read("/v1/next", {})

    assert error.value.wait == 24 * 60 * 60 + 2


def test_a_rate_limit_until_a_time_gives_no_wait_when_the_reply_isnt_dated() -> None:
    network = Network(_rate_limited("Fri, 01 Jan 2027 00:00:05 GMT"))

    with pytest.raises(RateLimited) as error:
        network.api().read("/v1/next", {})

    assert error.value.wait is None


def test_nothing_is_logged_by_default(caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]) -> None:
    Network(httpx2.Response(503), OK).api().read("/v1/next", {})

    assert caplog.records == []
    assert capfd.readouterr() == ("", "")


def test_the_log_gives_each_requests_method_path_status_time_and_retry_number(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    ticks = iter([100, 100.25, 200, 210, 300, 301.5])
    network = Network(httpx2.Response(503), httpx2.ReadTimeout("made up"), OK)

    network.api(clock=lambda: next(ticks)).read("/v1/a%0Ab?page=2", {})

    assert caplog.messages == [
        "GET /v1/a%0Ab 503 0.25s retry 0",
        "GET /v1/a%0Ab timed out 10.00s retry 1",
        "GET /v1/a%0Ab 200 1.50s retry 2",
    ]


SECRET = "made-up-secret"

# Each is a reply to a read whose link and headers hold the secret, and holds it too.
LEAKY_REPLIES = {
    "success": httpx2.Response(200, headers={"X-Secret": SECRET}, json=SECRET),
    "not JSON": httpx2.Response(200, text=f"<html>{SECRET}"),
    "not text": httpx2.Response(200, content=b"\xff\xfe\xfd" + SECRET.encode()),
    "refused": httpx2.Response(401, headers={"WWW-Authenticate": SECRET}, text=SECRET),
    "redirect": httpx2.Response(302, headers={"Location": f"https://{HOST}/?token={SECRET}"}, text=SECRET),
    "rate limited": httpx2.Response(429, headers={"Retry-After": SECRET}, text=SECRET),
    "server problem": httpx2.Response(503, text=SECRET),
    "connection lost": httpx2.ReadError(SECRET),
    "timed out": httpx2.ReadTimeout(SECRET),
    "bad header": httpx2.LocalProtocolError(f"Illegal header value b'{SECRET}'"),
}


def _everything_in(error: BaseException | None) -> str:
    """All that an error and those it came from say, even those a traceback would leave out."""
    said = ""
    while error is not None:
        said += "".join(traceback.format_exception(error, chain=False)) + repr(error) + repr(vars(error))
        error = error.__cause__ or error.__context__
    return said


@pytest.mark.parametrize("reply", LEAKY_REPLIES.values(), ids=LEAKY_REPLIES.keys())
@pytest.mark.parametrize(
    "link", [f"/v1/next?token={SECRET}?{SECRET}", f"https://{SECRET}.example.com/{SECRET}?{SECRET}"]
)
def test_no_token_header_query_string_or_body_reaches_a_log_or_an_error(
    reply: httpx2.Response | Exception, link: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    failure = None

    try:
        Network(reply).api().read(link, {"Authorization": f"Bearer {SECRET}"})
    except ReadFailed as error:
        failure = error

    assert SECRET not in caplog.text
    assert SECRET not in _everything_in(failure)


@pytest.mark.parametrize("library", ["httpx2", "httpcore2.http11", "httpcore2.connection"])
def test_the_http_librarys_own_log_which_holds_urls_and_headers_stays_off(
    library: str, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)

    logging.getLogger(library).warning(SECRET)

    assert caplog.records == []
    assert capfd.readouterr() == ("", "")


def test_the_connections_last_until_the_run_is_done() -> None:
    class Connections(httpx2.MockTransport):
        closed = False

        def close(self) -> None:
            self.closed = True

    connections = Connections(lambda _: OK)
    with JsonApi(HOST, transport=connections) as api:
        api.read("/v1/first", {})
        api.read("/v1/second", {})
        assert not connections.closed

    assert connections.closed


@pytest.mark.parametrize(
    "proxy",
    [
        f"socks5://dj:{SECRET}@proxy.example.com",
        f"foo://dj:{SECRET}@proxy.example.com",
        f"http://proxy.example.com:{SECRET}",
    ],
    ids=["SOCKS", "unknown kind", "not a URL"],
)
def test_a_proxy_that_cant_be_used_is_reported_without_its_url(proxy: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", proxy)

    with pytest.raises(ProxyUnusable) as error:
        JsonApi(HOST)

    assert str(error.value) == "the proxy setting can't be used: check HTTPS_PROXY, HTTP_PROXY and ALL_PROXY"
    assert SECRET not in _everything_in(error.value)
    assert "proxy.example.com" not in _everything_in(error.value)


def test_an_http_proxy_can_be_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://dj:made-up@proxy.example.com:8080")

    with JsonApi(HOST) as api:
        assert isinstance(api, JsonApi)
