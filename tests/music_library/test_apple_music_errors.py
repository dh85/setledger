"""Apple Music refusing a request, or not being reached."""

import httpx2
import pytest
from apple_music_json import (
    CATALOGUE,
    DEVELOPER_TOKEN,
    PLAYLISTS,
    STOREFRONT,
    USER_TOKEN,
    FakeAppleMusic,
    song_json,
    tracks_path,
)

from setledger.music_library import SourceError, UnreadablePlaylist

TRACKS = tracks_path("p.1")


def _failure(path: str, *answers: object) -> SourceError:
    """The error for reading a playlist when Apple answers the requests for a path with these."""
    apple = FakeAppleMusic()
    apple.add("p.1", song_json())
    apple.answers[path] = list(answers)
    with pytest.raises(SourceError) as error:
        apple.library().items("p.1")
    return error.value


@pytest.mark.parametrize("path", [TRACKS, CATALOGUE])
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (httpx2.Response(404), "returned 404"),
        (httpx2.Response(200, text="<html>"), "didn't return JSON"),
    ],
    ids=["not found", "not JSON"],
)
def test_a_problem_with_one_playlists_reply_is_about_that_playlist(
    path: str, answer: httpx2.Response, said: str
) -> None:
    error = _failure(path, answer)

    assert isinstance(error, UnreadablePlaylist)
    assert str(error) == f"Apple Music: GET {path} {said}"


@pytest.mark.parametrize("path", [TRACKS, CATALOGUE, STOREFRONT])
@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_any_other_refusal_is_about_the_whole_library(path: str, status: int) -> None:
    error = _failure(path, httpx2.Response(status))

    assert not isinstance(error, UnreadablePlaylist)
    assert str(error) == f"Apple Music: GET {path} returned {status}"


@pytest.mark.parametrize("answer", [httpx2.Response(404), httpx2.Response(200, text="<html>")])
def test_not_finding_the_storefront_is_about_the_whole_library(answer: httpx2.Response) -> None:
    error = _failure(STOREFRONT, answer)

    assert not isinstance(error, UnreadablePlaylist)
    assert STOREFRONT in str(error)


def test_not_reaching_apple_is_about_the_whole_library() -> None:
    error = _failure(TRACKS, *[httpx2.ReadTimeout("made up")] * 3)

    assert not isinstance(error, UnreadablePlaylist)
    assert str(error) == f"could not reach Apple Music: GET {TRACKS} got no reply: timed out"


def test_a_next_page_outside_apples_api_isnt_followed() -> None:
    error = _failure(TRACKS, {"data": [], "next": "https://example.com/v1/me/library?offset=100"})

    assert isinstance(error, UnreadablePlaylist)
    assert "refused a link" in str(error)


def test_not_finding_the_list_of_playlists_is_a_source_error() -> None:
    apple = FakeAppleMusic()
    apple.answers[PLAYLISTS] = [httpx2.Response(404)]

    with pytest.raises(SourceError) as error:
        apple.library().playlists()

    assert not isinstance(error.value, UnreadablePlaylist)


@pytest.mark.parametrize("status", [401, 404])
def test_no_token_is_in_an_error(status: int) -> None:
    error: BaseException | None = _failure(TRACKS, httpx2.Response(status, text=f"{DEVELOPER_TOKEN} {USER_TOKEN}"))

    while error is not None:
        said = f"{error!r} {vars(error)}"
        assert DEVELOPER_TOKEN not in said
        assert USER_TOKEN not in said
        error = error.__cause__ or error.__context__
